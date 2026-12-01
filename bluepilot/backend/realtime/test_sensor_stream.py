#!/usr/bin/env python3
"""
Tests for the sensor stream. No device or cereal needed:

  python3 -m unittest bluepilot.backend.realtime.test_sensor_stream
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
    DEFAULT_FRAME_HZ, MAX_CONCURRENT_STREAMS, MAX_FRAME_HZ, MIN_FRAME_HZ,
    handle_sensor_stream, parse_frame_hz, parse_services, run_stream,
)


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
        # Anything that is not an IMU service must never be subscribable through this endpoint.
        self.assertEqual(parse_services("carControl,liveLocationKalman"), ["accelerometer"])
        self.assertEqual(parse_services("carState,gyroscope"), ["gyroscope"])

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
            "units": {"accelerometer": "m/s^2"}, "frame_hz": 25.0,
        })

    def test_every_sample_is_delivered_in_order(self):
        batches = [
            [("accelerometer", 1.00, 0.1, 0.2, 9.8), ("accelerometer", 1.01, 0.3, 0.4, 9.7)],
            [],
            [("accelerometer", 1.02, 0.5, 0.6, 9.6)],
        ]
        msgs = run_for_ticks(ScriptedSource(batches), ["accelerometer"], ticks=4)
        frames = [m for m in msgs if m["type"] == "samples"]
        self.assertEqual(len(frames), 2, "empty polls must not produce empty frames")
        flat = [s for f in frames for s in f["accelerometer"]]
        self.assertEqual(flat, [[1.0, 0.1, 0.2, 9.8], [1.01, 0.3, 0.4, 9.7], [1.02, 0.5, 0.6, 9.6]])

    def test_services_are_grouped_per_frame(self):
        batch = [("accelerometer", 2.0, 1, 2, 3), ("gyroscope", 2.0, 4, 5, 6), ("accelerometer", 2.01, 7, 8, 9)]
        msgs = run_for_ticks(ScriptedSource([batch]), ["accelerometer", "gyroscope"], ticks=1)
        frame = next(m for m in msgs if m["type"] == "samples")
        self.assertEqual(frame["accelerometer"], [[2.0, 1, 2, 3], [2.01, 7, 8, 9]])
        self.assertEqual(frame["gyroscope"], [[2.0, 4, 5, 6]])

    def test_status_reports_alive_then_stale(self):
        # One sample on the first tick, then silence for 3 seconds of fake time at 25 frames/s.
        source = ScriptedSource([[("accelerometer", 5.0, 0, 0, 9.8)]])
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


class EndlessSource:
    """Emits one sample per poll, forever, and records whether it was closed."""

    instances = []

    def __init__(self, services):
        self.closed = False
        self._n = 0
        EndlessSource.instances.append(self)

    def poll(self):
        self._n += 1
        return [("accelerometer", self._n * 0.01, 0.0, 0.0, 9.81)]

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


if __name__ == "__main__":
    unittest.main()
