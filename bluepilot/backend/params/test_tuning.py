#!/usr/bin/env python3
"""
Tests for the lateral tuning API. No device needed:

  python3 -m unittest bluepilot.backend.params.test_tuning
"""

import json
import math
import os
import re
import unittest

from bluepilot.backend.params import tuning

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))


class FakeParams:
    """Stores values the way openpilot's typed Params hands them back."""

    def __init__(self, values=None):
        self.values = dict(values or {})
        self.writes = []

    def get_bool(self, key):
        return bool(self.values.get(key, False))

    def get(self, key, return_default=False):
        return self.values.get(key)

    def put(self, key, value):
        self.writes.append((key, value))
        self.values[key] = value

    def put_bool(self, key, value):
        self.writes.append((key, value))
        self.values[key] = bool(value)


def item_of(body, key):
    return next(i for s in body["sections"] for i in s["items"] if i["key"] == key)


class TestDescribe(unittest.TestCase):
    def test_lists_every_control_with_its_value(self):
        params = FakeParams({"LC_PID_gain_UI_curv": 3.0, "FordPrefLateralControl": 1,
                             "enable_lane_positioning_curv": True, "FordBumpHoldTimeMs": 300})
        body = tuning.describe(params)
        self.assertTrue(body["success"])
        self.assertEqual(body["version"], tuning.SCHEMA_VERSION)
        self.assertEqual(item_of(body, "LC_PID_gain_UI_curv")["value"], 3.0)
        self.assertEqual(item_of(body, "FordPrefLateralControl")["value"], 1)
        self.assertIs(item_of(body, "enable_lane_positioning_curv")["value"], True)
        self.assertEqual(item_of(body, "FordBumpHoldTimeMs")["value"], 300)
        json.dumps(body)  # must be serializable as-is

    def test_unset_or_corrupt_values_fall_back_safely(self):
        params = FakeParams({"lane_change_factor_high_curv": b"not a number", "FordPrefLateralControl": 7})
        body = tuning.describe(params)
        self.assertEqual(item_of(body, "lane_change_factor_high_curv")["value"], 0.5)   # its minimum
        self.assertEqual(item_of(body, "FordPrefLateralControl")["value"], 0)
        self.assertIs(item_of(body, "FordBumpHoldEnabled")["value"], False)

    def test_int_backed_toggle_reads_as_bool(self):
        self.assertIs(item_of(tuning.describe(FakeParams({"custom_profile_curv": 1})), "custom_profile_curv")["value"], True)
        self.assertIs(item_of(tuning.describe(FakeParams({"custom_profile_curv": b"0"})), "custom_profile_curv")["value"], False)

    def test_storage_detail_is_not_exposed(self):
        for section in tuning.describe(FakeParams())["sections"]:
            for item in section["items"]:
                self.assertNotIn("storage", item)
                self.assertNotIn("appOnly", item)


class TestSetValue(unittest.TestCase):
    def test_writes_typed_values(self):
        params = FakeParams()
        body, status = tuning.set_value(params, "LC_PID_gain_UI_curv", 12.5)
        self.assertEqual((status, body["value"]), (200, 12.5))
        self.assertEqual(params.writes[-1], ("LC_PID_gain_UI_curv", 12.5))
        self.assertIsInstance(params.writes[-1][1], float)

        body, status = tuning.set_value(params, "FordBumpHoldTimeMs", 450)
        self.assertEqual((status, body["value"]), (200, 450))
        self.assertIsInstance(params.writes[-1][1], int)

        body, status = tuning.set_value(params, "FordBumpHoldEnabled", True)
        self.assertEqual((status, body["value"]), (200, True))
        self.assertEqual(params.writes[-1], ("FordBumpHoldEnabled", True))

        body, status = tuning.set_value(params, "custom_profile_curv", True)
        self.assertEqual(params.writes[-1], ("custom_profile_curv", 1))
        self.assertIs(body["value"], True)

        body, status = tuning.set_value(params, "FordPrefLateralControl", 1)
        self.assertEqual((status, body["value"]), (200, 1))

    def test_out_of_range_values_are_clamped_not_stored_raw(self):
        params = FakeParams()
        for key, item in tuning.ITEMS.items():
            if item["type"] not in ("int", "float"):
                continue
            body, _ = tuning.set_value(params, key, 1e12)
            self.assertEqual(body["value"], item["max"], key)
            body, _ = tuning.set_value(params, key, -1e12)
            self.assertEqual(body["value"], item["min"], key)

    def test_bump_hold_time_can_never_exceed_one_second(self):
        body, _ = tuning.set_value(FakeParams(), "FordBumpHoldTimeMs", 60_000)
        self.assertEqual(body["value"], 1000)

    def test_values_snap_to_the_step_grid(self):
        params = FakeParams()
        self.assertEqual(tuning.set_value(params, "lane_change_factor_high_curv", 0.87)[0]["value"], 0.85)
        self.assertEqual(tuning.set_value(params, "FordLowSpeedFactor_ang", 1.004)[0]["value"], 1.0)
        self.assertEqual(tuning.set_value(params, "FordBumpHoldTimeMs", 274)[0]["value"], 250)
        self.assertEqual(tuning.set_value(params, "FordBumpHoldThreshold", 3.14159)[0]["value"], 3.1)
        self.assertEqual(tuning.set_value(params, "custom_path_offset_curv", -0.21)[0]["value"], -0.2)

    def test_stored_floats_carry_no_rounding_noise(self):
        params = FakeParams()
        for i in range(21):
            value = tuning.set_value(params, "custom_path_offset_curv", -0.5 + 0.05 * i)[0]["value"]
            self.assertEqual(value, round(value, 2))

    def test_write_waits_until_the_value_is_stored(self):
        # openpilot's Params stores a write in the background unless asked to block. The answer
        # to the app, and a read straight afterwards, must both already show the new value.
        class LazyParams(FakeParams):
            def __init__(self, values=None):
                super().__init__(values)
                self.pending = []

            def put(self, key, value, block=False):
                if block:
                    FakeParams.put(self, key, value)
                else:
                    self.pending.append((key, value))

            def put_bool(self, key, value, block=False):
                if block:
                    FakeParams.put_bool(self, key, value)
                else:
                    self.pending.append((key, bool(value)))

        params = LazyParams()
        for key, value in (("FordSmoothGainStep_ang", True), ("FordHighwayLookaheadMs_ang", 80),
                           ("FordRollFilter_ang", 50), ("FordComfortSteering_ang", True),
                           ("FordHighSpeedDampening_ang", 0.75), ("FordPrefLateralControl", 1)):
            body, status = tuning.set_value(params, key, value)
            self.assertEqual((status, body["value"]), (200, value), key)
            self.assertEqual(tuning.read_value(params, tuning.ITEMS[key]), value, f"{key} not stored yet when the answer went out")
        self.assertEqual(params.pending, [], "a write was left to the background")

    def test_answer_is_what_was_stored(self):
        params = FakeParams()
        body, status = tuning.set_value(params, "FordHighwayLookaheadMs_ang", 999)
        self.assertEqual((status, body["value"]), (200, 150))
        body, status = tuning.set_value(params, "FordRollFilter_ang", 250)
        self.assertEqual((status, body["value"]), (200, 100))
        body, status = tuning.set_value(params, "custom_profile_curv", True)
        self.assertEqual((status, body["value"], params.values["custom_profile_curv"]), (200, True, 1))

    def test_unknown_keys_are_refused(self):
        params = FakeParams()
        for key in ("OpenpilotEnabledToggle", "DongleId", "SshEnabled", "", None, 5, ["a"]):
            body, status = tuning.set_value(params, key, True)
            self.assertEqual(status, 400, key)
            self.assertFalse(body["success"])
        self.assertEqual(params.writes, [])

    def test_wrong_types_are_refused(self):
        params = FakeParams()
        bad = [
            ("LC_PID_gain_UI_curv", "12"), ("LC_PID_gain_UI_curv", None), ("LC_PID_gain_UI_curv", True),
            ("LC_PID_gain_UI_curv", float("nan")), ("LC_PID_gain_UI_curv", float("inf")), ("LC_PID_gain_UI_curv", [1]),
            ("FordBumpHoldEnabled", 1), ("FordBumpHoldEnabled", "true"), ("FordBumpHoldEnabled", None),
            ("FordPrefLateralControl", 2), ("FordPrefLateralControl", -1), ("FordPrefLateralControl", 0.5),
            ("FordPrefLateralControl", True),
        ]
        for key, value in bad:
            body, status = tuning.set_value(params, key, value)
            self.assertEqual(status, 400, (key, value))
        self.assertEqual(params.writes, [])

    def test_device_write_failure_is_reported(self):
        class Broken(FakeParams):
            def put(self, key, value):
                raise OSError("disk full")

        body, status = tuning.set_value(Broken(), "LC_PID_gain_UI_curv", 1.0)
        self.assertEqual(status, 500)
        self.assertIn("disk full", body["error"])


class TestSchemaConsistency(unittest.TestCase):
    """The schema repeats facts that live elsewhere in the repo. Catch drift."""

    def test_schema_is_well_formed(self):
        keys = [item["key"] for section in tuning.SECTIONS for item in section["items"]]
        self.assertEqual(len(keys), len(set(keys)), "duplicate control")
        for section in tuning.SECTIONS:
            for item in section["items"]:
                for dep in list(item["enabledWhen"]) + list(section["enabledWhen"]):
                    self.assertIn(dep, tuning.ITEMS, f"{item['key']} depends on unknown control {dep}")
                if item["type"] in ("int", "float"):
                    self.assertLess(item["min"], item["max"])
                    steps = (item["max"] - item["min"]) / item["step"]
                    self.assertTrue(math.isclose(steps, round(steps), abs_tol=1e-6), f"{item['key']}: max is off the step grid")

    def test_every_control_is_a_registered_param_of_the_right_type(self):
        with open(os.path.join(REPO, "common", "params_keys.h")) as f:
            registered = dict(re.findall(r'\{"(\w+)",\s*\{[^,]+,\s*(\w+)', f.read()))
        for key, item in tuning.ITEMS.items():
            self.assertIn(key, registered, f"{key} is not in params_keys.h")
            self.assertEqual(registered[key].lower(), item["storage"], key)

    def test_ranges_match_the_on_device_menu(self):
        with open(os.path.join(REPO, "selfdrive", "ui", "bp", "layouts", "settings", "bluepilot.py")) as f:
            source = f.read()
        pattern = re.compile(
            r'param="(\w+)",\s*min_value=([-\d.]+),\s*max_value=([-\d.]+),\s*step=([-\d.]+)')
        on_device = {m[0]: tuple(float(x) for x in m[1:]) for m in pattern.findall(source)}
        checked = 0
        for key, item in tuning.ITEMS.items():
            if item.get("appOnly"):
                self.assertNotIn(f'"{key}"', source, f"{key} is marked app-only but the on-device menu uses it")
                continue
            if item["type"] in ("int", "float"):
                self.assertIn(key, on_device, f"{key} has no stepper in the on-device menu")
                self.assertEqual(on_device[key], (float(item["min"]), float(item["max"]), float(item["step"])), key)
                checked += 1
        self.assertGreaterEqual(checked, 14)

    def test_app_only_controls_match_the_code_that_reads_them(self):
        # No on-device menu to agree with, so their limits are checked against the controller instead.
        import importlib.util
        def load(name):
            path = os.path.join(REPO, "opendbc_repo", "opendbc", "sunnypilot", "car", "ford", f"{name}.py")
            spec = importlib.util.spec_from_file_location(name, path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
        gain_schedule, roll_filter = load("gain_schedule"), load("roll_filter")

        app_only = {key for key, item in tuning.ITEMS.items() if item.get("appOnly")}
        self.assertEqual(app_only, {"FordSmoothGainStep_ang", "FordHighwayLookaheadMs_ang",
                                    "FordRollFilter_ang", "FordComfortSteering_ang"})
        strength = tuning.ITEMS["FordRollFilter_ang"]
        self.assertEqual((strength["min"], strength["max"]), (0, roll_filter.MAX_PERCENT))
        self.assertEqual(roll_filter.sanitize_percent(strength["max"]), strength["max"])
        lookahead = tuning.ITEMS["FordHighwayLookaheadMs_ang"]
        self.assertEqual((lookahead["min"], lookahead["max"]), (0, gain_schedule.LOOKAHEAD_MAX_MS))
        self.assertEqual(gain_schedule.sanitize_lookahead_ms(lookahead["max"]), lookahead["max"])

        with open(os.path.join(REPO, "common", "params_keys.h")) as f:
            defaults = dict(re.findall(r'\{"(\w+)",\s*\{[^,]+,\s*\w+,\s*"([^"]*)"', f.read()))
        self.assertEqual(defaults["FordSmoothGainStep_ang"], "0", "must ship switched off")
        self.assertEqual(defaults["FordHighwayLookaheadMs_ang"], "0", "must ship at stock")
        self.assertEqual(defaults["FordRollFilter_ang"], "0", "must ship at stock")
        self.assertEqual(defaults["FordComfortSteering_ang"], "0", "must ship switched off")

        with open(os.path.join(REPO, "opendbc_repo", "opendbc", "sunnypilot", "car", "ford", "lateral_angle_ext.py")) as f:
            reader = f.read()
        for key in app_only:
            self.assertIn(f'"{key}"', reader, f"nothing reads {key}")

    def test_bump_hold_limits_match_the_controller(self):
        import importlib.util
        path = os.path.join(REPO, "opendbc_repo", "opendbc", "sunnypilot", "car", "ford", "bump_hold.py")
        spec = importlib.util.spec_from_file_location("bump_hold", path)
        bump_hold = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bump_hold)

        threshold = tuning.ITEMS["FordBumpHoldThreshold"]
        self.assertEqual((threshold["min"], threshold["max"]), (bump_hold.THRESHOLD_MIN, bump_hold.THRESHOLD_MAX))
        self.assertEqual(tuning.ITEMS["FordBumpHoldTimeMs"]["max"], bump_hold.MAX_HOLD_MS)

        with open(os.path.join(REPO, "common", "params_keys.h")) as f:
            header = f.read()
        defaults = dict(re.findall(r'\{"(FordBumpHold\w+)",\s*\{[^,]+,\s*\w+,\s*"([^"]*)"', header))
        self.assertEqual(defaults["FordBumpHoldEnabled"], "0", "bump hold must ship turned off")
        self.assertEqual(float(defaults["FordBumpHoldThreshold"]), bump_hold.THRESHOLD_DEFAULT)
        self.assertEqual(int(defaults["FordBumpHoldTimeMs"]), bump_hold.HOLD_MS_DEFAULT)


if __name__ == "__main__":
    unittest.main()
