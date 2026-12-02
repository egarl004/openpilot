#!/usr/bin/env python3
"""
Stand-in for the BluePilot portal, for developing the iOS app without a comma 3X.

Serves the endpoints the app uses, through the same code the device runs, so the
wire formats cannot drift from the real thing:

  GET  /api/sensors/stream   synthetic accelerometer data (realtime/sensor_stream.py)
  GET  /api/tuning           lateral tuning controls (params/tuning.py), held in memory
  POST /api/tuning/set

  python3 bluepilot/ios/tools/mock_portal.py              # car "on", bumps every few seconds
  python3 bluepilot/ios/tools/mock_portal.py --offroad    # stream open, sensord "not running"

The iOS Simulator reaches this at 127.0.0.1:8088.
"""

import argparse
import json
import math
import os
import random
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..")))

from bluepilot.backend.params import tuning  # noqa: E402
from bluepilot.backend.realtime.sensor_stream import handle_sensor_stream  # noqa: E402

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

SAMPLE_HZ = 104.0
GRAVITY = 9.81


class SyntheticSensorSource:
    """Road-like accelerometer signal: gravity, vibration, and a damped bump every few seconds."""

    def __init__(self, services, bump_interval_s=4.0, seed=None):
        self._services = list(services)
        self._bump_interval_s = bump_interval_s
        self._rng = random.Random(seed)
        self._next_t = time.monotonic()
        self._bump_start = self._next_t + 1.5
        self._bump_gain = 1.0

    def _bump(self, t):
        dt = t - self._bump_start
        if dt < 0:
            return 0.0
        if dt > 0.6:
            self._bump_start = t + self._bump_interval_s * self._rng.uniform(0.6, 1.4)
            self._bump_gain = self._rng.uniform(0.4, 1.6)
            return 0.0
        return self._bump_gain * 6.0 * math.exp(-dt * 9.0) * math.sin(2 * math.pi * 11.0 * dt)

    def poll(self):
        out = []
        now = time.monotonic()
        while self._next_t <= now:
            t = self._next_t
            self._next_t += 1.0 / SAMPLE_HZ
            bump = self._bump(t)
            for service in self._services:
                if service == "accelerometer":
                    x = 0.25 * math.sin(2 * math.pi * 0.3 * t) + self._rng.gauss(0, 0.06) + 0.25 * bump
                    y = 0.4 * math.sin(2 * math.pi * 0.12 * t) + self._rng.gauss(0, 0.06)
                    z = GRAVITY + self._rng.gauss(0, 0.09) + bump
                else:
                    x, y, z = (self._rng.gauss(0, 0.01) for _ in range(3))
                out.append((service, t, x, y, z))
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

    def put(self, key, value):
        self._values[key] = value

    def put_bool(self, key, value):
        self._values[key] = bool(value)


def make_handler(offroad):
    params = MemoryParams()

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
                    source_factory=SilentSensorSource if offroad else SyntheticSensorSource,
                )
            elif parsed.path == "/api/tuning":
                self.send_json(tuning.describe(params))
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
    args = parser.parse_args()

    server = ThreadingHTTPServer((args.host, args.port), make_handler(args.offroad))
    server.daemon_threads = True
    print(f"mock portal on http://{args.host}:{args.port}  ({'offroad' if args.offroad else 'onroad'})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
