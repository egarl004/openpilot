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
    namespace = {}
    tree = ast.parse(_source("bluepilot", "selfdrive", "car", "bp_card_publisher.py"))
    func = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_copy_car_state")
    exec(compile(ast.Module(body=[func], type_ignores=[]), "bp_card_publisher.py", "exec"), namespace)

    class Anything:
      def __getattr__(self, name):
        return Anything() if name == "cruiseState" else 1.5
    out = type("Out", (), {})()
    namespace["_copy_car_state"](out, Anything())
    self.assertEqual(set(vars(out)), {name for name in capnp_fields() if name.startswith("cs")})
    for name, value in vars(out).items():
      self.assertIs(type(value), bool if capnp_fields()[name][1] == "Bool" else float, name)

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
