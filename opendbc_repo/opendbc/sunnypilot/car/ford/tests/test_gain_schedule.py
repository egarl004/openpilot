# Unit tests for the optional angle-mode tuning in gain_schedule.py.
#
# Pure logic only: no CarController, no cereal, no numpy. Runs anywhere:
#   python3 -m unittest opendbc.sunnypilot.car.ford.tests.test_gain_schedule

import math
import unittest

from opendbc.sunnypilot.car.ford.gain_schedule import (
  AHEAD_TIMES_S, LARGE_COMMAND_MARGIN, LOOKAHEAD_MAX_MS, LOOKAHEAD_V_FULL_MS, LOOKAHEAD_V_NONE_MS,
  GainSchedule, highway_lookahead_s, sanitize_lookahead_ms,
)

DT = 0.05              # 20 Hz lateral tick
BAND = (0.0007, 0.001)  # where lateral_angle_ext.py moves from the straight gain to the curve gain
LOW, HIGH = 0.53, 0.85  # the two gains in the road clips this was built from


def gain(curvature):
  """The interp lateral_angle_ext.py does on whatever curvature it is handed."""
  share = min(max((abs(curvature) - BAND[0]) / (BAND[1] - BAND[0]), 0.0), 1.0)
  return LOW + (HIGH - LOW) * share


def swinging(mean, amplitude, hz, seconds):
  return [mean + amplitude * math.sin(2 * math.pi * hz * i * DT) for i in range(int(seconds / DT))]


class TestGainSchedule(unittest.TestCase):
  def test_steady_curve_reads_as_itself(self):
    s = GainSchedule(DT)
    for _ in range(100):
      value = s.update(0.0009, [0.0009] * len(AHEAD_TIMES_S))
    self.assertAlmostEqual(value, 0.0009)

  def test_starts_at_the_current_value_instead_of_ramping_from_zero(self):
    # Engaging mid-curve must get the curve gain on the first tick.
    s = GainSchedule(DT)
    self.assertAlmostEqual(s.update(0.0012, [0.0012] * len(AHEAD_TIMES_S)), 0.0012)
    s.reset()
    self.assertEqual(s.value, 0.0)
    self.assertAlmostEqual(s.update(-0.0008), 0.0008)

  def test_never_negative_and_sign_does_not_matter(self):
    left, right = GainSchedule(DT), GainSchedule(DT)
    for k in swinging(0.0006, 0.0004, 0.8, 5):
      a = left.update(k, [k] * 7)
      b = right.update(-k, [-k] * 7)
      self.assertGreaterEqual(a, 0.0)
      self.assertAlmostEqual(a, b)

  def test_oscillation_across_the_band_barely_moves_the_gain(self):
    # The 73 mph clip: command swinging 0.5e-3..1.25e-3 at 0.74 Hz, straddling the band, in a
    # steady curve of 0.875e-3.
    commands = swinging(0.000875, 0.000375, 0.74, 10)
    settled = slice(int(5 / DT), None)
    stock = [gain(k) for k in commands]
    stock_swing = max(stock[settled]) - min(stock[settled])
    self.assertAlmostEqual(stock_swing, HIGH - LOW, places=2, msg="stock goes from one gain to the other every cycle")

    # With the plan showing the steady curve ahead, and with no model at all.
    for ahead in ([0.000875] * len(AHEAD_TIMES_S), None):
      s = GainSchedule(DT)
      smooth = [gain(s.update(k, ahead)) for k in commands]
      swing = max(smooth[settled]) - min(smooth[settled])
      self.assertLess(swing, 0.25 * stock_swing, f"plan ahead: {ahead is not None}")

  def test_even_a_plan_that_swings_with_the_command_is_damped(self):
    # Worst case for the look-ahead: the whole two-second plan swings in step with the command,
    # so averaging it cancels nothing. Only the light smoothing is left; it still has to help.
    commands = swinging(0.000875, 0.000375, 0.74, 10)
    s = GainSchedule(DT)
    smooth = [gain(s.update(k, [k] * len(AHEAD_TIMES_S))) for k in commands]
    settled = slice(int(5 / DT), None)
    self.assertLess(max(smooth[settled]) - min(smooth[settled]), 0.55 * (HIGH - LOW))

  def test_oscillation_on_a_straight_keeps_the_straight_gain(self):
    # Swinging +-0.9e-3 about zero: stock reaches into the band twice a cycle; on a straight road it should not.
    s = GainSchedule(DT)
    values = [s.update(k, [0.0] * len(AHEAD_TIMES_S)) for k in swinging(0.0, 0.0009, 0.8, 8)]
    self.assertLess(max(values[int(3 / DT):]), BAND[0])
    s = GainSchedule(DT)
    values = [s.update(k) for k in swinging(0.0, 0.0009, 0.8, 8)]
    self.assertLess(max(values[int(3 / DT):]), BAND[0], "and with no model")

  def test_gain_is_up_by_the_time_the_curve_arrives(self):
    # Straight road, then a 0.0012 curve the car reaches at t = 3 s. The plan shows each point
    # of the road as it comes within range; the command only rises once the car is in the curve.
    arrival, curve = 3.0, 0.0012
    s = GainSchedule(DT)
    at_arrival = None
    for i in range(int(6 / DT)):
      t = i * DT
      ahead = [curve if t + a >= arrival else 0.0 for a in AHEAD_TIMES_S]
      value = s.update(curve if t >= arrival else 0.0, ahead)
      if at_arrival is None and t >= arrival:
        at_arrival = value
      if t < arrival - 2.1:
        self.assertEqual(value, 0.0, "nothing in range yet")
    self.assertGreaterEqual(at_arrival, BAND[1], "full curve gain on arrival, not a second later")

  def test_gain_holds_through_the_curve_exit_then_comes_back_down(self):
    # The plan straightens about a second before the car does; the gain must not drop mid-curve.
    exit_at, curve = 4.0, 0.0012
    s = GainSchedule(DT)
    for i in range(int(12 / DT)):
      t = i * DT
      ahead = [curve if t + a < exit_at else 0.0 for a in AHEAD_TIMES_S]
      value = s.update(curve if t < exit_at else 0.0, ahead)
      if t < exit_at:
        self.assertGreaterEqual(value, BAND[1], f"still in the curve at {t:.2f} s")
    self.assertLess(value, 0.1 * BAND[0], "back to the straight gain well after the curve")

  def test_a_large_command_gets_the_curve_gain_at_once(self):
    s = GainSchedule(DT)
    for _ in range(100):
      s.update(0.0, [0.0] * 7)
    self.assertGreaterEqual(s.update(BAND[1] + LARGE_COMMAND_MARGIN), BAND[1])
    # ...but the peaks seen in the oscillation clips (up to 1.7e-3) stay below the band on their own.
    fresh = GainSchedule(DT)
    for _ in range(100):
      fresh.update(0.0, [0.0] * 7)
    self.assertLessEqual(fresh.update(0.0017, [0.0] * 7), BAND[0] + 1e-12)

  def test_missing_or_broken_plan_falls_back_to_the_command(self):
    for ahead in (None, [], [float("nan")] * 7, [float("inf"), float("nan")]):
      s = GainSchedule(DT)
      for _ in range(60):
        value = s.update(0.0009, ahead)
      self.assertAlmostEqual(value, 0.0009)

  def test_non_finite_command_is_ignored(self):
    s = GainSchedule(DT)
    before = s.update(0.0008)
    self.assertEqual(s.update(float("nan")), before)
    self.assertEqual(s.update(float("inf")), before)
    self.assertAlmostEqual(s.update(0.0008), before)


class TestHighwayLookahead(unittest.TestCase):
  def test_zero_setting_is_exactly_zero(self):
    for v in (0.0, 10.0, 25.0, 40.0):
      self.assertEqual(highway_lookahead_s(0, v), 0.0)

  def test_applies_at_highway_speed_only(self):
    self.assertEqual(highway_lookahead_s(100, LOOKAHEAD_V_NONE_MS), 0.0)
    self.assertEqual(highway_lookahead_s(100, 5.0), 0.0)
    self.assertAlmostEqual(highway_lookahead_s(100, LOOKAHEAD_V_FULL_MS), 0.100)
    self.assertAlmostEqual(highway_lookahead_s(100, 40.0), 0.100)
    middle = highway_lookahead_s(100, (LOOKAHEAD_V_NONE_MS + LOOKAHEAD_V_FULL_MS) / 2)
    self.assertAlmostEqual(middle, 0.050)

  def test_setting_is_clamped(self):
    self.assertEqual(sanitize_lookahead_ms(-50), 0)
    self.assertEqual(sanitize_lookahead_ms(10_000), LOOKAHEAD_MAX_MS)
    self.assertEqual(sanitize_lookahead_ms(80), 80)
    self.assertEqual(sanitize_lookahead_ms(b"120"), 120)
    self.assertAlmostEqual(highway_lookahead_s(10_000, 40.0), LOOKAHEAD_MAX_MS / 1000)

  def test_unreadable_setting_means_stock(self):
    for junk in (None, "abc", b"", float("nan"), float("inf"), object()):
      self.assertEqual(sanitize_lookahead_ms(junk), 0)
      self.assertEqual(highway_lookahead_s(junk, 40.0), 0.0)
    self.assertEqual(highway_lookahead_s(100, float("nan")), 0.0)


if __name__ == "__main__":
  unittest.main()
