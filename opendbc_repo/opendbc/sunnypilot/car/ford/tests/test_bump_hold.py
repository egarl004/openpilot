# Unit tests for bump hold (accelerometer bump detection + bounded lateral input hold).
#
# Pure logic only: no CarController, no cereal. Runs anywhere:
#   python3 -m unittest opendbc.sunnypilot.car.ford.tests.test_bump_hold

import math
import unittest

from opendbc.sunnypilot.car.ford.bump_hold import (
  BumpDetector, BumpHold, HARD_DIVERGENCE, HOLD_MS_DEFAULT, MAX_HOLD_MS, MIN_COOLDOWN_TICKS, MIN_SPEED,
  SOFT_DIVERGENCE, SOFT_DIVERGENCE_TICKS, THRESHOLD_DEFAULT, THRESHOLD_MAX, THRESHOLD_MIN, WARMUP_S,
  sanitize_hold_ms, sanitize_threshold,
)

SAMPLE_DT = 1.0 / 104.0
STEP_DT = 0.05   # 20 Hz lateral tick
G = 9.81
V = 30.0         # m/s, well above MIN_SPEED


def warm(detector, gravity=(0.0, 0.0, G), seconds=WARMUP_S + 1.0, t0=0.0):
  """Feed steady samples until the detector trusts its gravity estimate. Returns the next t."""
  t = t0
  for _ in range(int(seconds / SAMPLE_DT)):
    detector.update(t, *gravity)
    t += SAMPLE_DT
  return t


class TestSanitize(unittest.TestCase):
  def test_threshold_is_clamped_and_defaulted(self):
    self.assertEqual(sanitize_threshold(0.0), THRESHOLD_MIN)
    self.assertEqual(sanitize_threshold(-5), THRESHOLD_MIN)
    self.assertEqual(sanitize_threshold(1e9), THRESHOLD_MAX)
    self.assertEqual(sanitize_threshold(4.5), 4.5)
    for junk in (None, "abc", float("nan"), float("inf"), b""):
      self.assertEqual(sanitize_threshold(junk), THRESHOLD_DEFAULT)

  def test_hold_time_never_exceeds_the_cap(self):
    self.assertEqual(sanitize_hold_ms(999999), MAX_HOLD_MS)
    self.assertEqual(sanitize_hold_ms(-1), 0)
    self.assertEqual(sanitize_hold_ms(250), 250)
    for junk in (None, "abc", float("nan"), float("inf")):
      self.assertEqual(sanitize_hold_ms(junk), HOLD_MS_DEFAULT)


class TestBumpDetector(unittest.TestCase):
  def test_silent_until_warmed_up(self):
    d = BumpDetector()
    t = 0.0
    levels = []
    for _ in range(int((WARMUP_S - 0.5) / SAMPLE_DT)):
      levels.append(d.update(t, 0.0, 0.0, G + 8.0 * math.sin(40 * t)))  # violent, but too early
      t += SAMPLE_DT
    self.assertFalse(d.ready)
    self.assertEqual(max(levels), 0.0)

  def test_vertical_jolt_is_measured(self):
    d = BumpDetector()
    t = warm(d)
    self.assertTrue(d.ready)
    self.assertLess(d.update(t, 0.0, 0.0, G), 0.05)
    self.assertAlmostEqual(d.update(t + SAMPLE_DT, 0.0, 0.0, G + 5.0), 5.0, delta=0.1)
    self.assertAlmostEqual(d.update(t + 2 * SAMPLE_DT, 0.0, 0.0, G - 4.0), 4.0, delta=0.1)

  def test_works_however_the_device_is_mounted(self):
    # Gravity mostly along x, tilted: a jolt along that same direction must read at full size.
    gravity = (G * math.cos(0.4), G * math.sin(0.4), 0.0)
    unit = tuple(g / G for g in gravity)
    d = BumpDetector()
    t = warm(d, gravity)
    jolted = tuple(g + 5.0 * u for g, u in zip(gravity, unit))
    self.assertAlmostEqual(d.update(t, *jolted), 5.0, delta=0.1)

  def test_braking_and_cornering_barely_register(self):
    d = BumpDetector()
    t = warm(d)
    # 6 m/s^2 of hard braking plus 3 m/s^2 of cornering, applied as a step: all horizontal.
    self.assertLess(d.update(t, -6.0, 3.0, G), 0.2)

  def test_sustained_horizontal_load_does_not_build_up(self):
    d = BumpDetector()
    t = warm(d)
    worst = 0.0
    for _ in range(int(5.0 / SAMPLE_DT)):  # 5 s of steady 3 m/s^2 cornering
      worst = max(worst, d.update(t, 0.0, 3.0, G))
      t += SAMPLE_DT
    self.assertLess(worst, THRESHOLD_MIN)

  def test_gap_in_samples_restarts_warmup(self):
    d = BumpDetector()
    t = warm(d)
    self.assertEqual(d.update(t + 1.0, 0.0, 0.0, G + 8.0), 0.0)  # sensord came back mid-jolt
    self.assertFalse(d.ready)

  def test_garbage_samples_are_ignored(self):
    d = BumpDetector()
    t = warm(d)
    self.assertEqual(d.update(t, float("nan"), 0.0, G), d.level)
    self.assertEqual(d.update(t - 1.0, 0.0, 0.0, G + 9.0), d.level)  # out of order
    self.assertTrue(d.ready)

  def test_implausible_gravity_disables_detection(self):
    d = BumpDetector()
    t = warm(d, gravity=(0.0, 0.0, 0.5))  # sensor reading nothing like 1 g
    self.assertFalse(d.ready)
    self.assertEqual(d.update(t, 0.0, 0.0, 8.0), 0.0)


class Harness:
  """Drives a BumpHold the way the car controller does: samples at 104 Hz, ticks at 20 Hz."""

  def __init__(self, hold_ms=300, threshold=3.0, enabled=True):
    self.events = []
    self.hold = BumpHold(STEP_DT, on_event=lambda name, **info: self.events.append((name, info)))
    self.hold.configure(enabled, threshold, hold_ms)
    self.t = 0.0
    self.n = 0
    self.quiet(WARMUP_S + 1.0)

  def quiet(self, seconds):
    for _ in range(int(seconds / SAMPLE_DT)):
      self.hold.add_sample(self.t, 0.0, 0.0, G)
      self.t += SAMPLE_DT

  def bump(self, size=6.0):
    self.hold.add_sample(self.t, 0.0, 0.0, G + size)
    self.t += SAMPLE_DT

  def tick(self, curvature=None, allowed=True, v_ego=V):
    """One lateral tick with a unique live model. Returns (used_curvature, used_model, live_model)."""
    self.n += 1
    live_model = f"model{self.n}"
    live_curvature = 0.001 if curvature is None else curvature
    used = self.hold.step(live_curvature, live_model, allowed, v_ego)
    self.quiet(STEP_DT)
    return used[0], used[1], live_model

  def ended(self):
    return [info["reason"] for name, info in self.events if name == "bump_hold_end"]


class TestBumpHold(unittest.TestCase):
  def test_disabled_never_holds(self):
    h = Harness(enabled=False)
    h.tick()
    h.bump(9.0)
    for _ in range(10):
      curvature, model, live = h.tick(curvature=0.002)
      self.assertEqual((curvature, model), (0.002, live))
    self.assertFalse(h.hold.active)
    self.assertEqual(h.events, [])

  def test_no_bump_means_live_inputs(self):
    h = Harness()
    for i in range(40):
      curvature, model, live = h.tick(curvature=0.001 + i * 1e-6)
      self.assertEqual(model, live)
      self.assertEqual(curvature, 0.001 + i * 1e-6)

  def test_holds_the_inputs_from_just_before_the_bump(self):
    h = Harness(hold_ms=300)
    h.tick(curvature=0.0010)
    _, _, pre_bump_model = h.tick(curvature=0.0011)
    h.bump()
    used = [h.tick(curvature=0.0012) for _ in range(6)]  # 300 ms = 6 ticks
    for curvature, model, live in used:
      self.assertEqual(curvature, 0.0011)
      self.assertEqual(model, pre_bump_model)
      self.assertNotEqual(model, live)
    curvature, model, live = h.tick(curvature=0.0012)
    self.assertEqual((curvature, model), (0.0012, live))
    self.assertEqual(h.ended(), ["timeout"])

  def test_hold_lasts_exactly_the_configured_time(self):
    for hold_ms in (50, 100, 300, 1000):
      h = Harness(hold_ms=hold_ms)
      h.tick()
      h.tick()
      h.bump()
      held = 0
      for _ in range(60):
        _, model, live = h.tick()
        if model != live:
          held += 1
        else:
          break
      self.assertEqual(held, hold_ms // 50, hold_ms)

  def test_holding_flag_matches_the_ticks_that_were_actually_held(self):
    # `holding` is what gets published and shown to the driver, so it must be true on exactly
    # the ticks that ran on held inputs -- including the last one, when `active` has already
    # dropped, and a 50 ms hold that starts and ends inside a single tick.
    for hold_ms in (50, 100, 300, 1000):
      h = Harness(hold_ms=hold_ms)
      h.tick()
      self.assertFalse(h.hold.holding)
      h.tick()
      h.bump()
      for _ in range(40):
        _, model, live = h.tick()
        self.assertEqual(h.hold.holding, model != live, hold_ms)

  def test_holding_flag_clears_when_a_hold_is_cut_short(self):
    h = Harness(hold_ms=1000)
    h.tick()
    h.tick()
    h.bump()
    h.tick()
    self.assertTrue(h.hold.holding)
    _, model, live = h.tick(allowed=False)
    self.assertEqual(model, live)
    self.assertFalse(h.hold.holding)

  def test_out_of_range_settings_cannot_stretch_the_hold(self):
    h = Harness(hold_ms=60_000)
    h.tick()
    h.tick()
    h.bump()
    held = sum(1 for _ in range(100) if (lambda r: r[1] != r[2])(h.tick()))
    self.assertEqual(held, MAX_HOLD_MS // 50)

  def test_zero_hold_time_never_holds(self):
    h = Harness(hold_ms=0)
    h.tick()
    h.tick()
    h.bump()
    _, model, live = h.tick()
    self.assertEqual(model, live)

  def test_more_bumps_do_not_extend_a_hold(self):
    h = Harness(hold_ms=200)
    h.tick()
    h.tick()
    h.bump()
    held = 0
    for _ in range(40):
      h.bump(9.0)  # the road never stops being rough
      _, model, live = h.tick()
      if model != live:
        held += 1
      else:
        break
    self.assertEqual(held, 4)

  def test_cooldown_gives_live_inputs_at_least_half_the_time(self):
    h = Harness(hold_ms=1000)
    h.tick()
    h.tick()
    states = []
    for _ in range(400):  # 20 s of continuous bumps
      h.bump(9.0)
      _, model, live = h.tick()
      states.append(model != live)
    self.assertLessEqual(sum(states), len(states) / 2 + 20)
    # ...and the longest unbroken hold is still the configured one.
    longest = max(len(run) for run in "".join("H" if s else "." for s in states).split("."))
    self.assertEqual(longest, 20)
    # After each hold there are at least as many live ticks as held ones.
    runs = "".join("H" if s else "." for s in states).strip(".").split("H" * 20)
    for gap in runs[1:-1]:
      self.assertGreaterEqual(len(gap), 20)

  def test_short_holds_still_get_a_minimum_cooldown(self):
    h = Harness(hold_ms=50)
    h.tick()
    h.tick()
    h.bump()
    _, model, live = h.tick()
    self.assertNotEqual(model, live)
    live_ticks = 0
    for _ in range(MIN_COOLDOWN_TICKS):
      h.bump(9.0)
      _, model, live = h.tick()
      self.assertEqual(model, live)
      live_ticks += 1
    self.assertEqual(live_ticks, MIN_COOLDOWN_TICKS)

  def test_not_allowed_blocks_a_hold_from_starting(self):
    h = Harness()
    h.tick()
    h.tick()
    h.bump()
    _, model, live = h.tick(allowed=False)  # e.g. driver has hands on the wheel
    self.assertEqual(model, live)
    self.assertFalse(h.hold.active)

  def test_needs_the_previous_tick_to_have_been_allowed_too(self):
    h = Harness()
    h.tick()
    h.tick(allowed=False)  # lateral only just became active
    h.bump()
    _, model, live = h.tick(allowed=True)
    self.assertEqual(model, live)

  def test_below_minimum_speed_never_holds(self):
    h = Harness()
    h.tick(v_ego=MIN_SPEED - 1)
    h.tick(v_ego=MIN_SPEED - 1)
    h.bump()
    _, model, live = h.tick(v_ego=MIN_SPEED - 1)
    self.assertEqual(model, live)

  def test_losing_permission_releases_immediately(self):
    h = Harness(hold_ms=1000)
    h.tick()
    h.tick()
    h.bump()
    _, model, live = h.tick()
    self.assertNotEqual(model, live)
    curvature, model, live = h.tick(curvature=0.0015, allowed=False)  # driver grabbed the wheel
    self.assertEqual((curvature, model), (0.0015, live))
    self.assertEqual(h.ended(), ["not_allowed"])

  def test_disabling_mid_hold_releases_immediately(self):
    h = Harness(hold_ms=1000)
    h.tick()
    h.tick()
    h.bump()
    h.tick()
    self.assertTrue(h.hold.active)
    h.hold.configure(False, 3.0, 1000)
    _, model, live = h.tick()
    self.assertEqual(model, live)
    self.assertEqual(h.ended(), ["disabled"])

  def test_large_path_change_releases_immediately(self):
    h = Harness(hold_ms=1000)
    h.tick(curvature=0.0)
    h.tick(curvature=0.0)
    h.bump()
    h.tick(curvature=0.0)
    self.assertTrue(h.hold.active)
    swerve = (HARD_DIVERGENCE * 1.1) / V ** 2
    curvature, model, live = h.tick(curvature=swerve)
    self.assertEqual((curvature, model), (swerve, live))
    self.assertEqual(h.ended(), ["diverged_hard"])

  def test_sustained_small_path_change_releases(self):
    h = Harness(hold_ms=1000)
    h.tick(curvature=0.0)
    h.tick(curvature=0.0)
    h.bump()
    drift = (SOFT_DIVERGENCE * 1.5) / V ** 2
    held = 0
    for _ in range(20):
      _, model, live = h.tick(curvature=drift)
      if model != live:
        held += 1
      else:
        break
    # The start tick, then SOFT_DIVERGENCE_TICKS - 1 more held ticks before the release tick.
    self.assertEqual(held, SOFT_DIVERGENCE_TICKS)
    self.assertEqual(h.ended(), ["diverged"])

  def test_brief_jitter_does_not_release(self):
    h = Harness(hold_ms=500)
    h.tick(curvature=0.0)
    h.tick(curvature=0.0)
    h.bump()
    jitter = (SOFT_DIVERGENCE * 1.5) / V ** 2
    pattern = [jitter, jitter, 0.0, -jitter, jitter, 0.0, jitter, -jitter, 0.0, 0.0]
    held = sum(1 for c in pattern if (lambda r: r[1] != r[2])(h.tick(curvature=c)))
    self.assertEqual(held, 10)  # full 500 ms
    self.assertEqual(h.ended(), ["timeout"])

  def test_no_hold_without_a_model(self):
    h = Harness()
    h.hold.step(0.001, None, True, V)
    h.hold.step(0.001, None, True, V)
    h.bump()
    self.assertEqual(h.hold.step(0.001, None, True, V), (0.001, None))

  def test_bump_below_threshold_is_ignored(self):
    h = Harness(threshold=5.0)
    h.tick()
    h.tick()
    h.bump(4.0)
    _, model, live = h.tick()
    self.assertEqual(model, live)

  def test_a_bump_during_cooldown_is_not_saved_for_later(self):
    h = Harness(hold_ms=250)
    h.tick()
    h.tick()
    h.bump()
    for _ in range(5):
      h.tick()
    self.assertFalse(h.hold.active)
    h.bump(9.0)  # lands in the cooldown
    for _ in range(40):
      _, model, live = h.tick()
      self.assertEqual(model, live)

  def test_event_callback_failure_cannot_break_control(self):
    def boom(name, **info):
      raise RuntimeError("logger down")

    hold = BumpHold(STEP_DT, on_event=boom)
    hold.configure(True, 3.0, 300)
    t = 0.0
    for _ in range(int((WARMUP_S + 1) / SAMPLE_DT)):
      hold.add_sample(t, 0.0, 0.0, G)
      t += SAMPLE_DT
    hold.step(0.001, "a", True, V)
    hold.step(0.001, "b", True, V)
    hold.add_sample(t, 0.0, 0.0, G + 6.0)
    self.assertEqual(hold.step(0.002, "c", True, V), (0.001, "b"))


if __name__ == "__main__":
  unittest.main()
