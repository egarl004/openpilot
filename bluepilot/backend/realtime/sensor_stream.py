#!/usr/bin/env python3
"""
BluePilot Sensor Stream

Streams live measurements to a client over a plain, long-lived HTTP response: raw IMU samples
(as published by sensord) and, on request, what the car and the controls are doing (steering,
engagement, commanded and applied curvature, bump hold, lane lines, lead, ...). Read-only:
nothing here writes params or publishes cereal messages, so it cannot influence driving.

Wire format is newline-delimited JSON (one object per line), chosen so it needs
nothing beyond the Python stdlib on the device and URLSession on the phone:

    {"type":"hello","version":1,"services":["accelerometer","car"],"frame_hz":25,
     "columns":{"accelerometer":["t","x","y","z"],"car":["t","vEgo",...]},"units":{...}}
    {"type":"samples","accelerometer":[[t,x,y,z], ...],"car":[[t,vEgo,...], ...]}
    {"type":"status","onroad":true,"alive":{"accelerometer":true,"car":true}}

Each requested channel (see CHANNELS) is read from one cereal service. Every row starts with
t, in seconds on the device's monotonic clock, followed by that channel's columns in the order
"hello" lists them. Flags are 0/1.

Rows are batched into frames (default 25 per second) rather than sent one line per message.
Every message is still delivered; only the packaging is batched.

The format only ever grows: new channels and new trailing columns are added without bumping
"version", so an older app keeps working against a newer device. A client finds out what it
is getting from "services" and "columns" in the hello line.

These services only run while the car is on, so offroad the stream stays open and carries
nothing but "status" lines with alive=false.
"""

import collections
import json
import logging
import socket
import threading
import time
from operator import attrgetter
from typing import Callable, Dict, Iterable, List, NamedTuple, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

# Additive changes (new channels, new trailing columns) do not bump this. See the module docstring.
PROTOCOL_VERSION = 1

FLAG = "flag"   # column kind: bool, sent as 0/1
ENUM = "enum"   # column kind: capnp enum, sent as its ordinal
INT = "int"     # column kind: integer


class Column(NamedTuple):
    name: str
    unit: str
    kind: object   # int = decimal places to keep, or FLAG / ENUM / INT


class Channel(NamedTuple):
    service: str                                    # cereal service this channel reads
    columns: Tuple[Column, ...]                     # the values that follow t in each row
    read: Callable[[object], Optional[Sequence]]    # cereal event -> (t_seconds, *values), None to skip
    every: int = 1                                  # keep one message in this many


def _imu_channel(service: str, field: str, unit: str) -> Channel:
    def read(msg):
        evt = getattr(msg, service)
        if evt.which() != field:
            return None
        v = getattr(evt, field).v
        if len(v) < 3:
            return None
        # evt.timestamp is the IRQ time of the sample; logMonoTime is when it was published.
        t_ns = evt.timestamp if evt.timestamp > 0 else msg.logMonoTime
        return (t_ns * 1e-9, v[0], v[1], v[2])

    return Channel(service, (Column("x", unit, 4), Column("y", unit, 4), Column("z", unit, 4)), read)


def _struct_channel(service: str, spec: Sequence[Tuple[str, str, str, object]], every: int = 1) -> Channel:
    """spec rows are (column name, attribute path under the service's struct, unit, kind)."""
    get = attrgetter("logMonoTime", *(f"{service}.{path}" for _, path, _, _ in spec))

    def read(msg):
        values = get(msg)
        return (values[0] * 1e-9,) + values[1:]

    return Channel(service, tuple(Column(name, unit, kind) for name, _, unit, kind in spec), read, every)


# Channel name (what a client asks for and gets back) -> where it comes from.
# The first two are raw sensord output at 104 Hz. "car", "control", "output" and "bp" are
# 100 Hz; "delay" is 4 Hz; the rest are 20 Hz.
CHANNELS: Dict[str, Channel] = {
    "accelerometer": _imu_channel("accelerometer", "acceleration", "m/s^2"),
    "gyroscope": _imu_channel("gyroscope", "gyroUncalibrated", "rad/s"),

    # What the car reports. steeringPressed is the same driver-torque flag that bump hold and
    # the lateral code use for "hands on the wheel".
    #
    # These are carState values, but they are NOT read from carState: that service already has
    # about as many subscribers as msgq allows (see SharedSubscriptions), so card.py copies them
    # into controllerStateBP (the cs* fields) and they are read from there.
    "car": _struct_channel("controllerStateBP", (
        ("vEgo", "csVEgo", "m/s", 3),
        ("aEgo", "csAEgo", "m/s^2", 3),
        ("steeringAngleDeg", "csSteeringAngleDeg", "deg", 2),
        ("steeringRateDeg", "csSteeringRateDeg", "deg/s", 2),
        ("steeringTorque", "csSteeringTorque", "car units", 3),
        ("steeringTorqueEps", "csSteeringTorqueEps", "car units", 3),
        ("steeringPressed", "csSteeringPressed", "", FLAG),
        ("yawRate", "csYawRate", "rad/s", 5),
        ("gasPressed", "csGasPressed", "", FLAG),
        ("brakePressed", "csBrakePressed", "", FLAG),
        ("leftBlinker", "csLeftBlinker", "", FLAG),
        ("rightBlinker", "csRightBlinker", "", FLAG),
        ("standstill", "csStandstill", "", FLAG),
        ("cruiseEnabled", "csCruiseEnabled", "", FLAG),
        ("cruiseSpeed", "csCruiseSpeed", "m/s", 2),
    )),

    # What controlsd asked the car to do.
    "control": _struct_channel("carControl", (
        ("enabled", "enabled", "", FLAG),
        ("latActive", "latActive", "", FLAG),
        ("longActive", "longActive", "", FLAG),
        ("curvature", "actuators.curvature", "1/m", 6),
        ("accel", "actuators.accel", "m/s^2", 3),
        ("steeringAngleDeg", "actuators.steeringAngleDeg", "deg", 2),
        ("currentCurvature", "currentCurvature", "1/m", 6),
    )),

    # What the car controller actually sent, after its own limits.
    "output": _struct_channel("carOutput", (
        ("curvature", "actuatorsOutput.curvature", "1/m", 6),
        ("accel", "actuatorsOutput.accel", "m/s^2", 3),
        ("steeringAngleDeg", "actuatorsOutput.steeringAngleDeg", "deg", 2),
        ("gas", "actuatorsOutput.gas", "", 3),
        ("brake", "actuatorsOutput.brake", "", 3),
    )),

    # BluePilot car controller state, including bump hold.
    "bp": _struct_channel("controllerStateBP", (
        ("bumpHoldActive", "bumpHoldActive", "", FLAG),
        ("bumpHoldLevel", "bumpHoldLevel", "m/s^2", 3),
        ("lateralUncertainty", "lateralUncertainty", "", 4),
        ("angleRateLimited", "angleRateLimited", "", FLAG),
        ("curvatureRateLimited", "curvatureRateLimited", "", FLAG),
        ("curvatureDeviationLimited", "curvatureDeviationLimited", "", FLAG),
        ("humanTurnLateralPaused", "humanTurnLateralPaused", "", FLAG),
        ("stallBlipActive", "stallBlipActive", "", FLAG),
        ("activeLateralMode", "activeLateralMode", "0 openpilot, 1 curvature, 2 angle", ENUM),
    )),

    # The driving model's view of the lane, and what it wants next.
    "model": _struct_channel("drivingModelData", (
        ("laneLeftY", "laneLineMeta.leftY", "m", 3),
        ("laneRightY", "laneLineMeta.rightY", "m", 3),
        ("laneLeftProb", "laneLineMeta.leftProb", "", 3),
        ("laneRightProb", "laneLineMeta.rightProb", "", 3),
        ("desiredCurvature", "action.desiredCurvature", "1/m", 6),
        ("desiredAcceleration", "action.desiredAcceleration", "m/s^2", 3),
        ("laneChangeState", "meta.laneChangeState", "0 off, 1 pre, 2 starting, 3 finishing", ENUM),
        ("laneChangeDirection", "meta.laneChangeDirection", "0 none, 1 left, 2 right", ENUM),
    )),

    "lead": _struct_channel("radarState", (
        ("status", "leadOne.status", "", FLAG),
        ("dRel", "leadOne.dRel", "m", 2),
        ("vRel", "leadOne.vRel", "m/s", 2),
        ("vLead", "leadOne.vLead", "m/s", 2),
        ("aLeadK", "leadOne.aLeadK", "m/s^2", 2),
    )),

    "plan": _struct_channel("longitudinalPlan", (
        ("aTarget", "aTarget", "m/s^2", 3),
        ("hasLead", "hasLead", "", FLAG),
        ("shouldStop", "shouldStop", "", FLAG),
        ("allowThrottle", "allowThrottle", "", FLAG),
        ("allowBrake", "allowBrake", "", FLAG),
    )),

    "params": _struct_channel("liveParameters", (
        ("roll", "roll", "rad", 5),
        ("angleOffsetDeg", "angleOffsetDeg", "deg", 3),
        ("steerRatio", "steerRatio", "", 3),
        ("stiffnessFactor", "stiffnessFactor", "", 3),
    )),

    # The lateral frame as sent to the steering system, and how angle mode arrived at it. The car
    # controller works these out at 20 Hz and card.py repeats them in every 100 Hz
    # controllerStateBP, so one message in five carries all of it. Signs are the lateral code's
    # own; the wire carries the negatives.
    "steer": _struct_channel("controllerStateBP", (
        ("txActive", "latTxActive", "", FLAG),
        ("pathAngle", "latTxPathAngle", "rad", 6),
        ("pathOffset", "latTxPathOffset", "m", 4),
        ("curvature", "latTxCurvature", "1/m", 6),
        ("curvatureRate", "latTxCurvatureRate", "1/m^2", 7),
        ("kappaCmd", "angKappaCmd", "1/m", 6),
        ("gain", "angGain", "", 4),
        ("gainCurvature", "angGainCurvature", "1/m", 6),
        ("smoothCurvature", "angSmoothCurvature", "1/m", 6),
        ("predictedCurvature", "angPredictedCurvature", "1/m", 6),
        ("lookupTime", "angLookupTime", "s", 3),
        ("blend", "angBlend", "", 3),
        ("request", "angRequest", "1/m", 6),
        ("rollFiltered", "angRollFiltered", "1/m", 6),
        ("precision", "latTxPrecision", "0 comfortable, 1 precise", INT),
    ), every=5),

    # The steering system's (PSCM) own status, read back off CAN.
    "pscm": _struct_channel("controllerStateBP", (
        ("latCtlStat", "pscmLatCtlStat", "0 unavailable, 1 available, 2 in progress, 3 ramp out, 4 denied", INT),
        ("limStat", "pscmLimStat", "0 not reached, 1 close, 2 reached, 3 limit with driver active", INT),
        ("capability", "pscmCapability", "0 none, 1 limited, 2 extended, 3 faulty", INT),
        ("handsOff", "pscmHandsOff", "", FLAG),
        ("handsOnConfident", "pscmHandsOnConfident", "", FLAG),
        ("actDeny", "pscmActDeny", "", FLAG),
        ("actAvail", "pscmActAvail", "", INT),
        ("motorCurrent", "epsMotorCurrent", "A", 2),
        ("driverActive", "epsDriverActive", "", FLAG),
        ("driverTorque", "epsDriverTorque", "Nm", 3),
    ), every=5),

    # lagd's running estimate of how long the steering takes to respond.
    "delay": _struct_channel("liveDelay", (
        ("lateralDelay", "lateralDelay", "s", 4),
        ("lateralDelayEstimate", "lateralDelayEstimate", "s", 4),
        ("status", "status", "0 unestimated, 1 estimated, 2 invalid", ENUM),
        ("calPerc", "calPerc", "%", INT),
    )),

    # locationd's fused motion estimate: body attitude and rates in the calibrated device frame.
    "pose": _struct_channel("livePose", (
        ("roll", "orientationNED.x", "rad", 5),
        ("pitch", "orientationNED.y", "rad", 5),
        ("rollRate", "angularVelocityDevice.x", "rad/s", 5),
        ("pitchRate", "angularVelocityDevice.y", "rad/s", 5),
        ("yawRate", "angularVelocityDevice.z", "rad/s", 5),
        ("accelX", "accelerationDevice.x", "m/s^2", 3),
        ("accelY", "accelerationDevice.y", "m/s^2", 3),
        ("accelZ", "accelerationDevice.z", "m/s^2", 3),
    )),
}
DEFAULT_SERVICES = ("accelerometer",)

DEFAULT_FRAME_HZ = 25.0
MIN_FRAME_HZ = 5.0
MAX_FRAME_HZ = 50.0

STATUS_INTERVAL_S = 1.0
ALIVE_TIMEOUT_S = 0.5      # no sample for this long -> service reported as not alive
SEND_TIMEOUT_S = 5.0       # drop clients whose socket stays blocked this long
MAX_CONCURRENT_STREAMS = 3

# (channel, (t_seconds, value, ...)) with the values in the channel's column order
Sample = Tuple[str, Sequence]

_active_streams = 0
_active_streams_lock = threading.Lock()


class SharedSubscriptions:
    """
    One cereal subscription per service for the whole process, shared by every stream.

    msgq gives each service 15 subscriber slots and never frees one. A slot is only ever
    reclaimed by throwing out ALL of that service's subscribers when a 16th turns up, after
    which the live ones rejoin and miss whatever was published in between. A socket per client
    connection would burn a slot on every reconnect of the app, and keep doing that to the
    car's own processes. So each service is subscribed to once, the first time a stream wants
    it, and that socket is kept for the life of the process. However many clients connect and
    reconnect, the portal holds one slot per service.

    For the same reason nothing here may read carState, which already has around 14
    subscribers; see the "car" channel.
    """

    # Rows a client may fall behind by before its oldest are dropped. About 6 s of every channel.
    PENDING_LIMIT = 5000

    def __init__(self, messaging=None):
        self._messaging = messaging
        self._lock = threading.Lock()
        self._socks: Dict[str, object] = {}                             # service -> socket, never closed
        self._broken: set = set()                                       # channels that could not be read
        self._seen: Dict[str, int] = {}                                 # messages seen per channel, for Channel.every
        self._pending: Dict[object, Tuple[frozenset, collections.deque]] = {}   # client -> (its channels, its rows)

    def _drain(self, service: str) -> list:
        if self._messaging is None:
            # Imported lazily so this module stays importable off-device (tests, mock server).
            import cereal.messaging as messaging
            self._messaging = messaging
        sock = self._socks.get(service)
        if sock is None:
            sock = self._socks[service] = self._messaging.sub_sock(service, conflate=False)
        return self._messaging.drain_sock(sock)

    def attach(self, channels: Iterable[str]) -> object:
        client = object()
        with self._lock:
            if not self._pending:
                # Nobody was listening, so the sockets hold whatever built up since the last
                # client left. A new client wants what happens from now on.
                for service in list(self._socks):
                    try:
                        self._drain(service)
                    except Exception:
                        pass
            self._pending[client] = (frozenset(channels), collections.deque(maxlen=self.PENDING_LIMIT))
        return client

    def detach(self, client: object) -> None:
        with self._lock:
            self._pending.pop(client, None)

    def poll(self, client: object) -> List[Sample]:
        """Everything published since this client last asked. Also feeds the other clients' queues."""
        with self._lock:
            if client not in self._pending:
                return []

            by_service: Dict[str, List[str]] = {}
            for channels, _ in self._pending.values():
                for channel in channels:
                    if channel not in self._broken and channel not in by_service.setdefault(CHANNELS[channel].service, []):
                        by_service[CHANNELS[channel].service].append(channel)

            for service, channels in by_service.items():
                try:
                    msgs = self._drain(service)
                except Exception:
                    # One service that can't be read must not take the others down with it.
                    logger.exception(f"Sensor stream: dropping {channels}, cannot read {service}")
                    self._broken.update(channels)
                    continue
                for channel in channels:
                    read, every = CHANNELS[channel].read, CHANNELS[channel].every
                    queues = [queue for wanted, queue in self._pending.values() if channel in wanted]
                    try:
                        for msg in msgs:
                            if every > 1:
                                seen = self._seen[channel] = self._seen.get(channel, 0) + 1
                                if seen % every:
                                    continue
                            values = read(msg)
                            if values is not None:
                                for queue in queues:
                                    queue.append((channel, values))
                    except Exception:
                        logger.exception(f"Sensor stream: dropping channel {channel}")
                        self._broken.add(channel)

            queue = self._pending[client][1]
            out = list(queue)
            queue.clear()
            return out


_shared_subscriptions = SharedSubscriptions()


class CerealSensorSource:
    """One stream's view of the device's live messages. See SharedSubscriptions."""

    def __init__(self, services: Iterable[str], subscriptions: Optional[SharedSubscriptions] = None):
        self._subscriptions = subscriptions or _shared_subscriptions
        self._client = self._subscriptions.attach(services)

    def poll(self) -> List[Sample]:
        return self._subscriptions.poll(self._client)

    def close(self) -> None:
        self._subscriptions.detach(self._client)


def parse_services(raw: Optional[str]) -> List[str]:
    """Parse a comma separated ?services= value, keeping only the channels this device has."""
    if not raw:
        return list(DEFAULT_SERVICES)
    picked = []
    for name in raw.split(","):
        name = name.strip()
        if name in CHANNELS and name not in picked:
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
        "columns": {s: ["t"] + [c.name for c in CHANNELS[s].columns] for s in services},
        "units": {s: ["s"] + [c.unit for c in CHANNELS[s].columns] for s in services},
        "frame_hz": frame_hz,
    })


def _wire_value(value, kind):
    if kind is FLAG:
        return 1 if value else 0
    if kind is ENUM:
        return int(getattr(value, "raw", value))
    if kind is INT:
        return int(value)
    value = round(value, kind)
    # JSON has no NaN or Infinity; a strict parser would reject the whole line.
    return value if value == value and abs(value) != float("inf") else None


def samples_line(samples: List[Sample]) -> bytes:
    frame: Dict[str, list] = {"type": "samples"}
    for channel, values in samples:
        row = [round(values[0], 4)]
        row.extend(_wire_value(v, c.kind) for v, c in zip(values[1:], CHANNELS[channel].columns))
        frame.setdefault(channel, []).append(row)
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
