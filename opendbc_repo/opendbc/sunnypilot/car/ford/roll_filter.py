"""
BluePilot: roll filter for Ford angle mode, wired into lateral_angle_ext.py. Off (0 %) by
default, and at 0 % the command is passed through untouched. Pure logic: no CAN, no cereal, no
numpy.

Why
---
Road clips from three drives (2026-12-02, -04 and -10; 35 to 74 mph) show the same thing in every
"lateral rolling" event: the steering wheel swings about 0.8 times a second (0.65 to 1.06 Hz),
whatever the speed, a quarter of a cycle behind what the driving model asks for. The clips that
record the path angle sent show the wheel swinging 1.4 to 10 times as far as the command does at
that rate. The steering system answers a command near 0.8 Hz with more than it was asked for, so
every correction the model makes at that rate comes back larger: the loop feeds itself.

What
----
RollFilter is a notch: it takes the part of the command near 0.8 Hz out and leaves slow changes
(a curve arriving, a lane change) and fast ones alone. FordRollFilter_ang is how much of the
filtered command is used, 0 to 100 %:

    command sent = command + percent/100 * (filtered - command)

At 100 % a 0.8 Hz swing in the command is cut to a tenth, 0.65 and 1.05 Hz to under half. The
cost is that slow changes arrive late: about 0.18 s at 100 %, half that at 50 %. That cost is
why this is a dial and not a switch.

It cannot stop a swing the steering system starts and keeps going by itself with a steady
command (the clips show that too). It only stops our own corrections from feeding one.

lateral_angle_ext.py runs the filter every lateral tick whether or not the option is on and
publishes its input and output (controllerStateBP.angRequest, angRollFiltered), so a drive with
the option at 0 still shows what it would have sent.
"""
import math

CENTER_HZ = 0.8        # middle of the swing seen in the clips
POLE_DAMPING = 0.5     # width: reaches from about 0.5 to 1.3 Hz
ZERO_DAMPING = 0.05    # depth: 0.05 / 0.5 leaves a tenth at the centre
MAX_PERCENT = 100


class RollFilter:
  """The command with its 0.8 Hz content removed, once per lateral tick."""

  def __init__(self, dt: float):
    # (s^2 + 2*zz*w*s + w^2) / (s^2 + 2*zp*w*s + w^2), bilinear transform, warped so the centre
    # lands on CENTER_HZ exactly. Gain is 1 at standstill and at the top of the band.
    k = math.tan(math.pi * CENTER_HZ * dt)
    a0 = 1.0 + 2.0 * POLE_DAMPING * k + k * k
    self._b0 = (1.0 + 2.0 * ZERO_DAMPING * k + k * k) / a0
    self._b1 = (2.0 * k * k - 2.0) / a0
    self._b2 = (1.0 - 2.0 * ZERO_DAMPING * k + k * k) / a0
    self._a1 = self._b1
    self._a2 = (1.0 - 2.0 * POLE_DAMPING * k + k * k) / a0
    self.reset()

  def reset(self) -> None:
    """Forget the history. The next update() starts settled at that tick's command."""
    self._s1 = None
    self._s2 = None
    self.value = 0.0

  def update(self, command: float) -> float:
    """command: this tick's curvature command, signed. Returns the filtered command."""
    if not math.isfinite(command):
      return self.value
    if self._s1 is None or self._s2 is None:
      # Settled: as if the command had been this value for ever, so the output starts equal to it.
      self._s2 = (self._b2 - self._a2) * command
      self._s1 = (self._b1 - self._a1) * command + self._s2
      self.value = command
      return command
    out = self._b0 * command + self._s1
    self._s1 = self._b1 * command - self._a1 * out + self._s2
    self._s2 = self._b2 * command - self._a2 * out
    if not math.isfinite(out):
      # Cannot happen with finite input and these fixed coefficients; start over if it does.
      self.reset()
      return self.update(command)
    self.value = out
    return out


def sanitize_percent(value) -> int:
  """Clamp the user setting to 0..MAX_PERCENT. Anything unreadable is 0 (stock behavior)."""
  try:
    if isinstance(value, bytes):
      value = value.decode("utf-8", errors="replace")
    value = float(value)
  except (TypeError, ValueError):
    return 0
  if not math.isfinite(value):
    return 0
  return int(min(max(value, 0.0), float(MAX_PERCENT)))


def apply(command: float, filtered: float, percent) -> float:
  """The command to use. Exactly `command`, the same object untouched, when the setting is 0."""
  share = sanitize_percent(percent)
  if share == 0 or not math.isfinite(filtered) or not math.isfinite(command):
    return command
  return command + share / 100.0 * (filtered - command)
