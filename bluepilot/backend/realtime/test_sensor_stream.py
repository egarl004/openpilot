#!/usr/bin/env python3
"""
Tests for the sensor stream. No device needed:

  python3 -m unittest bluepilot.backend.realtime.test_sensor_stream

TestAgainstRealMessages builds real cereal messages, so it needs pycapnp and is skipped without it.
"""

import http.client
import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from bluepilot.backend.realtime import sensor_stream
from bluepilot.backend.realtime.sensor_stream import (
    CHANNELS, DEFAULT_FRAME_HZ, ENUM, FLAG, INT, MAX_CONCURRENT_STREAMS, MAX_FRAME_HZ, MIN_FRAME_HZ,
    CerealSensorSource, SharedSubscriptions, handle_sensor_stream, hello_line, parse_frame_hz, parse_services,
    run_stream, samples_line,
)

try:
    from cereal import log as capnp_log
except Exception:  # pycapnp not installed
    capnp_log = None


class FakeClock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now

    def sleep(self, dt):
        self.now += dt


class ScriptedSource:
    """Returns one pre-baked batch per poll(), then nothing."""

    def __init__(self, batches):
        self._batches = list(batches)
        self.polls = 0
        self.closed = False

    def poll(self):
        self.polls += 1
        return self._batches.pop(0) if self._batches else []

    def close(self):
        self.closed = True


def run_for_ticks(source, services, ticks, **kwargs):
    clock = FakeClock()
    lines = []
    run_stream(lines.append, source, services, clock=clock, sleep=clock.sleep,
               should_stop=lambda: source.polls >= ticks, **kwargs)
    return [json.loads(line) for line in lines]


class TestQueryParsing(unittest.TestCase):
    def test_services_default_and_whitelist(self):
        self.assertEqual(parse_services(None), ["accelerometer"])
        self.assertEqual(parse_services(""), ["accelerometer"])
        self.assertEqual(parse_services("gyroscope,accelerometer"), ["gyroscope", "accelerometer"])
        self.assertEqual(parse_services("accelerometer,accelerometer"), ["accelerometer"])
        self.assertEqual(parse_services("car, control,bp"), ["car", "control", "bp"])
        # Only the fixed channel table is subscribable, never an arbitrary cereal service by name.
        self.assertEqual(parse_services("carControl,liveLocationKalman,sendcan"), ["accelerometer"])
        self.assertEqual(parse_services("carState,gyroscope"), ["gyroscope"])
        # A channel this build doesn't know (asked for by a newer app) is dropped, not an error.
        self.assertEqual(parse_services("accelerometer,somethingNew,car"), ["accelerometer", "car"])

    def test_frame_hz_is_clamped(self):
        self.assertEqual(parse_frame_hz(None), DEFAULT_FRAME_HZ)
        self.assertEqual(parse_frame_hz("garbage"), DEFAULT_FRAME_HZ)
        self.assertEqual(parse_frame_hz("nan"), DEFAULT_FRAME_HZ)
        self.assertEqual(parse_frame_hz("0"), MIN_FRAME_HZ)
        self.assertEqual(parse_frame_hz("100000"), MAX_FRAME_HZ)
        self.assertEqual(parse_frame_hz("30"), 30.0)


class TestRunStream(unittest.TestCase):
    def test_hello_comes_first(self):
        msgs = run_for_ticks(ScriptedSource([]), ["accelerometer"], ticks=1, frame_hz=25.0)
        self.assertEqual(msgs[0], {
            "type": "hello", "version": 1, "services": ["accelerometer"],
            "columns": {"accelerometer": ["t", "x", "y", "z"]},
            "units": {"accelerometer": ["s", "m/s^2", "m/s^2", "m/s^2"]}, "frame_hz": 25.0,
        })

    def test_hello_describes_every_requested_channel(self):
        hello = json.loads(hello_line(list(CHANNELS), 25.0))
        # Version 1 clients must keep working: the format only grows.
        self.assertEqual(hello["version"], 1)
        for name, channel in CHANNELS.items():
            self.assertEqual(hello["columns"][name], ["t"] + [c.name for c in channel.columns])
            self.assertEqual(len(hello["units"][name]), len(hello["columns"][name]))
            self.assertEqual(len(set(hello["columns"][name])), len(hello["columns"][name]), f"duplicate column in {name}")

    def test_every_sample_is_delivered_in_order(self):
        batches = [
            [("accelerometer", (1.00, 0.1, 0.2, 9.8)), ("accelerometer", (1.01, 0.3, 0.4, 9.7))],
            [],
            [("accelerometer", (1.02, 0.5, 0.6, 9.6))],
        ]
        msgs = run_for_ticks(ScriptedSource(batches), ["accelerometer"], ticks=4)
        frames = [m for m in msgs if m["type"] == "samples"]
        self.assertEqual(len(frames), 2, "empty polls must not produce empty frames")
        flat = [s for f in frames for s in f["accelerometer"]]
        self.assertEqual(flat, [[1.0, 0.1, 0.2, 9.8], [1.01, 0.3, 0.4, 9.7], [1.02, 0.5, 0.6, 9.6]])

    def test_services_are_grouped_per_frame(self):
        batch = [("accelerometer", (2.0, 1, 2, 3)), ("gyroscope", (2.0, 4, 5, 6)), ("accelerometer", (2.01, 7, 8, 9))]
        msgs = run_for_ticks(ScriptedSource([batch]), ["accelerometer", "gyroscope"], ticks=1)
        frame = next(m for m in msgs if m["type"] == "samples")
        self.assertEqual(frame["accelerometer"], [[2.0, 1, 2, 3], [2.01, 7, 8, 9]])
        self.assertEqual(frame["gyroscope"], [[2.0, 4, 5, 6]])

    def test_status_reports_alive_then_stale(self):
        # One sample on the first tick, then silence for 3 seconds of fake time at 25 frames/s.
        source = ScriptedSource([[("accelerometer", (5.0, 0, 0, 9.8))]])
        msgs = run_for_ticks(source, ["accelerometer"], ticks=80, frame_hz=25.0, is_onroad=lambda: True)
        statuses = [m for m in msgs if m["type"] == "status"]
        self.assertGreaterEqual(len(statuses), 3, "expected roughly one status per second")
        self.assertTrue(all(s["onroad"] is True for s in statuses))
        self.assertTrue(statuses[0]["alive"]["accelerometer"])
        self.assertFalse(statuses[-1]["alive"]["accelerometer"])

    def test_status_when_sensord_never_publishes(self):
        msgs = run_for_ticks(ScriptedSource([]), ["accelerometer"], ticks=30, is_onroad=lambda: False)
        statuses = [m for m in msgs if m["type"] == "status"]
        self.assertTrue(statuses)
        self.assertTrue(all(s == {"type": "status", "onroad": False, "alive": {"accelerometer": False}} for s in statuses))

    def test_write_failure_ends_the_stream(self):
        def write(_):
            raise BrokenPipeError

        with self.assertRaises(BrokenPipeError):
            run_stream(write, ScriptedSource([]), ["accelerometer"])

    def test_columns_are_sent_by_kind(self):
        columns = [c.name for c in CHANNELS["car"].columns]
        values = {c.name: 0.0 for c in CHANNELS["car"].columns}
        values.update(vEgo=27.123456, steeringAngleDeg=-3.14159, steeringPressed=True, leftBlinker=False,
                      yawRate=0.0123456, aEgo=float("nan"))
        frame = json.loads(samples_line([("car", (12.3456789,) + tuple(values[c] for c in columns))]))
        row = dict(zip(["t"] + columns, frame["car"][0]))
        self.assertEqual(row["t"], 12.3457)
        self.assertEqual(row["vEgo"], 27.123)
        self.assertEqual(row["steeringAngleDeg"], -3.14)
        self.assertEqual(row["yawRate"], 0.01235)
        self.assertEqual((row["steeringPressed"], row["leftBlinker"]), (1, 0))
        self.assertIsNone(row["aEgo"], "NaN must not reach the wire; strict JSON parsers reject it")

    def test_curvature_keeps_enough_digits(self):
        # 1e-4 1/m is a meaningful steering change at highway speed; 4 decimals would erase it.
        columns = [c.name for c in CHANNELS["control"].columns]
        values = tuple(0.000123456 if name == "curvature" else 0 for name in columns)
        frame = json.loads(samples_line([("control", (1.0,) + values)]))
        self.assertEqual(dict(zip(columns, frame["control"][0][1:]))["curvature"], 0.000123)


class EndlessSource:
    """Emits one sample per poll, forever, and records whether it was closed."""

    instances = []

    def __init__(self, services):
        self.closed = False
        self._n = 0
        EndlessSource.instances.append(self)

    def poll(self):
        self._n += 1
        return [("accelerometer", (self._n * 0.01, 0.0, 0.0, 9.81))]

    def close(self):
        self.closed = True


class StreamHandler(BaseHTTPRequestHandler):
    source_factory = EndlessSource

    def log_message(self, fmt, *args):
        pass

    def send_cors_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")

    def do_GET(self):
        parsed = urlparse(self.path)
        handle_sensor_stream(self, parse_qs(parsed.query), is_onroad=lambda: True,
                             source_factory=type(self).source_factory)


def wait_until(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


class TestOverHTTP(unittest.TestCase):
    def setUp(self):
        EndlessSource.instances = []
        StreamHandler.source_factory = EndlessSource
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), StreamHandler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.assertTrue(wait_until(lambda: sensor_stream._active_streams == 0),
                        "stream slots leaked after the test")

    def open_stream(self, query=""):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", "/api/sensors/stream" + query)
        return conn, conn.getresponse()

    def test_streams_ndjson_until_client_disconnects(self):
        conn, resp = self.open_stream("?hz=50")
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.getheader("Content-Type"), "application/x-ndjson")

        msgs = [json.loads(resp.readline()) for _ in range(6)]
        self.assertEqual(msgs[0]["type"], "hello")
        self.assertEqual(msgs[0]["frame_hz"], 50.0)
        self.assertTrue(any(m["type"] == "samples" and m["accelerometer"] for m in msgs))

        self.assertEqual(sensor_stream._active_streams, 1)
        resp.close()
        conn.close()

        # The server must notice the dead client, release the slot and close its sensor sockets.
        self.assertTrue(wait_until(lambda: sensor_stream._active_streams == 0), "stream did not stop after disconnect")
        self.assertTrue(wait_until(lambda: EndlessSource.instances[0].closed), "sensor source was not closed")

    def test_concurrent_stream_cap(self):
        opened = [self.open_stream() for _ in range(MAX_CONCURRENT_STREAMS)]
        for _, resp in opened:
            self.assertEqual(resp.status, 200)
            resp.readline()

        conn, resp = self.open_stream()
        self.assertEqual(resp.status, 503)
        self.assertFalse(json.loads(resp.read())["success"])
        conn.close()

        for conn, resp in opened:
            resp.close()
            conn.close()

    def test_source_failure_is_a_clean_500(self):
        def broken_factory(services):
            raise RuntimeError("no msgq here")

        StreamHandler.source_factory = staticmethod(broken_factory)
        conn, resp = self.open_stream()
        self.assertEqual(resp.status, 500)
        self.assertIn("no msgq here", json.loads(resp.read())["error"])
        conn.close()
        self.assertEqual(sensor_stream._active_streams, 0)


def _set_path(root, path, value):
    *parents, leaf = path.split(".")
    for name in parents:
        root = getattr(root, name)
    setattr(root, leaf, value)


class FakeMessaging:
    """Stands in for cereal.messaging. A socket is just its service name; queues hold canned messages."""

    def __init__(self, queues=None):
        self.queues = dict(queues or {})
        self.opened = []

    def sub_sock(self, service, conflate=False):
        assert conflate is False, "every message matters; the stream must not conflate"
        self.opened.append(service)
        return service

    def drain_sock(self, sock):
        queued = self.queues.get(sock, [])
        if isinstance(queued, Exception):
            raise queued
        self.queues[sock] = []
        return queued


class FakeEvent:
    """Just enough of a cereal event for the IMU channels, so these tests need no pycapnp."""

    def __init__(self, service, t, xyz=(0.0, 0.0, 9.8)):
        self.logMonoTime = int(t * 1e9)
        vector = type("Vector", (), {"v": list(xyz)})()
        field = "acceleration" if service == "accelerometer" else "gyroUncalibrated"
        sensor = type("Sensor", (), {"timestamp": int(t * 1e9), "which": lambda self: field, field: vector})()
        setattr(self, service, sensor)


class FakeStruct:
    """A cereal event whose every field reads 0, for channels built from attribute paths."""

    def __init__(self, t):
        self.logMonoTime = int(round(t * 1e9))

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return _Zero()


class _Zero(float):
    """0.0 that is also a struct of zeros: any attribute of it is another one."""

    def __new__(cls):
        return super().__new__(cls, 0.0)

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return _Zero()


class TestSharedSubscriptions(unittest.TestCase):
    """msgq never frees a subscriber slot, so the portal must hold one per service, however many clients come and go."""

    def test_reconnecting_clients_never_open_another_socket(self):
        messaging = FakeMessaging()
        shared = SharedSubscriptions(messaging)
        for _ in range(50):
            source = CerealSensorSource(["accelerometer", "gyroscope"], shared)
            source.poll()
            source.close()
        self.assertEqual(sorted(messaging.opened), ["accelerometer", "gyroscope"])

    def test_concurrent_clients_share_one_socket_and_each_get_everything(self):
        messaging = FakeMessaging()
        shared = SharedSubscriptions(messaging)
        a = CerealSensorSource(["accelerometer"], shared)
        b = CerealSensorSource(["accelerometer", "gyroscope"], shared)
        messaging.queues["accelerometer"] = [FakeEvent("accelerometer", 1.0), FakeEvent("accelerometer", 1.01)]
        messaging.queues["gyroscope"] = [FakeEvent("gyroscope", 1.0)]

        # a polls first and drains the sockets; b must still get its copy afterwards.
        self.assertEqual([(c, v[0]) for c, v in a.poll()], [("accelerometer", 1.0), ("accelerometer", 1.01)])
        self.assertEqual(sorted((c, v[0]) for c, v in b.poll()),
                         [("accelerometer", 1.0), ("accelerometer", 1.01), ("gyroscope", 1.0)])
        self.assertEqual(a.poll(), [])
        self.assertEqual(b.poll(), [])
        self.assertEqual(sorted(messaging.opened), ["accelerometer", "gyroscope"])

    def test_car_and_bp_channels_come_from_one_subscription(self):
        self.assertEqual(CHANNELS["car"].service, CHANNELS["bp"].service)
        messaging = FakeMessaging()
        shared = SharedSubscriptions(messaging)
        CerealSensorSource(["car", "bp"], shared).poll()
        self.assertEqual(messaging.opened, ["controllerStateBP"])

    def test_nothing_subscribes_to_carstate(self):
        # carState is roughly one subscriber short of msgq's limit; a 16th evicts the car's own processes.
        self.assertNotIn("carState", {channel.service for channel in CHANNELS.values()})

    def test_only_wanted_services_are_opened(self):
        messaging = FakeMessaging()
        CerealSensorSource(["accelerometer"], SharedSubscriptions(messaging)).poll()
        self.assertEqual(messaging.opened, ["accelerometer"])

    def test_a_new_client_does_not_get_what_built_up_while_nobody_listened(self):
        messaging = FakeMessaging()
        shared = SharedSubscriptions(messaging)
        first = CerealSensorSource(["accelerometer"], shared)
        first.poll()
        first.close()
        messaging.queues["accelerometer"] = [FakeEvent("accelerometer", t) for t in (1.0, 2.0, 3.0)]   # stale by now

        second = CerealSensorSource(["accelerometer"], shared)
        messaging.queues["accelerometer"] = [FakeEvent("accelerometer", 9.0)]
        self.assertEqual([v[0] for _, v in second.poll()], [9.0])

    def test_a_stalled_client_cannot_grow_without_bound(self):
        messaging = FakeMessaging()
        shared = SharedSubscriptions(messaging)
        stalled = CerealSensorSource(["accelerometer"], shared)
        active = CerealSensorSource(["accelerometer"], shared)
        for batch in range(30):
            messaging.queues["accelerometer"] = [FakeEvent("accelerometer", batch + i / 1000) for i in range(500)]
            self.assertEqual(len(active.poll()), 500)
        rows = stalled.poll()
        self.assertEqual(len(rows), SharedSubscriptions.PENDING_LIMIT)
        self.assertAlmostEqual(rows[-1][1][0], 29.499, places=6, msg="the newest rows are the ones kept")

    def test_a_service_that_cannot_be_read_does_not_stop_the_others(self):
        messaging = FakeMessaging({"gyroscope": RuntimeError("no such service")})
        source = CerealSensorSource(["gyroscope", "accelerometer"], SharedSubscriptions(messaging))
        messaging.queues["accelerometer"] = [FakeEvent("accelerometer", 1.0)]
        with self.assertLogs(sensor_stream.logger, level="ERROR"):
            self.assertEqual([c for c, _ in source.poll()], ["accelerometer"])
        messaging.queues["accelerometer"] = [FakeEvent("accelerometer", 1.01)]
        self.assertEqual([c for c, _ in source.poll()], ["accelerometer"], "and it is not retried or logged again")

    def test_twenty_hz_values_are_sent_once_not_five_times(self):
        # controllerStateBP repeats the 20 Hz lateral values in every 100 Hz message.
        self.assertEqual((CHANNELS["steer"].every, CHANNELS["pscm"].every, CHANNELS["bp"].every), (5, 5, 1))
        messaging = FakeMessaging()
        shared = SharedSubscriptions(messaging)
        a = CerealSensorSource(["steer", "bp"], shared)
        b = CerealSensorSource(["steer"], shared)

        messaging.queues["controllerStateBP"] = [FakeStruct(t / 100) for t in range(1, 24)]   # 23 messages
        rows = a.poll()
        self.assertEqual(sum(1 for c, _ in rows if c == "bp"), 23)
        self.assertEqual([round(v[0], 2) for c, v in rows if c == "steer"], [0.05, 0.10, 0.15, 0.20])
        self.assertEqual([round(v[0], 2) for _, v in b.poll()], [0.05, 0.10, 0.15, 0.20], "every client gets the same rows")

        # The count carries across polls: two more messages complete the next group of five.
        messaging.queues["controllerStateBP"] = [FakeStruct(0.24), FakeStruct(0.25), FakeStruct(0.26)]
        self.assertEqual([round(v[0], 2) for c, v in a.poll() if c == "steer"], [0.25])

    def test_new_channels_do_not_add_a_subscription_to_a_crowded_service(self):
        services = {name: channel.service for name, channel in CHANNELS.items()}
        self.assertEqual(services["steer"], "controllerStateBP")
        self.assertEqual(services["pscm"], "controllerStateBP")
        self.assertEqual(services["delay"], "liveDelay")
        self.assertEqual(services["pose"], "livePose")

    def test_closed_client_gets_nothing(self):
        shared = SharedSubscriptions(FakeMessaging())
        source = CerealSensorSource(["accelerometer"], shared)
        source.close()
        self.assertEqual(source.poll(), [])


@unittest.skipUnless(capnp_log, "pycapnp is not installed")
class TestAgainstRealMessages(unittest.TestCase):
    """Every column must resolve against the real schema; a typo would only show up on the device."""

    def test_every_struct_column_reads_what_was_written(self):
        for name, channel in CHANNELS.items():
            if name in ("accelerometer", "gyroscope"):
                continue
            msg = capnp_log.Event.new_message()
            msg.logMonoTime = 123_456_789_000
            msg.init(channel.service)
            struct = getattr(msg, channel.service)
            expected = [123.4568]
            for i, (_column, path, _unit, kind) in enumerate(CHANNEL_SPECS[name]):
                if kind is FLAG:
                    value, wire = (i % 2 == 0), (1 if i % 2 == 0 else 0)
                elif kind is ENUM:
                    value, wire = 1, 1
                elif kind is INT:
                    value = wire = i + 1
                else:
                    value = wire = round(0.5 + i * 0.25, kind)
                _set_path(struct, path, value)
                expected.append(wire)

            values = channel.read(msg.as_reader())
            self.assertEqual(len(values), len(channel.columns) + 1, name)
            frame = json.loads(samples_line([(name, values)]))
            self.assertEqual(frame[name][0], expected, name)

    def test_imu_channels_read_real_sensor_events(self):
        for name, field in (("accelerometer", "acceleration"), ("gyroscope", "gyroUncalibrated")):
            msg = capnp_log.Event.new_message()
            msg.logMonoTime = 5_000_000_000
            event = msg.init(name)
            event.timestamp = 4_990_000_000
            getattr(event, "init")(field).v = [0.1, -0.2, 9.81]
            values = CHANNELS[name].read(msg.as_reader())
            self.assertEqual(json.loads(samples_line([(name, values)]))[name], [[4.99, 0.1, -0.2, 9.81]])

            # sensord also publishes temperature on the accelerometer service; those are not samples.
            other = capnp_log.Event.new_message()
            other.init(name).temperature = 31.5
            self.assertIsNone(CHANNELS[name].read(other.as_reader()))

    def test_a_channel_that_cannot_be_read_does_not_stop_the_others(self):
        accel = capnp_log.Event.new_message()
        accel.logMonoTime = 1_000_000_000
        accel.init("accelerometer").init("acceleration").v = [0.0, 0.0, 9.8]
        # A message of the wrong type on the controllerStateBP socket: reading it raises.
        wrong = capnp_log.Event.new_message()
        wrong.init("carControl")

        messaging = FakeMessaging({"accelerometer": [accel.as_reader()], "controllerStateBP": [wrong.as_reader()]})
        source = CerealSensorSource(["accelerometer", "car"], SharedSubscriptions(messaging))
        # attach() cleared nothing (no sockets yet), so the canned messages are still queued.
        with self.assertLogs(sensor_stream.logger, level="ERROR"):
            samples = source.poll()
        self.assertEqual([channel for channel, _ in samples], ["accelerometer"])
        self.assertEqual(source.poll(), [])


def _channel_specs():
    """(column, attribute path, unit, kind) per struct channel, read back out of the module source."""
    import ast
    import inspect

    specs = {}
    tree = ast.parse(inspect.getsource(sensor_stream))
    table = next(node.value for node in ast.walk(tree)
                 if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == "CHANNELS")
    for key, value in zip(table.keys, table.values):
        if getattr(value.func, "id", "") != "_struct_channel":
            continue
        rows = []
        for row in value.args[1].elts:
            column, path, unit, kind = row.elts
            kind = kind.value if isinstance(kind, ast.Constant) else {"FLAG": FLAG, "ENUM": ENUM, "INT": INT}[kind.id]
            rows.append((column.value, path.value, unit.value, kind))
        specs[key.value] = rows
    return specs


CHANNEL_SPECS = _channel_specs()


if __name__ == "__main__":
    unittest.main()
