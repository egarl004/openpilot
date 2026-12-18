"""
BluePilot: Publishes BP-specific messages from card.py.

Centralizes controllerStateBP and carStateBP message publishing so that
card.py only needs a single function call instead of inline BP blocks.
"""

import time

import cereal.messaging as messaging
from opendbc.car import structs
from openpilot.common.params import Params
from openpilot.selfdrive.car.helpers import convert_to_capnp

_SETTINGS_INTERVAL = 5.0  # re-read params at most every 5 s
_settings_last_read: float = 0.0
_settings_cache: dict = {}


def _get_bool(p: Params, key: str, default: bool = False) -> bool:
  try:
    return p.get_bool(key)
  except Exception:
    return default


def _get_float(p: Params, key: str, default: float = 0.0) -> float:
  try:
    v = p.get(key, return_default=True)
    if v in (None, b"", ""):
      return default
    if isinstance(v, bytes):
      v = v.decode("utf-8", errors="replace").strip("\x00")
    return float(v)
  except Exception:
    return default


def _get_int(p: Params, key: str, default: int = 0) -> int:
  try:
    v = p.get(key, return_default=True)
    if v in (None, b"", ""):
      return default
    if isinstance(v, bytes):
      v = v.decode("utf-8", errors="replace").strip("\x00")
    return max(0, min(255, int(float(v))))
  except Exception:
    return default


def _get_str(p: Params, key: str, default: str = "") -> str:
  try:
    v = p.get(key, return_default=True)
    if v is None:
      return default
    return v.decode("utf-8", errors="replace").strip("\x00") if isinstance(v, bytes) else str(v).strip()
  except Exception:
    return default


def _refresh_settings_cache() -> dict:
  """BluePilot-menu settings snapshot -- see custom.capnp ControllerStateBP for the field-by-field
  param-key mapping and the field-retirement convention. Keep this dict's keys in sync with the
  capnp/structs.py bms* field names (1:1, same order, same grouping comments)."""
  p = Params()
  return {
    # --- System ---
    "bmsUiDebugLogging":               _get_bool(p, "BPUIDebugLog"),
    "bmsConnectBackend":               _get_int(p, "BPConnectBackend", 0),
    "bmsWebRoutesServerEnabled":       _get_bool(p, "EnableWebRoutesServer"),
    "bmsPreferredWifiNetwork":         _get_str(p, "WifiFavoriteSSID"),
    # --- Vehicle ---
    "bmsShowBlueCruiseUiOnCluster":    _get_bool(p, "send_hands_free_cluster_msg"),
    "bmsTwelveVBatteryLimit":          _get_float(p, "vbatt_pause_charging", 11.8),
    # --- Visuals ---
    "bmsHideOnroadBorder":             _get_bool(p, "BPHideOnroadBorder"),
    "bmsDisableLaneLineStatusColor":   _get_bool(p, "BPDisableLaneLineStatusColor"),
    "bmsMinimalDrivingView":           _get_bool(p, "BPHideCameraView"),
    "bmsEightBitRacerTheme":           _get_str(p, "BPThemePack").strip().lower() == "rad_racer",
    "bmsRainbowLaneLines":             _get_bool(p, "BPRainbowLines"),
    "bmsShowBlindspotOverlay":         _get_bool(p, "ShowBlindspotOverlay", True),
    "bmsShowBrakeStatus":              _get_bool(p, "ShowBrakeStatus"),
    "bmsShowConfidenceBall":           _get_bool(p, "BPShowConfidenceBall", True),
    "bmsAnimateSteeringWheel":         _get_bool(p, "BPAnimateSteeringWheel", True),
    "bmsWheelIconStyle":               _get_int(p, "BPSteeringWheelIconStyle", 0),
    "bmsShowRadarLeadOverlay":         _get_bool(p, "FordPrefShowRadarLeadOverlay", True),
    "bmsRadarOverlaySize":             _get_int(p, "FordPrefRadarOverlaySize", 1),
    "bmsShowHybridBatteryStatus":      _get_bool(p, "FordPrefHybridBatteryStatus"),
    "bmsShowHybridPowerFlow":          _get_bool(p, "FordPrefHybridPowerFlow"),
    "bmsHybridDriveGaugeSize":         _get_int(p, "FordPrefHybridDriveGaugeSize", 1),
    "bmsHybridGaugeStyle":             _get_int(p, "FordPrefGaugeStyle", 0),
    "bmsHybridPowerFlowStyleRound":    _get_bool(p, "FordPrefHybridPowerFlowAlternate"),
    "bmsLowerRightDisplay":            _get_int(p, "mici_complication", 0),
    "bmsRainbowMode":                  _get_bool(p, "RainbowMode"),
    "bmsHideOnroadFade":               _get_bool(p, "mici_hide_onroad_fade"),
    # --- Longitudinal Tuning ---
    "bmsBypassBpLongitudinalControl":  _get_bool(p, "disable_BP_long_UI"),
    "bmsDisableDownhillCompensation":  _get_bool(p, "disable_downhill_comp_UI"),
    "bmsDisableFordRadarVisionOnly":   _get_bool(p, "disable_ford_radar_UI"),
    # --- Lateral Tuning ---
    "bmsDisableBpLateralControl":      _get_bool(p, "disable_BP_lat_UI"),
    "bmsPrimaryControlVariable":       _get_int(p, "FordPrefLateralControl", 0),
    "bmsDisableLaneChangeUnderSpeed":  _get_bool(p, "BlinkerPauseLaneChange"),
    "bmsMinimumSpeedToPauseLaneChange": _get_int(p, "BlinkerMinLateralControlSpeed", 20),
    "bmsShowLateralControlMode":       _get_bool(p, "BpShowLateralControl"),
    # --- Angle Tuning ---
    "bmsLowSpeedAdjustmentFactor":     _get_float(p, "FordLowSpeedFactor_ang", 1.0),
    "bmsHighSpeedAdjustmentFactor":    _get_float(p, "FordHighSpeedFactor_ang", 1.0),
    "bmsLaneChangeFactorHighAngle":    _get_float(p, "lane_change_factor_high_ang", 1.0),
    # --- Curvature Tuning ---
    "bmsEnableHumanTurnDetection":     _get_bool(p, "enable_human_turn_detection_curv", True),
    "bmsLaneChangeFactorHighCurvature": _get_float(p, "lane_change_factor_high_curv", 0.85),
    "bmsEnableLanePositioning":        _get_bool(p, "enable_lane_positioning_curv"),
    "bmsInLaneOffset":                 _get_float(p, "custom_path_offset_curv", 0.0),
    "bmsEnableLanefullMode":           _get_bool(p, "enable_lane_full_mode_curv"),
    "bmsUseCustomTuningProfile":       bool(_get_int(p, "custom_profile_curv", 0)),
    "bmsPredictedCurvatureBlendRatioHigh": _get_float(p, "pc_blend_ratio_high_C_UI_curv", 0.4),
    "bmsPredictedCurvatureBlendRatioLow":  _get_float(p, "pc_blend_ratio_low_C_UI_curv", 0.4),
    "bmsCenteringPidGain":             _get_float(p, "LC_PID_gain_UI_curv", 3.0),
    # --- Bump hold ---
    "bmsBumpHoldEnabled":              _get_bool(p, "FordBumpHoldEnabled"),
    "bmsBumpHoldSensitivity":          _get_float(p, "FordBumpHoldThreshold", 3.0),
    "bmsBumpHoldTimeMs":               max(0, min(65535, int(_get_float(p, "FordBumpHoldTimeMs", 300.0)))),
    # --- Optional angle tuning (app only) ---
    "bmsSmoothGainStep":               _get_bool(p, "FordSmoothGainStep_ang"),
    "bmsHighwayLookaheadMs":           _get_int(p, "FordHighwayLookaheadMs_ang", 0),
    "bmsRollFilter":                   max(0, min(100, _get_int(p, "FordRollFilter_ang", 0))),
    "bmsComfortSteering":              _get_bool(p, "FordComfortSteering_ang"),
  }


def _copy_car_state(cs_bp, CS) -> None:
  """carState values for the tuner stream -- see the cs* fields in custom.capnp ControllerStateBP."""
  cruise = CS.cruiseState
  cs_bp.csVEgo = float(CS.vEgo)
  cs_bp.csAEgo = float(CS.aEgo)
  cs_bp.csSteeringAngleDeg = float(CS.steeringAngleDeg)
  cs_bp.csSteeringRateDeg = float(CS.steeringRateDeg)
  cs_bp.csSteeringTorque = float(CS.steeringTorque)
  cs_bp.csSteeringTorqueEps = float(CS.steeringTorqueEps)
  cs_bp.csSteeringPressed = bool(CS.steeringPressed)
  cs_bp.csYawRate = float(CS.yawRate)
  cs_bp.csGasPressed = bool(CS.gasPressed)
  cs_bp.csBrakePressed = bool(CS.brakePressed)
  cs_bp.csLeftBlinker = bool(CS.leftBlinker)
  cs_bp.csRightBlinker = bool(CS.rightBlinker)
  cs_bp.csStandstill = bool(CS.standstill)
  cs_bp.csCruiseEnabled = bool(cruise.enabled)
  cs_bp.csCruiseSpeed = float(cruise.speed)


def _copy_lateral_telemetry(cs_bp, CC, car_state) -> None:
  """What the lateral code sent, how angle mode got there, and the PSCM's status -- see the
  lat*/ang*/pscm*/eps* fields in custom.capnp ControllerStateBP."""
  tx = getattr(CC, "latTx", None)
  if tx is not None:
    cs_bp.latTxActive = bool(tx[0])
    cs_bp.latTxPathAngle = float(tx[1])
    cs_bp.latTxPathOffset = float(tx[2])
    cs_bp.latTxCurvature = float(tx[3])
    cs_bp.latTxCurvatureRate = float(tx[4])
    if len(tx) > 5:
      cs_bp.latTxPrecision = max(0, min(255, int(tx[5])))
  debug = getattr(CC, "angDebug", None)
  if debug is not None:
    cs_bp.angKappaCmd = float(debug[0])
    cs_bp.angGain = float(debug[1])
    cs_bp.angGainCurvature = float(debug[2])
    cs_bp.angSmoothCurvature = float(debug[3])
    cs_bp.angPredictedCurvature = float(debug[4])
    cs_bp.angLookupTime = float(debug[5])
    cs_bp.angBlend = float(debug[6])
    if len(debug) > 8:
      cs_bp.angRequest = float(debug[7])
      cs_bp.angRollFiltered = float(debug[8])
  pscm = getattr(car_state, "pscm_telemetry", None)
  if pscm:
    cs_bp.pscmLatCtlStat = max(0, min(255, int(pscm["pscmLatCtlStat"])))
    cs_bp.pscmLimStat = max(0, min(255, int(pscm["pscmLimStat"])))
    cs_bp.pscmCapability = max(0, min(255, int(pscm["pscmCapability"])))
    cs_bp.pscmHandsOff = bool(pscm["pscmHandsOff"])
    cs_bp.pscmHandsOnConfident = bool(pscm["pscmHandsOnConfident"])
    cs_bp.pscmActDeny = bool(pscm["pscmActDeny"])
    cs_bp.pscmActAvail = max(0, min(255, int(pscm["pscmActAvail"])))
    cs_bp.epsMotorCurrent = float(pscm["epsMotorCurrent"])
    cs_bp.epsDriverActive = bool(pscm["epsDriverActive"])
    cs_bp.epsDriverTorque = float(pscm["epsDriverTorque"])


def publish_controller_state_bp(CI, pm, CS=None):
  """Publish controllerStateBP if the car controller reports lateralUncertainty."""
  global _settings_last_read, _settings_cache
  if hasattr(CI.CC, "lateralUncertainty"):
    cs_bp = structs.ControllerStateBP()
    cs_bp.lateralUncertainty = CI.CC.lateralUncertainty
    cs_bp.angleRateLimited = getattr(CI.CC, "angleRateLimited", False)
    cs_bp.curvatureRateLimited = getattr(CI.CC, "curvatureRateLimited", False)
    cs_bp.curvatureDeviationLimited = getattr(CI.CC, "curvatureDeviationLimited", False)
    cs_bp.humanTurnLateralPaused = bool(getattr(CI.CC, "humanTurnLateralPaused", False))
    cs_bp.stallBlipActive = bool(getattr(CI.CC, "stallBlipActive", False))
    # BluePilot: mode the controller actually ran, straight off the car controller (not Params).
    if getattr(CI.CC, "disable_BP_lat_UI", True):
      cs_bp.activeLateralMode = structs.ControllerStateBP.LateralMode.openpilot
    elif getattr(CI.CC, "primary_lateral_control", 0) == 1:
      cs_bp.activeLateralMode = structs.ControllerStateBP.LateralMode.angle
    else:
      cs_bp.activeLateralMode = structs.ControllerStateBP.LateralMode.curvature

    # BluePilot: bump hold, as the car controller ran it (not the params).
    cs_bp.bumpHoldActive = bool(getattr(CI.CC, "bumpHoldActive", False))
    cs_bp.bumpHoldLevel = float(getattr(CI.CC, "bumpHoldLevel", 0.0))

    # BluePilot: carState values for the tuner stream. Never let a bad value stop the publish.
    if CS is not None:
      try:
        _copy_car_state(cs_bp, CS)
      except Exception:
        pass

    # BluePilot: lateral frame as sent, angle-mode internals, PSCM status. Telemetry only.
    try:
      _copy_lateral_telemetry(cs_bp, CI.CC, CI.CS)
    except Exception:
      pass

    # BluePilot: settings snapshot -- refreshed at most every _SETTINGS_INTERVAL s so Params
    # reads don't add latency to every card.py tick.
    now = time.monotonic()
    if not _settings_cache or now - _settings_last_read >= _SETTINGS_INTERVAL:
      try:
        _settings_cache = _refresh_settings_cache()
      except Exception:
        pass
      _settings_last_read = now
    if _settings_cache:
      for field, value in _settings_cache.items():
        setattr(cs_bp, field, value)

    # BluePilot: fingerprint info -- plain attribute reads on CarParams, no Params round-trip
    # needed, so no caching required (fingerprint never changes after startup).
    CP = getattr(CI, "CP", None)
    if CP is not None:
      cs_bp.bmsFingerprintForced = bool(getattr(CP, "fingerprintSource", None) == "fixed")
      cs_bp.bmsFingerprint = str(getattr(CP, "carFingerprint", "") or "")

    cs_bp_capnp = convert_to_capnp(cs_bp)
    cs_bp_send = messaging.new_message('controllerStateBP')
    cs_bp_send.valid = True
    cs_bp_send.controllerStateBP = cs_bp_capnp
    pm.send('controllerStateBP', cs_bp_send)


def publish_car_state_bp(CI, pm, can_valid):
  """Publish carStateBP (hybrid drive gauge data) if available from car state."""
  if hasattr(CI.CS, 'car_state_bp_msg') and CI.CS.car_state_bp_msg is not None:
    cs_bp_send = CI.CS.car_state_bp_msg
    cs_bp_send.valid = can_valid
    pm.send('carStateBP', cs_bp_send)
