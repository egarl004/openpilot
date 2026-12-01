#!/usr/bin/env python3
"""
BluePilot Sensor Stream

Streams raw IMU samples (as published by sensord) to a client over a plain,
long-lived HTTP response. Read-only: nothing here writes params or publishes
cereal messages, so it cannot influence driving.

Wire format is newline-delimited JSON (one object per line), chosen so it needs
nothing beyond the Python stdlib on the device and URLSession on the phone:

    {"type":"hello","version":1,"services":["accelerometer"],"units":{...},"frame_hz":25}
    {"type":"samples","accelerometer":[[t,x,y,z], ...]}      # t = seconds, device monotonic clock
    {"type":"status","onroad":true,"alive":{"accelerometer":true}}

Samples are batched into frames (default 25 per second) rather than sent one
line per 104 Hz sample. Every sample is still delivered; only the packaging is
batched.

sensord only runs while the car is on, so offroad the stream stays open and
carries nothing but "status" lines with alive=false.
"""

import json
import logging
import socket
import threading
import time
from typing import Callable, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

PROTOCOL_VERSION = 1

# service -> (SensorEventData union field, units)
STREAMABLE_SERVICES: Dict[str, Tuple[str, str]] = {
    "accelerometer": ("acceleration", "m/s^2"),
    "gyroscope": ("gyroUncalibrated", "rad/s"),
}
DEFAULT_SERVICES = ("accelerometer",)

DEFAULT_FRAME_HZ = 25.0
MIN_FRAME_HZ = 5.0
MAX_FRAME_HZ = 50.0

STATUS_INTERVAL_S = 1.0
ALIVE_TIMEOUT_S = 0.5      # no sample for this long -> service reported as not alive
SEND_TIMEOUT_S = 5.0       # drop clients whose socket stays blocked this long
MAX_CONCURRENT_STREAMS = 3

# (service, t_seconds, x, y, z)
Sample = Tuple[str, float, float, float, float]

_active_streams = 0
_active_streams_lock = threading.Lock()


class CerealSensorSource:
    """Reads sensor events from sensord's cereal sockets without conflation."""

    def __init__(self, services: Iterable[str]):
        # Imported lazily so this module stays importable off-device (tests, mock server).
        import cereal.messaging as messaging
        self._messaging = messaging
        self._socks = {s: messaging.sub_sock(s, conflate=False) for s in services}

    def poll(self) -> List[Sample]:
        out: List[Sample] = []
        for service, sock in self._socks.items():
            field = STREAMABLE_SERVICES[service][0]
            for msg in self._messaging.drain_sock(sock):
                evt = getattr(msg, service)
                if evt.which() != field:
                    continue
                v = getattr(evt, field).v
                if len(v) < 3:
                    continue
                # evt.timestamp is the IRQ time of the sample; logMonoTime is when it was published.
                t_ns = evt.timestamp if evt.timestamp > 0 else msg.logMonoTime
                out.append((service, t_ns * 1e-9, v[0], v[1], v[2]))
        return out

    def close(self) -> None:
        self._socks.clear()


def parse_services(raw: Optional[str]) -> List[str]:
    """Parse a comma separated ?services= value, keeping only streamable services."""
    if not raw:
        return list(DEFAULT_SERVICES)
    picked = []
    for name in raw.split(","):
        name = name.strip()
        if name in STREAMABLE_SERVICES and name not in picked:
            picked.append(name)
    return picked or list(DEFAULT_SERVICES)


def parse_frame_hz(raw: Optional[str]) -> float:
    try:
        hz = float(raw) if raw else DEFAULT_FRAME_HZ
    except ValueError:
        hz = DEFAULT_FRAME_HZ
    if hz != hz:  # NaN
        hz = DEFAULT_FRAME_HZ
    return max(MIN_FRAME_HZ, min(MAX_FRAME_HZ, hz))


def _line(obj: dict) -> bytes:
    return (json.dumps(obj, separators=(",", ":")) + "\n").encode()


def hello_line(services: List[str], frame_hz: float) -> bytes:
    return _line({
        "type": "hello",
        "version": PROTOCOL_VERSION,
        "services": services,
        "units": {s: STREAMABLE_SERVICES[s][1] for s in services},
        "frame_hz": frame_hz,
    })


def samples_line(samples: List[Sample]) -> bytes:
    frame: Dict[str, list] = {"type": "samples"}
    for service, t, x, y, z in samples:
        frame.setdefault(service, []).append([round(t, 4), round(x, 4), round(y, 4), round(z, 4)])
    return _line(frame)


def status_line(onroad: bool, alive: Dict[str, bool]) -> bytes:
    return _line({"type": "status", "onroad": bool(onroad), "alive": alive})


def run_stream(write: Callable[[bytes], None],
               source,
               services: List[str],
               frame_hz: float = DEFAULT_FRAME_HZ,
               is_onroad: Callable[[], bool] = lambda: False,
               should_stop: Callable[[], bool] = lambda: False,
               clock: Callable[[], float] = time.monotonic,
               sleep: Callable[[float], None] = time.sleep) -> None:
    """
    Pump samples from `source` to `write` until `should_stop()` or `write` raises.

    `write` raising (client went away) is the normal way this ends; the exception
    propagates to the caller.
    """
    period = 1.0 / frame_hz
    write(hello_line(services, frame_hz))

    last_seen = {s: float("-inf") for s in services}
    next_status = clock()
    next_tick = clock()

    while not should_stop():
        now = clock()

        samples = source.poll()
        if samples:
            for sample in samples:
                last_seen[sample[0]] = now
            write(samples_line(samples))

        if now >= next_status:
            write(status_line(is_onroad(), {s: (now - last_seen[s]) < ALIVE_TIMEOUT_S for s in services}))
            next_status = now + STATUS_INTERVAL_S

        next_tick += period
        delay = next_tick - clock()
        if delay > 0:
            sleep(delay)
        else:
            next_tick = clock()  # fell behind (slow client); don't try to catch up in a burst


def _send_error(handler, status: int, message: str) -> None:
    body = _line({"success": False, "error": message})
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_cors_headers()
    handler.end_headers()
    handler.wfile.write(body)


def handle_sensor_stream(handler, query: Dict[str, List[str]],
                         is_onroad: Callable[[], bool],
                         source_factory: Callable[[List[str]], object] = CerealSensorSource) -> None:
    """
    Serve GET /api/sensors/stream on a BaseHTTPRequestHandler.

    Blocks the request thread for the life of the stream, which is what the
    portal's ThreadingHTTPServer already does for video.
    """
    global _active_streams

    services = parse_services((query.get("services") or [None])[0])
    frame_hz = parse_frame_hz((query.get("hz") or [None])[0])

    with _active_streams_lock:
        if _active_streams >= MAX_CONCURRENT_STREAMS:
            _send_error(handler, 503, "Too many sensor streams open")
            return
        _active_streams += 1

    source = None
    try:
        try:
            source = source_factory(services)
        except Exception as e:
            logger.exception("Could not open sensor source")
            _send_error(handler, 500, f"Sensor source unavailable: {e}")
            return

        conn = handler.connection
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        conn.settimeout(SEND_TIMEOUT_S)

        # No Content-Length: the response runs until either side closes the connection.
        handler.send_response(200)
        handler.send_header("Content-Type", "application/x-ndjson")
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("Connection", "close")
        handler.send_cors_headers()
        handler.end_headers()
        handler.close_connection = True

        def write(data: bytes) -> None:
            handler.wfile.write(data)
            handler.wfile.flush()

        logger.info(f"Sensor stream opened for {handler.client_address[0]}: {services} @ {frame_hz:g} frames/s")
        run_stream(write, source, services, frame_hz, is_onroad=is_onroad)
    except (BrokenPipeError, ConnectionError, socket.timeout, TimeoutError):
        pass  # client disconnected or stalled; expected
    except Exception:
        logger.exception("Sensor stream failed")
    finally:
        if source is not None:
            try:
                source.close()
            except Exception:
                pass
        with _active_streams_lock:
            _active_streams -= 1
        logger.info(f"Sensor stream closed for {handler.client_address[0]}")
