"""
BluePilot: optional tuning for Ford angle mode, wired into lateral_angle_ext.py. Both options
are off by default and change nothing until switched on. Pure logic: no CAN, no cereal, no numpy.

Smooth gain step (FordSmoothGainStep_ang)
-----------------------------------------
Angle mode multiplies the commanded curvature by a gain that is low on highway straights
(FordHighSpeedDampening_ang) and higher in curves (FordHighSpeedFactor_ang), moving from one to
the other as |curvature| goes from 0.0007 to 0.001 1/m. Stock picks that gain from the command
itself, which puts the switch inside the steering loop: when the two gains are far apart, a
command swinging across the band sees about three times the gain there that it sees either
side. Road clips (2026-12-02, 58 and 73 mph, gains 0.53 and 0.85) show the steering oscillation
largest, and in one case growing, exactly when the command swings across that band.

GainSchedule picks the gain from how curved the road is instead, using the larger of:
  - the model's plan for the next two seconds, averaged with its sign so the two halves of a
    swing cancel while a real curve does not. This is what lets the gain rise before a curve
    arrives instead of a second into it;
  - a slow average of the command itself, which holds the gain up through a curve after the
    plan ahead has already straightened, and stands in when there is no model;
  - the command minus a margin, so a command far beyond the band, which is a real curve and
    not an oscillation, still gets the curve gain at once.

lateral_angle_ext.py runs this every lateral tick whether or not the option is on and publishes
the result (controllerStateBP.angSmoothCurvature), so a drive with the option off still shows
what it would have chosen.

Highway lookahead (FordHighwayLookaheadMs_ang)
----------------------------------------------
The path angle is built partly from the model's curvature a short time ahead. Above 55 mph that
time is at most 0.20 s, while the same clips show the truck answering about 0.25 s after the
request. highway_lookahead_s() is extra lookup time, applied at highway speed only.
"""
import math

AHEAD_TIMES_S = (0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0)   # where the model's plan is sampled
ROAD_TAU_S = 0.5       # light smoothing of the plan's average; the averaging does most of the work
COMMAND_TAU_S = 0.75   # each of two stages: 0.8 Hz comes through at under a tenth, about 1.5 s behind
# How far past the top of the gain band (0.001) a command has to be before it raises the gain on
# its own: a command of 0.0017 reads as the bottom of the band, 0.002 as the top.
LARGE_COMMAND_MARGIN = 0.001

LOOKAHEAD_MAX_MS = 150
LOOKAHEAD_V_NONE_MS = 25.0 * 0.44704   # no extra lookahead at or below 25 mph
LOOKAHEAD_V_FULL_MS = 55.0 * 0.44704   # all of it at or above 55 mph


class GainSchedule:
  """The curvature to choose the angle-mode gain from, once per lateral tick."""

  def __init__(self, dt: float):
    self._road_alpha = dt / (ROAD_TAU_S + dt)
    self._command_alpha = dt / (COMMAND_TAU_S + dt)
    self.reset()

  def reset(self) -> None:
    """Forget the averages. The next update() starts them at that tick's values."""
    self._road = None
    self._command1 = None
    self._command2 = None
    self.value = 0.0

  def update(self, kappa_cmd: float, ahead=None) -> float:
    """
    kappa_cmd: this tick's command curvature, signed.
    ahead: the model's planned curvatures at AHEAD_TIMES_S, signed, or None without a model.
    Returns a curvature magnitude, never negative.
    """
    if not math.isfinite(kappa_cmd):
      return self.value

    planned = [k for k in ahead if math.isfinite(k)] if ahead else []
    # Signed mean: the two halves of a swing cancel, a steady curve does not.
    road = sum(planned) / len(planned) if planned else None

    if self._command1 is None or self._command2 is None:
      self._command1 = self._command2 = kappa_cmd
      self._road = kappa_cmd if road is None else road
    else:
      self._command1 += self._command_alpha * (kappa_cmd - self._command1)
      self._command2 += self._command_alpha * (self._command1 - self._command2)
      # Without a plan there is nothing to look ahead with; follow the slow command average.
      target = self._command2 if road is None else road
      self._road += self._road_alpha * (target - self._road)

    self.value = max(abs(self._command2), abs(self._road), abs(kappa_cmd) - LARGE_COMMAND_MARGIN)
    return self.value


def sanitize_lookahead_ms(value) -> int:
  """Clamp the user setting to 0..LOOKAHEAD_MAX_MS. Anything unreadable is 0 (stock behavior)."""
  try:
    if isinstance(value, bytes):
      value = value.decode("utf-8", errors="replace")
    value = float(value)
  except (TypeError, ValueError):
    return 0
  if not math.isfinite(value):
    return 0
  return int(min(max(value, 0.0), float(LOOKAHEAD_MAX_MS)))


def highway_lookahead_s(lookahead_ms, v_ego: float) -> float:
  """Extra model lookup time in seconds at this speed. Exactly 0.0 when the setting is 0."""
  ms = sanitize_lookahead_ms(lookahead_ms)
  if ms == 0 or not math.isfinite(v_ego):
    return 0.0
  share = (v_ego - LOOKAHEAD_V_NONE_MS) / (LOOKAHEAD_V_FULL_MS - LOOKAHEAD_V_NONE_MS)
  return ms / 1000.0 * min(max(share, 0.0), 1.0)
