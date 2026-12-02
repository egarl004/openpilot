"""
BluePilot: bump hold for Ford lateral control (pure logic, no openpilot imports).

When the comma device's accelerometer sees a sharp vertical jolt (pothole, expansion joint), the
camera shakes and the driving model's path jitters for a moment. Bump hold bridges that moment:
for a short, bounded time the lateral strategy keeps working from the planner curvature and model
path it had on the lateral tick just before the jolt.

It substitutes the strategy's INPUTS and never touches its outputs. The strategy still runs every
tick with all of its own limiters (deviation-from-measured clip, rate limits, DBC clips), so what
reaches the bus obeys exactly the same rules as without the feature, and the strategy's internal
state stays consistent with what it transmitted. See bump_hold_ext.py for the wiring.

Off by default. A hold:
  * only starts while lateral control is actively steering above MIN_SPEED with no driver torque,
    blinker, lane change or human-turn handling in progress, on this tick and the previous one;
  * lasts at most the configured time (hard cap MAX_HOLD_MS) and is never extended by further
    bumps while it runs;
  * ends early the moment any start condition stops being true, or the planner's live curvature
    moves away from the held one (see SOFT_/HARD_DIVERGENCE), so a real change of path wins;
  * is followed by a cooldown at least as long as the hold itself, so on a continuously rough
    road the live path gets through at least half the time.
"""
import math

# --- detector ---
GRAVITY_TAU_S = 2.0           # time constant of the gravity estimate
WARMUP_S = 4.0                # samples needed before the gravity estimate is trusted
SAMPLE_GAP_RESET_S = 0.25     # a gap this long means sensord restarted; start over
GRAVITY_NORM_RANGE = (7.0, 12.5)  # m/s^2; outside this the estimate is not gravity, so don't detect

# --- user settings: limits and defaults ---
THRESHOLD_MIN = 1.0           # m/s^2 of vertical jolt
THRESHOLD_MAX = 10.0
THRESHOLD_DEFAULT = 3.0
MAX_HOLD_MS = 1000
HOLD_MS_DEFAULT = 300

# --- hold supervision ---
MIN_SPEED = 9.0               # m/s; below this the Ford code itself distrusts measured curvature
# Divergence between the planner's live curvature and the held one, as lateral acceleration.
# The position error a hold can add is bounded by 0.5 * divergence * t^2: 0.3 m/s^2 over the
# 1 s maximum is 0.15 m.
SOFT_DIVERGENCE = 0.3         # m/s^2; release if exceeded on SOFT_DIVERGENCE_TICKS ticks in a row
SOFT_DIVERGENCE_TICKS = 4
HARD_DIVERGENCE = 1.0         # m/s^2; release immediately
MIN_COOLDOWN_TICKS = 5


def _finite(value, default):
  try:
    value = float(value)
  except (TypeError, ValueError):
    return default
  return value if math.isfinite(value) else default


def sanitize_threshold(value) -> float:
  return min(max(_finite(value, THRESHOLD_DEFAULT), THRESHOLD_MIN), THRESHOLD_MAX)


def sanitize_hold_ms(value) -> int:
  return int(min(max(_finite(value, HOLD_MS_DEFAULT), 0), MAX_HOLD_MS))


class BumpDetector:
  """Size of the vertical jolt in raw accelerometer samples, in m/s^2.

  Gravity is tracked with a slow low-pass of the acceleration vector, which also gives the
  vertical direction however the device is mounted. The jolt is how far the newest sample is from
  that estimate ALONG gravity. Braking, accelerating and cornering push sideways to gravity, so
  they barely register; a bump pushes along it.
  """

  def __init__(self):
    self.reset()

  def reset(self) -> None:
    self._gravity = None
    self._last_t = None
    self._warm_s = 0.0
    self.level = 0.0

  @property
  def ready(self) -> bool:
    if self._gravity is None or self._warm_s < WARMUP_S:
      return False
    norm = math.sqrt(sum(g * g for g in self._gravity))
    return GRAVITY_NORM_RANGE[0] <= norm <= GRAVITY_NORM_RANGE[1]

  def update(self, t: float, x: float, y: float, z: float) -> float:
    """Feed one sample (t in seconds, monotonic). Returns the jolt size, 0 until ready."""
    if not all(math.isfinite(v) for v in (t, x, y, z)):
      return self.level

    if self._gravity is None or self._last_t is None or (t - self._last_t) > SAMPLE_GAP_RESET_S:
      self.reset()
      self._gravity = (x, y, z)
      self._last_t = t
      return 0.0

    dt = t - self._last_t
    if dt <= 0.0:
      return self.level  # duplicate or out-of-order sample
    self._last_t = t

    gx, gy, gz = self._gravity
    level = 0.0
    if self.ready:
      norm = math.sqrt(gx * gx + gy * gy + gz * gz)
      level = abs((x - gx) * gx + (y - gy) * gy + (z - gz) * gz) / norm

    alpha = 1.0 - math.exp(-dt / GRAVITY_TAU_S)
    self._gravity = (gx + alpha * (x - gx), gy + alpha * (y - gy), gz + alpha * (z - gz))
    self._warm_s += dt
    self.level = level
    return level


class BumpHold:
  """Decides, once per lateral tick, whether the strategy sees live or held inputs."""

  def __init__(self, step_dt: float, on_event=None):
    self._step_dt = step_dt
    self._on_event = on_event
    self.detector = BumpDetector()

    self.enabled = False
    self.threshold = THRESHOLD_DEFAULT
    self.hold_ticks = self._ticks(HOLD_MS_DEFAULT)

    self.active = False
    self.holding = False          # did the last step() hand back held inputs? (covers one-tick holds)
    self._pending_bump = 0.0      # largest jolt seen since the last tick, 0 if none crossed threshold
    self._ticks_left = 0
    self._started_ticks = 0
    self._cooldown = 0
    self._diverged_ticks = 0
    self._held = None             # (curvature, model) while active
    self._previous = None         # (curvature, model) of the last live tick
    self._previous_allowed = False

  def _ticks(self, hold_ms: int) -> int:
    return int(round(hold_ms / 1000.0 / self._step_dt))

  def configure(self, enabled, threshold, hold_ms) -> None:
    """Apply user settings. Anything out of range or unreadable is clamped or defaulted."""
    enabled = bool(enabled)
    if not enabled and self.enabled:
      self.detector.reset()
      self._pending_bump = 0.0
    self.enabled = enabled
    self.threshold = sanitize_threshold(threshold)
    self.hold_ticks = self._ticks(sanitize_hold_ms(hold_ms))

  def add_sample(self, t: float, x: float, y: float, z: float) -> None:
    """Feed one accelerometer sample. Call for every sample, at sensor rate."""
    if not self.enabled:
      return
    level = self.detector.update(t, x, y, z)
    if level > self.threshold:
      self._pending_bump = max(self._pending_bump, level)

  def step(self, curvature: float, model, allowed: bool, v_ego: float):
    """Run once per lateral tick. Returns the (curvature, model) the strategy should use.

    `allowed` is the caller's view of whether holding is acceptable right now (lateral active,
    no driver torque, no blinker, no lane change, ...). Speed is checked here.
    """
    self.holding = False
    bump, self._pending_bump = self._pending_bump, 0.0
    allowed = bool(allowed) and model is not None and v_ego > MIN_SPEED and math.isfinite(curvature)
    cooling = self._cooldown > 0
    if cooling:
      self._cooldown -= 1

    if self.active:
      reason = self._release_reason(curvature, allowed, v_ego)
      if reason is None:
        self._ticks_left -= 1
        held = self._held
        if self._ticks_left <= 0:
          self._release("timeout")
        self.holding = True
        return held
      self._release(reason)
    elif (self.enabled and bump > 0.0 and allowed and self._previous_allowed
          and not cooling and self.hold_ticks > 0 and self._previous is not None):
      self.active = True
      self._held = self._previous
      self._ticks_left = self.hold_ticks - 1
      self._started_ticks = self.hold_ticks
      self._diverged_ticks = 0
      self._emit("bump_hold_start", jolt=round(bump, 2), threshold=self.threshold,
                 hold_ms=int(round(self.hold_ticks * self._step_dt * 1000)), v_ego=round(v_ego, 1))
      held = self._held
      if self._ticks_left <= 0:
        self._release("timeout")
      self.holding = True
      return held

    self._previous = (curvature, model)
    self._previous_allowed = allowed
    return curvature, model

  def _release_reason(self, curvature: float, allowed: bool, v_ego: float):
    if not self.enabled:
      return "disabled"
    if not allowed:
      return "not_allowed"
    divergence = abs(curvature - self._held[0]) * v_ego * v_ego
    if divergence > HARD_DIVERGENCE:
      return "diverged_hard"
    self._diverged_ticks = self._diverged_ticks + 1 if divergence > SOFT_DIVERGENCE else 0
    if self._diverged_ticks >= SOFT_DIVERGENCE_TICKS:
      return "diverged"
    return None

  def _release(self, reason: str) -> None:
    held_ticks = self._started_ticks - max(self._ticks_left, 0)
    self.active = False
    self._held = None
    self._ticks_left = 0
    self._diverged_ticks = 0
    # Live inputs must flow for at least as long as they were just withheld.
    self._cooldown = max(held_ticks, MIN_COOLDOWN_TICKS)
    # A tick that ran on held inputs can't seed the next hold; step() records the next live one.
    self._previous = None
    self._previous_allowed = False
    self._emit("bump_hold_end", reason=reason, held_ms=int(round(held_ticks * self._step_dt * 1000)))

  def _emit(self, name: str, **info) -> None:
    if self._on_event is not None:
      try:
        self._on_event(name, **info)
      except Exception:
        pass  # logging must never affect control
