#!/usr/bin/env python3
"""
controllerStateBP is built from three places that have to agree: the capnp struct
(cereal/custom.capnp), its Python mirror (opendbc/car/structs.py), and the settings snapshot
in bp_card_publisher.py. A field in one but not the others makes card.py raise on its first
publish, which stops the car from engaging, so check them against each other here.

Reads the sources rather than importing them, so it runs without a device:

  python3 -m unittest bluepilot.selfdrive.car.test_bp_card_publisher
"""

import ast
import os
import re
import unittest

try:
  from cereal import custom
except Exception:  # pycapnp not installed
  custom = None

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))


def _source(*parts):
  with open(os.path.join(REPO, *parts)) as f:
    return f.read()


def capnp_fields():
  """{field name: (ordinal, capnp type)} for struct ControllerStateBP."""
  body = re.search(r"struct ControllerStateBP [^{]*\{(.*?)\n\}", _source("cereal", "custom.capnp"), re.S).group(1)
  body = body[:body.index("enum LateralMode")]
  return {name: (int(ordinal), kind) for name, ordinal, kind in re.findall(r"^\s*(\w+)\s*@(\d+)\s*:\s*(\w+);", body, re.M)}


def dataclass_fields():
  """{field name: default} for class ControllerStateBP in structs.py. Enum defaults come back as None."""
  tree = ast.parse(_source("opendbc_repo", "opendbc", "car", "structs.py"))
  cls = next(n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == "ControllerStateBP")
  fields = {}
  for node in cls.body:
    if isinstance(node, ast.AnnAssign):
      fields[node.target.id] = node.value.value if isinstance(node.value, ast.Constant) else None
  return fields


def settings_cache_keys():
  tree = ast.parse(_source("bluepilot", "selfdrive", "car", "bp_card_publisher.py"))
  func = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_refresh_settings_cache")
  literal = next(n for n in ast.walk(func) if isinstance(n, ast.Dict))
  return [key.value for key in literal.keys]


class TestControllerStateBPIsConsistent(unittest.TestCase):
  def test_dataclass_and_capnp_have_the_same_fields(self):
    self.assertEqual(set(dataclass_fields()), set(capnp_fields()))

  def test_capnp_ordinals_are_unique_and_contiguous(self):
    ordinals = sorted(ordinal for ordinal, _ in capnp_fields().values())
    self.assertEqual(ordinals, list(range(len(ordinals))))

  def test_settings_snapshot_only_sets_real_fields(self):
    keys = settings_cache_keys()
    self.assertEqual(len(keys), len(set(keys)))
    self.assertFalse(set(keys) - set(dataclass_fields()))

  def test_every_menu_setting_field_is_published(self):
    # bms* fields mirror menu items; the two fingerprint ones are filled from CarParams instead.
    menu_fields = {name for name in capnp_fields() if name.startswith("bms")} - {"bmsFingerprintForced", "bmsFingerprint"}
    self.assertEqual(menu_fields, set(settings_cache_keys()))

  def test_defaults_fit_their_capnp_types(self):
    python_type = {"Bool": bool, "Float32": float, "Text": str, "UInt8": int, "UInt16": int}
    limits = {"UInt8": 255, "UInt16": 65535}
    capnp = capnp_fields()
    for name, default in dataclass_fields().items():
      kind = capnp[name][1]
      if kind == "LateralMode":
        continue
      self.assertIs(type(default), python_type[kind], name)
      if kind in limits:
        self.assertTrue(0 <= default <= limits[kind], name)

  def test_bump_hold_fields(self):
    capnp = capnp_fields()
    self.assertEqual(capnp["bumpHoldActive"][1], "Bool")
    self.assertEqual(capnp["bumpHoldLevel"][1], "Float32")
    # Hold time goes up to 1000 ms, which does not fit the UInt8 most menu fields use.
    self.assertEqual(capnp["bmsBumpHoldTimeMs"][1], "UInt16")

  def test_car_state_copies(self):
    # Every cs* field mirrors a carState value and must be filled in by _copy_car_state().
    source = _source("bluepilot", "selfdrive", "car", "bp_card_publisher.py")
    car_state = _source("opendbc_repo", "opendbc", "car", "car.capnp")
    copies = dict(re.findall(r"cs_bp\.(cs\w+) = (?:float|bool)\((?:CS|cruise)\.(\w+)\)", source))
    self.assertEqual(set(copies), {name for name in capnp_fields() if name.startswith("cs")})
    for field, attribute in copies.items():
      self.assertRegex(car_state, rf"\b{attribute} @\d+", f"{field} copies carState.{attribute}, which does not exist")
    # The stream's "car" channel must read exactly these, and nothing may subscribe to carState.
    stream = _source("bluepilot", "backend", "realtime", "sensor_stream.py")
    self.assertEqual(set(re.findall(r'"(cs[A-Z]\w+)"', stream)), set(copies))
    self.assertNotIn('_struct_channel("carState"', stream)

  def test_copying_car_state_fills_every_field(self):
    copy_car_state = self._function("_copy_car_state")

    class Anything:
      def __getattr__(self, name):
        return Anything() if name == "cruiseState" else 1.5
    out = type("Out", (), {})()
    copy_car_state(out, Anything())
    self.assertEqual(set(vars(out)), {name for name in capnp_fields() if name.startswith("cs")})
    for name, value in vars(out).items():
      self.assertIs(type(value), bool if capnp_fields()[name][1] == "Bool" else float, name)

  def _function(self, name):
    """One function out of bp_card_publisher.py, without importing the module (it needs the device)."""
    namespace = {}
    tree = ast.parse(_source("bluepilot", "selfdrive", "car", "bp_card_publisher.py"))
    func = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == name)
    exec(compile(ast.Module(body=[func], type_ignores=[]), "bp_card_publisher.py", "exec"), namespace)
    return namespace[name]

  def test_pscm_status_keys_are_real_fields(self):
    # carstate_ext.py builds the dict, bp_card_publisher.py copies it by key, capnp stores it.
    tree = ast.parse(_source("opendbc_repo", "opendbc", "sunnypilot", "car", "ford", "carstate_ext.py"))
    func = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "update_pscm_telemetry")
    produced = {key.value for key in next(n for n in ast.walk(func) if isinstance(n, ast.Dict)).keys}
    stored = {name for name in capnp_fields() if name.startswith(("pscm", "eps"))}
    self.assertEqual(produced, stored)
    publisher = _source("bluepilot", "selfdrive", "car", "bp_card_publisher.py")
    self.assertEqual(set(re.findall(r'pscm\["(\w+)"\]', publisher)), stored)
    # Every signal it reads has to exist in the DBC, or the whole block silently switches itself off.
    dbc = _source("opendbc_repo", "opendbc", "dbc", "ford_lincoln_base_pt.dbc")
    carstate_ext = _source("opendbc_repo", "opendbc", "sunnypilot", "car", "ford", "carstate_ext.py")
    block = carstate_ext[carstate_ext.index("def update_pscm_telemetry"):carstate_ext.index("def update_car_state_bp")]
    signals = re.findall(r'(?:la|epas)\["(\w+)"\]', block)
    self.assertEqual(len(signals), len(stored))
    for signal in signals:
      self.assertRegex(dbc, rf"SG_ {signal} :", signal)

  def test_pscm_status_reader_runs_and_gives_up_quietly(self):
    namespace = {}
    tree = ast.parse(_source("opendbc_repo", "opendbc", "sunnypilot", "car", "ford", "carstate_ext.py"))
    func = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "update_pscm_telemetry")
    exec(compile(ast.Module(body=[func], type_ignores=[]), "carstate_ext.py", "exec"), namespace)
    update = namespace["update_pscm_telemetry"]

    class Parser:
      def __init__(self, vl):
        self.vl = vl
    lane_assist = {"LatCtlSte_D_Stat": 2.0, "LatCtlLim_D_Stat": 1.0, "LatCtlCpblty_D_Stat": 2.0, "LaHandsOff_B_Actl": 1.0,
                   "TjaHandsOnCnfdnc_B_Est": 0.0, "LaActDeny_B_Actl": 0.0, "LaActAvail_D_Actl": 3.0}
    epas = {"SteMdule_I_Est": 12.35, "DrvSteActv_B_Stat": 0.0, "DrvSte_Tq_Actl": -0.4375}

    car_state = type("CarState", (), {})()
    update(car_state, Parser({"Lane_Assist_Data3_FD1": lane_assist, "EPAS_INFO": epas}))
    status = car_state.pscm_telemetry
    self.assertEqual((status["pscmLatCtlStat"], status["pscmLimStat"], status["pscmHandsOff"], status["epsMotorCurrent"]), (2, 1, True, 12.35))
    kinds = {"Bool": bool, "Float32": float, "UInt8": int}
    for name, value in status.items():
      self.assertIs(type(value), kinds[capnp_fields()[name][1]], name)
    self.assertFalse(hasattr(car_state, "lat_ctl_lim_stat"))

    # A car without the message: no exception, no status, and it stops looking.
    other = type("CarState", (), {})()
    update(other, Parser({"EPAS_INFO": epas}))
    self.assertFalse(hasattr(other, "pscm_telemetry"))
    self.assertTrue(other._pscm_telemetry_unavailable)
    update(other, Parser({"Lane_Assist_Data3_FD1": lane_assist, "EPAS_INFO": epas}))
    self.assertFalse(hasattr(other, "pscm_telemetry"))

  def test_pscm_status_is_not_wired_into_control(self):
    # lateral_angle_ext reads CS.lat_ctl_lim_stat if it exists. Telemetry must never create it.
    carstate_ext = _source("opendbc_repo", "opendbc", "sunnypilot", "car", "ford", "carstate_ext.py")
    self.assertNotRegex(carstate_ext, r"self\.lat_ctl_lim_stat\s*=")

  def test_lateral_telemetry_fills_every_field_with_the_right_type(self):
    copy = self._function("_copy_lateral_telemetry")
    # "ang" + capital: angleRateLimited is an older field with its own publisher line.
    wanted = {name for name in capnp_fields() if re.match(r"latTx|ang[A-Z]|pscm|eps", name)}
    pscm = {name: 1 for name in wanted if name.startswith(("pscm", "eps"))}
    CC = type("CC", (), {"latTx": (True, 0.02, 0.0, 0.0, 0.0, 0),
                         "angDebug": (1e-3, 0.56, 9e-4, 8e-4, 1.1e-3, 0.25, 0.5, 1.2e-3, 1.05e-3)})()
    CS = type("CS", (), {"pscm_telemetry": pscm})()
    out = type("Out", (), {})()
    copy(out, CC, CS)
    self.assertEqual(set(vars(out)), wanted)
    kinds = {"Bool": bool, "Float32": float, "UInt8": int}
    for name, value in vars(out).items():
      self.assertIs(type(value), kinds[capnp_fields()[name][1]], name)
    self.assertEqual((out.latTxActive, out.latTxPathAngle, out.angGain, out.angLookupTime), (True, 0.02, 0.56, 0.25))
    self.assertEqual((out.latTxPrecision, out.angRequest, out.angRollFiltered), (0, 1.2e-3, 1.05e-3))

  def test_lateral_telemetry_tolerates_a_controller_without_it(self):
    # Other brands' controllers, the stock path, or a car without the PSCM message.
    copy = self._function("_copy_lateral_telemetry")
    out = type("Out", (), {})()
    copy(out, object(), object())
    self.assertEqual(vars(out), {})
    CC = type("CC", (), {"latTx": (False, 0.0, 0.0, 1e-3, 0.0, 1), "angDebug": None})()
    copy(out, CC, type("CS", (), {"pscm_telemetry": None})())
    self.assertEqual(set(vars(out)), {name for name in capnp_fields() if name.startswith("latTx")})
    # A controller still handing over the shorter tuples of the previous version.
    older = type("Out", (), {})()
    CC = type("CC", (), {"latTx": (True, 0.02, 0.0, 0.0, 0.0), "angDebug": (1e-3, 0.56, 9e-4, 8e-4, 1.1e-3, 0.25, 0.5)})()
    copy(older, CC, object())
    self.assertFalse({"latTxPrecision", "angRequest", "angRollFiltered"} & set(vars(older)))
    self.assertEqual(older.angBlend, 0.5)

  def test_out_of_range_status_cannot_overflow_its_field(self):
    copy = self._function("_copy_lateral_telemetry")
    pscm = {name: 1 for name in capnp_fields() if name.startswith(("pscm", "eps"))}
    pscm.update(pscmLatCtlStat=999, pscmLimStat=-4)
    out = type("Out", (), {})()
    copy(out, object(), type("CS", (), {"pscm_telemetry": pscm})())
    self.assertEqual((out.pscmLatCtlStat, out.pscmLimStat), (255, 0))

  @unittest.skipUnless(custom, "pycapnp is not installed")
  def test_real_schema_accepts_the_dataclass_defaults(self):
    values = {name: ("openpilot" if default is None else default) for name, default in dataclass_fields().items()}
    values.update(bumpHoldActive=True, bumpHoldLevel=4.25, bmsBumpHoldTimeMs=1000)
    message = custom.ControllerStateBP.new_message(**values)
    self.assertTrue(message.bumpHoldActive)
    self.assertAlmostEqual(message.bumpHoldLevel, 4.25)
    self.assertEqual(message.bmsBumpHoldTimeMs, 1000)


if __name__ == "__main__":
  unittest.main()
