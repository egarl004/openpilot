"""
BluePilot: wires bump hold (see bump_hold.py) into the Ford CarController.

Mixed into CarController as BumpHoldExt. Two entry points:

  update_bump_hold()   every control frame: refresh settings, feed accelerometer samples.
  bump_hold_inputs()   once per lateral tick: returns the (actuators, model) the lateral strategy
                       should read. Live objects unless a hold is active.

With FordBumpHoldEnabled off (the default) nothing is subscribed, nothing is parsed, and
bump_hold_inputs() returns the live objects untouched.

Any exception in here turns the feature off for the rest of the drive and falls back to live
inputs. A fault in an optional comfort feature must never take down the car controller.
"""
import cereal.messaging as messaging
from opendbc.car import DT_CTRL
from opendbc.car.ford.values import CarControllerParams
from opendbc.sunnypilot.car.ford.bump_hold import BumpHold, HOLD_MS_DEFAULT, THRESHOLD_DEFAULT
from opendbc.sunnypilot.car.ford.lateral_curv_ext import PrimaryLateralControl
from openpilot.common.swaglog import cloudlog

PARAMS_REFRESH_FRAMES = 50  # re-read settings every 0.5 s


class BumpHoldExt:
  def __init__(self, CP, CP_SP):
    self.bump_hold = BumpHold(CarControllerParams.STEER_STEP * DT_CTRL, on_event=self._log_bump_hold_event)
    self._bump_hold_sock = None
    self._bump_hold_faulted = False
    # Published in controllerStateBP (bp_card_publisher.py).
    self.bumpHoldActive = False   # the last lateral tick ran on held inputs
    self.bumpHoldLevel = 0.0      # m/s^2: largest jolt in the newest accelerometer samples

  @staticmethod
  def _log_bump_hold_event(name, **info):
    cloudlog.event(name, **info)

  def _bump_hold_fault(self, where):
    self._bump_hold_faulted = True
    self.bumpHoldActive = False
    self.bumpHoldLevel = 0.0
    self.bump_hold.configure(False, THRESHOLD_DEFAULT, HOLD_MS_DEFAULT)
    cloudlog.exception(f"bump hold disabled for this drive: fault in {where}")

  def update_bump_hold(self, params, frame):
    """Call every control frame, before the lateral block."""
    if self._bump_hold_faulted:
      return
    try:
      if frame % PARAMS_REFRESH_FRAMES == 0:
        self.bump_hold.configure(
          params.get_bool("FordBumpHoldEnabled"),
          params.get("FordBumpHoldThreshold", return_default=True),
          params.get("FordBumpHoldTimeMs", return_default=True),
        )

      if not self.bump_hold.enabled:
        self.bumpHoldActive = False
        self.bumpHoldLevel = 0.0
        return
      if self._bump_hold_sock is None:
        self._bump_hold_sock = messaging.sub_sock('accelerometer', conflate=False)

      # Every sample matters for catching a short spike, so drain rather than take the latest.
      peak = None
      for msg in messaging.drain_sock(self._bump_hold_sock):
        event = msg.accelerometer
        if event.which() != 'acceleration':
          continue
        v = event.acceleration.v
        if len(v) < 3:
          continue
        t_ns = event.timestamp if event.timestamp > 0 else msg.logMonoTime
        self.bump_hold.add_sample(t_ns * 1e-9, v[0], v[1], v[2])
        peak = max(peak or 0.0, self.bump_hold.detector.level)
      if peak is not None:
        self.bumpHoldLevel = peak
    except Exception:
      self._bump_hold_fault("update_bump_hold")

  def bump_hold_inputs(self, CC, CS, actuators):
    """Call once per lateral tick. Returns (actuators, model) for the lateral strategy."""
    model = self.model
    if self._bump_hold_faulted:
      return actuators, model
    try:
      lane_change = model is not None and model.meta.laneChangeState in (1, 2, 3)

      # Is the active strategy mid-handover to or from the driver? Then stay out of its way.
      # Each strategy only maintains its own flags, so only read the ones for the mode in use.
      if getattr(self, 'disable_BP_lat_UI', False):
        handover = False
      elif self.primary_lateral_control == PrimaryLateralControl.angle:
        handover = getattr(self, 'angle_human_turn_active', False) or getattr(self, 'angle_stall_blip_active', False)
      else:
        handover = getattr(self, 'human_turn', False) or getattr(self, 'post_reset_ramp_active', False)

      allowed = bool(
        CC.latActive
        and not lane_change
        and not handover
        and not CS.out.steeringPressed
        and not CS.out.leftBlinker and not CS.out.rightBlinker
        and not CS.out.standstill
      )
      curvature, held_model = self.bump_hold.step(float(actuators.curvature), model, allowed, float(CS.out.vEgoRaw))
      self.bumpHoldActive = self.bump_hold.holding
      if held_model is model and curvature == actuators.curvature:
        return actuators, model

      held_actuators = actuators.as_builder()
      held_actuators.curvature = curvature
      return held_actuators, held_model
    except Exception:
      self._bump_hold_fault("bump_hold_inputs")
      return actuators, self.model
