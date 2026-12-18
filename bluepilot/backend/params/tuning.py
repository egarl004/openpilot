#!/usr/bin/env python3
"""
BluePilot lateral tuning API for the iOS tuner app.

  GET  /api/tuning       -> every tuning control with its range, step and current value
  POST /api/tuning/set   -> {"key": ..., "value": ...}; writes one control

Unlike the generic /api/params/set, this only accepts the controls listed below and validates
each write against its range, so a phone can never push a steering parameter outside what the
device's own settings screen allows.

The list mirrors the Lateral Tuning section of the on-device menu
(selfdrive/ui/bp/layouts/settings/bluepilot.py). Keep ranges and steps identical in both places.
Controls marked app_only are the exception: they are experiments offered through the app alone,
and their limits come from the code that reads them instead.
"""

import math
from typing import Any, Dict, List, Optional, Tuple

SCHEMA_VERSION = 1


def _toggle(key, title, detail, enabled_when=None, storage="bool", app_only=False):
    return {"key": key, "title": title, "detail": detail, "type": "bool", "storage": storage,
            "enabledWhen": enabled_when or {}, "appOnly": app_only}


def _number(key, title, detail, minimum, maximum, step, unit="", enabled_when=None, integer=False, app_only=False):
    return {"key": key, "title": title, "detail": detail, "type": "int" if integer else "float",
            "storage": "int" if integer else "float", "min": minimum, "max": maximum, "step": step,
            "unit": unit, "enabledWhen": enabled_when or {}, "appOnly": app_only}


def _choice(key, title, detail, options, enabled_when=None):
    return {"key": key, "title": title, "detail": detail, "type": "choice", "storage": "int",
            "options": options, "enabledWhen": enabled_when or {}}


CURVATURE = {"FordPrefLateralControl": 0}
ANGLE = {"FordPrefLateralControl": 1}

SECTIONS: List[Dict[str, Any]] = [
    {
        "id": "lateral",
        "title": "Lateral",
        "footer": "Changes take effect right away.",
        "enabledWhen": {},
        "items": [
            _toggle("disable_BP_lat_UI", "Disable BP Lateral Control",
                    "Use stock openpilot steering instead of BluePilot's."),
            _choice("FordPrefLateralControl", "Primary Control Variable",
                    "Curvature is the long-standing strategy. Angle uses path angle as the main actuator.",
                    ["Curvature", "Angle"]),
            _toggle("BlinkerPauseLaneChange", "Disable Lane Change Under Speed",
                    "Pause steering when the blinker is on below the minimum speed."),
            _number("BlinkerMinLateralControlSpeed", "Minimum Speed to Pause Lane Change",
                    "Below this speed, steering pauses while the blinker is on. In the device's speed unit.",
                    5, 50, 1, enabled_when={"BlinkerPauseLaneChange": True}, integer=True),
        ],
    },
    {
        "id": "bump_hold",
        "title": "Bump Hold",
        "footer": ("A hold never lasts longer than the time set here. It ends early if you steer, signal "
                   "or change lanes, or if the planned path changes. It only runs above about 20 mph."),
        "enabledWhen": {},
        "items": [
            _toggle("FordBumpHoldEnabled", "Bump Hold",
                    "After a sharp bump, briefly keep steering as it was just before the bump. Experimental."),
            _number("FordBumpHoldThreshold", "Sensitivity",
                    "Size of vertical jolt that counts as a bump. Lower triggers more often.",
                    1.0, 10.0, 0.1, unit="m/s²", enabled_when={"FordBumpHoldEnabled": True}),
            _number("FordBumpHoldTimeMs", "Hold Time",
                    "How long to keep the pre-bump steering.",
                    50, 1000, 50, unit="ms", enabled_when={"FordBumpHoldEnabled": True}, integer=True),
        ],
    },
    {
        "id": "curvature",
        "title": "Curvature Tuning",
        "footer": "Used while Primary Control Variable is Curvature.",
        "enabledWhen": CURVATURE,
        "items": [
            _toggle("enable_human_turn_detection_curv", "Human Turn Detection",
                    "Hand steering back when you make a sustained manual turn."),
            _number("lane_change_factor_high_curv", "Lane Change Factor High",
                    "Scales steering during a lane change. Below 1.0 reduces it.", 0.5, 1.0, 0.05),
            _toggle("enable_lane_positioning_curv", "Lane Positioning",
                    "Enable custom lane positioning controls."),
            _number("custom_path_offset_curv", "In-Lane Offset",
                    "Sideways shift of where the car sits in the lane.",
                    -0.5, 0.5, 0.05, unit="m", enabled_when={"enable_lane_positioning_curv": True}),
            _toggle("enable_lane_full_mode_curv", "Lanefull Mode",
                    "Use lane lines for lane positioning.",
                    enabled_when={"enable_lane_positioning_curv": True}),
            _toggle("custom_profile_curv", "Custom Tuning Profile",
                    "Use the blend ratios and PID gain below instead of the built-in profile.",
                    storage="int"),
            _number("pc_blend_ratio_high_C_UI_curv", "Predicted Curvature Blend, High",
                    "How much the model's predicted curvature counts in tighter curves.",
                    0.0, 1.0, 0.05, enabled_when={"custom_profile_curv": True}),
            _number("pc_blend_ratio_low_C_UI_curv", "Predicted Curvature Blend, Low",
                    "How much the model's predicted curvature counts on straighter road.",
                    0.0, 1.0, 0.05, enabled_when={"custom_profile_curv": True}),
            _number("LC_PID_gain_UI_curv", "Centering PID Gain",
                    "Gain of the lane centering controller.",
                    0.0, 50.0, 0.5,
                    enabled_when={"enable_lane_positioning_curv": True, "custom_profile_curv": True}),
        ],
    },
    {
        "id": "angle",
        "title": "Angle Tuning",
        "footer": "Used while Primary Control Variable is Angle.",
        "enabledWhen": ANGLE,
        "items": [
            _number("FordLowSpeedFactor_ang", "Low Speed Adjustment Factor",
                    "Scales the low-speed steering response.", 0.5, 1.5, 0.01),
            _number("FordHighSpeedFactor_ang", "High Speed Adjustment Factor",
                    "Scales the high-speed steering response.", 0.5, 1.5, 0.01),
            _number("FordHighSpeedDampening_ang", "High Speed Low Curve Factor",
                    "For highway straights. Reduce if oversteering, increase if understeering.",
                    0.25, 1.25, 0.01),
            _number("lane_change_factor_high_ang", "Lane Change Factor High",
                    "Scales steering during a lane change. Above 1.0 boosts it.", 0.85, 1.5, 0.05),
            _toggle("enable_lane_positioning_ang", "Lane Positioning",
                    "Nudge toward true lane-line center, plus the optional offset below."),
            _number("custom_path_offset_ang", "In-Lane Offset",
                    "Sideways shift of where the car sits in the lane.",
                    -0.5, 0.5, 0.01, unit="m", enabled_when={"enable_lane_positioning_ang": True}),
            _number("lane_centering_strength_ang", "Lane Centering Strength",
                    "How much authority lane centering has over the model's own path.",
                    0.0, 1.0, 0.05, enabled_when={"enable_lane_positioning_ang": True}),
        ],
    },
    {
        "id": "angle_experimental",
        "title": "Experimental",
        "footer": "Off and 0 are stock behavior. Used while Primary Control Variable is Angle. "
                  "Change one at a time and drive carefully the first time.",
        "enabledWhen": ANGLE,
        "items": [
            _toggle("FordSmoothGainStep_ang", "Smooth Gain Step",
                    "Choose the straight-versus-curve gain from how curved the road is over the next "
                    "two seconds, not from the instant steering request.", app_only=True),
            _number("FordHighwayLookaheadMs_ang", "Highway Lookahead",
                    "Extra time the steering request looks ahead above 55 mph, fading out by 25 mph.",
                    0, 150, 10, unit="ms", integer=True, app_only=True),
            _number("FordRollFilter_ang", "Roll Filter",
                    "Takes the side-to-side swing, about 0.8 a second, out of the steering request. "
                    "Higher removes more of it but answers slow changes later: about 0.18 s at 100.",
                    0, 100, 10, unit="%", integer=True, app_only=True),
            _toggle("FordComfortSteering_ang", "Comfort Steering",
                    "Ask the truck's steering for its Comfortable response, the one Ford's own lane "
                    "centering uses, in place of Precise.", app_only=True),
        ],
    },
]

ITEMS: Dict[str, Dict[str, Any]] = {item["key"]: item for section in SECTIONS for item in section["items"]}


class TuningError(ValueError):
    """A write that was refused. The message is safe to show to the user."""


def _decimals(step) -> int:
    text = repr(float(step))
    return len(text.split(".")[1]) if "." in text and not text.endswith(".0") else 0


def read_value(params, item: Dict[str, Any]) -> Any:
    """Current value of one control, in the type the app expects."""
    key = item["key"]
    if item["storage"] == "bool":
        value: Any = bool(params.get_bool(key))
    else:
        raw = params.get(key, return_default=True)
        if isinstance(raw, (bytes, bytearray)):
            raw = raw.decode("utf-8", errors="replace").strip()
        try:
            value = float(raw) if raw not in (None, "") else None
        except (TypeError, ValueError):
            value = None

    if item["type"] == "bool":
        return bool(value) if value is not None else False
    if item["type"] == "choice":
        index = int(value) if value is not None else 0
        return index if 0 <= index < len(item["options"]) else 0
    if value is None or not math.isfinite(value):
        value = item["min"]
    return int(round(value)) if item["type"] == "int" else float(value)


def describe(params) -> Dict[str, Any]:
    """Everything the app needs to draw the tuning screen."""
    sections = []
    for section in SECTIONS:
        items = []
        for item in section["items"]:
            entry = {k: v for k, v in item.items() if k not in ("storage", "appOnly")}
            entry["value"] = read_value(params, item)
            items.append(entry)
        sections.append({"id": section["id"], "title": section["title"], "footer": section.get("footer", ""),
                         "enabledWhen": section["enabledWhen"], "items": items})
    return {"success": True, "version": SCHEMA_VERSION, "sections": sections}


def coerce(item: Dict[str, Any], value: Any) -> Any:
    """Validate a requested value and return what will actually be stored."""
    kind = item["type"]

    if kind == "bool":
        if isinstance(value, bool):
            return value
        raise TuningError(f"{item['title']} must be true or false.")

    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise TuningError(f"{item['title']} must be a number.")

    if kind == "choice":
        if value != int(value) or not 0 <= int(value) < len(item["options"]):
            raise TuningError(f"{item['title']} must be one of its {len(item['options'])} options.")
        return int(value)

    low, high, step = item["min"], item["max"], item["step"]
    clamped = min(max(float(value), low), high)
    snapped = low + round((clamped - low) / step) * step
    snapped = min(max(round(snapped, _decimals(step) + 2), low), high)
    return int(round(snapped)) if kind == "int" else float(round(snapped, _decimals(step)))


def set_value(params, key: Any, value: Any) -> Tuple[Dict[str, Any], int]:
    """Write one control. Returns (response body, HTTP status)."""
    item: Optional[Dict[str, Any]] = ITEMS.get(key) if isinstance(key, str) else None
    if item is None:
        return {"success": False, "error": "That is not a tuning control."}, 400
    try:
        applied = coerce(item, value)
    except TuningError as e:
        return {"success": False, "error": str(e)}, 400

    try:
        _write(params, item, applied)
    except Exception as e:
        return {"success": False, "error": f"The device could not save {item['title']}: {e}"}, 500

    # Report what was written, not a read-back: see _write.
    return {"success": True, "key": key, "value": applied}, 200


def _write(params, item: Dict[str, Any], applied: Any) -> None:
    """Store one control and wait until it is stored.

    openpilot's Params.put / put_bool hand the write to a background thread and return at once
    unless called with block=True. Without it, reading the control back straight away (or the
    app refreshing a moment later) still saw the OLD value, so the app showed every change
    bouncing back and needed it made twice, while the car had in fact taken the first one.
    """
    key = item["key"]
    if item["storage"] == "bool":
        put, stored = params.put_bool, bool(applied)
    elif item["storage"] == "int":
        put, stored = params.put, int(applied)
    else:
        put, stored = params.put, float(applied)
    try:
        put(key, stored, block=True)
    except TypeError:
        put(key, stored)   # a store with no block option (tests) writes at once anyway
