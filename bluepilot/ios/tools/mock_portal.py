#!/usr/bin/env python3
"""
Stand-in for the BluePilot portal, for developing the iOS app without a comma 3X.

Serves the endpoints the app uses, through the same code the device runs, so the
wire formats cannot drift from the real thing:

  GET  /api/sensors/stream   a made-up highway drive (realtime/sensor_stream.py): road noise and a
                             bump every 4 s, a gentle left-right weave, hands on the wheel for
                             4 s in every 30, self-driving off for 8 s in every 60. Bump hold
                             and the angle-mode gain choice run the car's real logic against
                             the settings below.
  GET  /api/tuning           lateral tuning controls (params/tuning.py), held in memory
  POST /api/tuning/set
  GET  /api/system/device-info   running commit and Wi-Fi name (system/identity.py)

  python3 bluepilot/ios/tools/mock_portal.py              # car "on", bumps every few seconds
  python3 bluepilot/ios/tools/mock_portal.py --offroad    # stream open, sensord "not running"
  python3 bluepilot/ios/tools/mock_portal.py --commit <older commit>   # pretend to run an older commit

The iOS Simulator reaches this at 127.0.0.1:8088.
"""

import argparse
import json
import math
import os
import random
import re
import subprocess
import sys
import threading
import time
from math import pi, sin
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "opendbc_repo"))

from bluepilot.backend.params import tuning  # noqa: E402
from bluepilot.backend.realtime.sensor_stream import CHANNELS, handle_sensor_stream  # noqa: E402
from bluepilot.backend.system import identity  # noqa: E402
from opendbc.sunnypilot.car.ford.bump_hold import BumpHold  # noqa: E402
from opendbc.sunnypilot.car.ford.gain_schedule import AHEAD_TIMES_S, GainSchedule, highway_lookahead_s  # noqa: E402
from opendbc.sunnypilot.car.ford import roll_filter  # noqa: E402

GRAVITY = 9.81
LATERAL_STEP_S = 0.05   # the car controller's 20 Hz lateral tick
RATES_HZ = {"imu": 104.0, "car": 100.0, "slow": 20.0}


class Drive:
    """The made-up drive. Everything is a function of the clock, so every client sees the same thing."""

    BUMP_EVERY_S = 4.0
    BUMP_GAINS = (0.35, 0.75, 1.2, 0.55)   # peaks of roughly 1.7, 3.7, 5.9 and 2.7 m/s^2

    @classmethod
    def bump(cls, t):
        k = math.floor((t - 1.5) / cls.BUMP_EVERY_S)
        dt = t - (1.5 + cls.BUMP_EVERY_S * k)
        if dt > 0.6:
            return 0.0
        return cls.BUMP_GAINS[k % len(cls.BUMP_GAINS)] * 6.0 * math.exp(-dt * 9.0) * sin(2 * pi * 11.0 * dt)

    @staticmethod
    def steering_angle_deg(t):
        return 1.6 * sin(2 * pi * 0.45 * t) + 0.3 * sin(2 * pi * 1.7 * t)

    @staticmethod
    def steering_rate_deg(t):
        return 1.6 * 2 * pi * 0.45 * math.cos(2 * pi * 0.45 * t) + 0.3 * 2 * pi * 1.7 * math.cos(2 * pi * 1.7 * t)

    @classmethod
    def curvature(cls, t):
        return math.radians(cls.steering_angle_deg(t)) / 48.0   # steer ratio 16, wheelbase 3 m

    @staticmethod
    def hands_on(t):
        return 22.0 <= t % 30.0 < 26.0

    @staticmethod
    def engaged(t):
        return t % 60.0 < 52.0

    @staticmethod
    def v_ego(t):
        return 29.0 + 0.8 * sin(2 * pi * 0.2 * t)

    @staticmethod
    def a_ego(t):
        return 0.8 * 2 * pi * 0.2 * math.cos(2 * pi * 0.2 * t)


class SyntheticSensorSource:
    """Plays the Drive into whichever stream channels the client asked for."""

    def __init__(self, services, params=None):
        self._services = set(services)
        self._params = params
        self._rng = random.Random()
        now = time.monotonic()
        self._next = {clock: now for clock in RATES_HZ}
        self._next_step = now
        self._next_configure = now
        self._hold = BumpHold(LATERAL_STEP_S)
        self._holding = False
        self._level = 0.0
        self._gain_schedule = GainSchedule(LATERAL_STEP_S)
        self._roll_filter = roll_filter.RollFilter(LATERAL_STEP_S)
        self._slow_ticks = 0

    def _noise(self, sigma):
        return self._rng.gauss(0, sigma)

    def _configure(self, t):
        if t < self._next_configure or self._params is None:
            return
        self._next_configure = t + 0.5
        self._hold.configure(self._params.get_bool("FordBumpHoldEnabled"),
                             self._params.get("FordBumpHoldThreshold"), self._params.get("FordBumpHoldTimeMs"))

    def _imu(self, t, out):
        bump = Drive.bump(t)
        x = 0.25 * sin(2 * pi * 0.3 * t) + self._noise(0.06) + 0.25 * bump
        y = Drive.v_ego(t) ** 2 * Drive.curvature(t) + self._noise(0.06)
        z = GRAVITY + self._noise(0.09) + bump
        # The car feeds bump hold every accelerometer sample, whether or not anyone is streaming it.
        self._hold.add_sample(t, x, y, z)
        self._level = self._hold.detector.level if self._hold.enabled else 0.0
        if "accelerometer" in self._services:
            out.append(("accelerometer", (t, x, y, z)))
        if "gyroscope" in self._services:
            out.append(("gyroscope", (t, 0.02 * sin(2 * pi * 1.2 * t) + self._noise(0.004),
                                      0.03 * bump + self._noise(0.004),
                                      Drive.v_ego(t) * Drive.curvature(t) + self._noise(0.004))))

    def _car(self, t, out):
        engaged, hands_on = Drive.engaged(t), Drive.hands_on(t)
        while self._next_step <= t:
            self._next_step += LATERAL_STEP_S
            self._hold.step(Drive.curvature(t), object(), engaged and not hands_on, Drive.v_ego(t))
            self._holding = self._hold.holding

        if "car" in self._services:
            torque = 1.6 * sin(2 * pi * 0.8 * t) if hands_on else self._noise(0.05)
            out.append(("car", (t, Drive.v_ego(t), Drive.a_ego(t), Drive.steering_angle_deg(t),
                                Drive.steering_rate_deg(t), torque, -0.6 * torque, hands_on,
                                Drive.v_ego(t) * Drive.curvature(t), False, False, False, False, False,
                                engaged, 29.0)))
        if "control" in self._services:
            out.append(("control", (t, engaged, engaged, engaged, Drive.curvature(t + 0.1),
                                    Drive.a_ego(t + 0.3), Drive.steering_angle_deg(t + 0.1), Drive.curvature(t))))
        if "output" in self._services:
            accel = Drive.a_ego(t + 0.2)
            out.append(("output", (t, Drive.curvature(t + 0.05), accel, Drive.steering_angle_deg(t + 0.05),
                                   max(accel, 0.0) / 4.0, max(-accel, 0.0) / 4.0)))
        if "bp" in self._services:
            mode = 2 if self._params is not None and self._params.get("FordPrefLateralControl") == 1 else 1
            out.append(("bp", (t, self._holding, self._level, 0.1 + 0.05 * abs(sin(2 * pi * 0.45 * t)),
                               False, False, False, False, False, mode)))

    def _setting(self, key, default):
        value = self._params.get(key) if self._params is not None else None
        return default if value is None else value

    def _steer_row(self, t):
        """The angle-mode gain choice, worked out the way lateral_angle_ext.py does (Ranger tune)."""
        v, engaged = Drive.v_ego(t), Drive.engaged(t)
        request = Drive.curvature(t + 0.1)
        filtered = self._roll_filter.update(request)
        kappa = roll_filter.apply(request, filtered, self._setting("FordRollFilter_ang", 0))
        share = min(max((v - 13.5) / (26.82 - 13.5), 0.0), 1.0)
        low = 1.0 + share * (0.95 * self._setting("FordHighSpeedDampening_ang", 1.0) - 1.0)
        high_slow = 1.30 * self._setting("FordLowSpeedFactor_ang", 1.0)
        high = high_slow + share * (0.95 * self._setting("FordHighSpeedFactor_ang", 1.0) - high_slow)
        smooth = self._gain_schedule.update(kappa, [Drive.curvature(t + a) for a in AHEAD_TIMES_S])
        used = smooth if self._setting("FordSmoothGainStep_ang", False) else abs(kappa)
        gain = low + (high - low) * min(max((used - 0.0007) / 0.0003, 0.0), 1.0)
        lookup = 0.20 + highway_lookahead_s(self._setting("FordHighwayLookaheadMs_ang", 0), v)
        precision = 0 if self._setting("FordComfortSteering_ang", False) else 1
        return (t, engaged, kappa * v * gain if engaged else 0.0, 0.0, 0.0, 0.0, kappa, gain, used, smooth,
                Drive.curvature(t + lookup), lookup, 0.5, request, filtered, precision)

    def _slow(self, t, out):
        self._slow_ticks += 1
        steer = self._steer_row(t)   # every tick, so the schedule's averages keep running
        if "steer" in self._services:
            out.append(("steer", steer))
        if "pscm" in self._services:
            hands_on, engaged = Drive.hands_on(t), Drive.engaged(t)
            torque = 1.6 * sin(2 * pi * 0.8 * t) if hands_on else 0.0
            out.append(("pscm", (t, 2 if engaged else 1, 0, 2, not hands_on, hands_on, False, 3,
                                 4.0 * Drive.steering_rate_deg(t) / 10.0, hands_on, torque)))
        if "delay" in self._services and self._slow_ticks % 5 == 0:   # liveDelay is a 4 Hz service
            out.append(("delay", (t, 0.25, 0.248, 1, 100)))
        if "pose" in self._services:
            lateral = Drive.v_ego(t) ** 2 * Drive.curvature(t)
            out.append(("pose", (t, 0.012 * lateral, -0.02, 0.012 * 2 * pi * 0.45 * Drive.v_ego(t) ** 2 * Drive.curvature(t + 0.55),
                                 0.0, Drive.v_ego(t) * Drive.curvature(t), Drive.a_ego(t), lateral, 0.0)))
        if "model" in self._services:
            offset = 0.25 * sin(2 * pi * 0.45 * t - 1.2)
            out.append(("model", (t, -1.85 + offset, 1.85 + offset, 0.92, 0.88,
                                  Drive.curvature(t + 0.2), Drive.a_ego(t + 0.5), 0, 0)))
        if "lead" in self._services:
            out.append(("lead", (t, True, 42.0 + 4.0 * sin(2 * pi * 0.2 * t + 1.0),
                                 4.0 * 2 * pi * 0.2 * math.cos(2 * pi * 0.2 * t + 1.0),
                                 Drive.v_ego(t) + 4.0 * 2 * pi * 0.2 * math.cos(2 * pi * 0.2 * t + 1.0),
                                 -0.4 * sin(2 * pi * 0.2 * t))))
        if "plan" in self._services:
            out.append(("plan", (t, Drive.a_ego(t + 0.5), True, False, True, True)))
        if "params" in self._services:
            out.append(("params", (t, 0.01 * sin(2 * pi * 0.05 * t), -0.4, 16.2, 1.0)))

    def poll(self):
        out = []
        now = time.monotonic()
        if now - min(self._next.values()) > 1.0:   # the process was asleep; don't replay the gap
            self._next = {clock: now for clock in RATES_HZ}
            self._next_step = now
        emit = {"imu": self._imu, "car": self._car, "slow": self._slow}
        while True:
            clock = min(self._next, key=self._next.get)
            t = self._next[clock]
            if t > now:
                break
            self._next[clock] = t + 1.0 / RATES_HZ[clock]
            self._configure(t)
            emit[clock](t, out)
        return out

    def close(self):
        pass


class SilentSensorSource:
    """What the stream looks like while the car is off: no samples at all."""

    def __init__(self, services):
        pass

    def poll(self):
        return []

    def close(self):
        pass


class MemoryParams:
    """In-memory stand-in for openpilot Params, seeded with the real defaults from params_keys.h."""

    def __init__(self):
        with open(os.path.join(REPO, "common", "params_keys.h")) as f:
            defaults = dict(re.findall(r'\{"(\w+)",\s*\{[^,]+,\s*\w+,\s*"([^"]*)"', f.read()))
        self._values = {}
        for key, item in tuning.ITEMS.items():
            raw = defaults.get(key, "0")
            self._values[key] = raw == "1" if item["storage"] == "bool" else float(raw)

    def get_bool(self, key):
        return bool(self._values.get(key, False))

    def get(self, key, return_default=False):
        return self._values.get(key)

    # Like openpilot's Params: a write lands a moment later unless block=True is asked for.
    WRITE_DELAY_S = 0.15

    def _store(self, key, value, block):
        if block:
            self._values[key] = value
        else:
            threading.Timer(self.WRITE_DELAY_S, self._values.__setitem__, (key, value)).start()

    def put(self, key, value, block=False):
        self._store(key, value, block)

    def put_bool(self, key, value, block=False):
        self._store(key, bool(value), block)


def git(*args):
    return subprocess.run(["git", "-C", REPO, *args], capture_output=True, text=True).stdout.strip()


def make_handler(offroad, commit=None, ssid="Mock WiFi"):
    params = MemoryParams()
    software = {"GitCommit": commit or git("rev-parse", "HEAD"), "GitBranch": git("rev-parse", "--abbrev-ref", "HEAD"),
                "GitRemote": git("config", "remote.origin.url")}

    class MockPortalHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

        def send_cors_headers(self):
            self.send_header("Access-Control-Allow-Origin", "*")

        def do_GET(self):
            parsed = urlparse(self.path)
            if parsed.path == "/api/sensors/stream":
                handle_sensor_stream(
                    self, parse_qs(parsed.query),
                    is_onroad=lambda: not offroad,
                    source_factory=SilentSensorSource if offroad else (lambda services: SyntheticSensorSource(services, params)),
                )
            elif parsed.path == "/api/tuning":
                self.send_json(tuning.describe(params))
            elif parsed.path == "/api/system/device-info":
                wifi = {"wpa_state": "COMPLETED", "ssid": ssid}
                self.send_json(identity.describe(software, lambda command: wifi))
            else:
                self.send_error(404)

        def do_POST(self):
            if urlparse(self.path).path != "/api/tuning/set":
                self.send_error(404)
                return
            try:
                data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                if not isinstance(data, dict):
                    raise ValueError
            except ValueError:
                self.send_json({"success": False, "error": "Invalid JSON in request body"}, 400)
                return
            body, status = tuning.set_value(params, data.get("key"), data.get("value"))
            self.send_json(body, status)

        def send_json(self, body, status=200):
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_cors_headers()
            self.end_headers()
            self.wfile.write(data)

    return MockPortalHandler


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8088)
    parser.add_argument("--offroad", action="store_true", help="simulate the car being off (no samples)")
    parser.add_argument("--commit", help="full commit hash to claim to be running (default: this checkout's)")
    parser.add_argument("--ssid", default="Mock WiFi", help="Wi-Fi network name to claim to be on")
    args = parser.parse_args()

    server = ThreadingHTTPServer((args.host, args.port), make_handler(args.offroad, args.commit, args.ssid))
    server.daemon_threads = True
    print(f"mock portal on http://{args.host}:{args.port}  ({'offroad' if args.offroad else 'onroad'})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
