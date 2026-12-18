# Unit tests for the angle-mode roll filter in roll_filter.py.
#
# Pure logic only: no CarController, no cereal, no numpy. Runs anywhere:
#   python3 -m unittest opendbc.sunnypilot.car.ford.tests.test_roll_filter

import math
import unittest

from opendbc.sunnypilot.car.ford.roll_filter import CENTER_HZ, MAX_PERCENT, RollFilter, apply, sanitize_percent

DT = 0.05   # 20 Hz lateral tick


def swing(hz, seconds, mean=0.0, amplitude=0.001):
  return [mean + amplitude * math.sin(2 * math.pi * hz * i * DT) for i in range(int(seconds / DT))]


def passed(hz, percent=100, mean=0.0):
  """Share of a steady swing at `hz` that is left in the command, measured after it has settled."""
  f = RollFilter(DT)
  command = swing(hz, 40.0, mean)
  out = [apply(x, f.update(x), percent) for x in command]
  tail = slice(len(out) // 2, None)

  def size(xs):   # RMS about the mean: unlike peak to peak, not fooled by where the samples land
    mean = sum(xs) / len(xs)
    return math.sqrt(sum((x - mean) ** 2 for x in xs) / len(xs))
  return size(out[tail]) / size(command[tail])


def lag_s(hz, percent=100):
  """How far behind the command the output runs at `hz`, from the zero crossings of the last cycles."""
  f = RollFilter(DT)
  command = swing(hz, 60.0)
  out = [apply(x, f.update(x), percent) for x in command]

  def last_rise(xs):
    for i in range(len(xs) - 1, 0, -1):
      if xs[i - 1] < 0.0 <= xs[i]:
        return (i - 1 + (0.0 - xs[i - 1]) / (xs[i] - xs[i - 1])) * DT
    raise AssertionError("no crossing")
  lag = last_rise(out) - last_rise(command)
  period = 1.0 / hz
  return (lag + period / 2) % period - period / 2


class TestRollFilter(unittest.TestCase):
  def test_the_swing_seen_on_the_road_is_removed(self):
    self.assertLess(passed(CENTER_HZ), 0.12)
    # The clips put it anywhere from 0.65 to 1.06 Hz.
    for hz in (0.65, 0.7, 0.9, 1.05):
      self.assertLess(passed(hz), 0.5, hz)

  def test_slow_and_fast_changes_come_through(self):
    for hz in (0.02, 0.05, 0.1):
      self.assertGreater(passed(hz), 0.97, hz)
    for hz in (4.0, 6.0):
      self.assertGreater(passed(hz), 0.9, hz)
    # Never larger than what went in, at any rate.
    for tenth in range(1, 95):
      self.assertLess(passed(tenth / 10.0), 1.001, tenth / 10.0)

  def test_a_steady_curve_is_not_changed(self):
    f = RollFilter(DT)
    for _ in range(400):
      out = f.update(0.0021)
    self.assertAlmostEqual(out, 0.0021, places=12)

  def test_swing_on_top_of_a_curve_keeps_the_curve(self):
    f = RollFilter(DT)
    out = [f.update(x) for x in swing(CENTER_HZ, 40.0, mean=0.0015, amplitude=0.0005)]
    tail = out[len(out) // 2:]
    self.assertAlmostEqual(sum(tail) / len(tail), 0.0015, delta=2e-5)
    self.assertLess(max(tail) - min(tail), 0.12 * 0.001)

  def test_starts_settled_at_the_current_command(self):
    # Engaging mid-curve: the first output is the command, and it stays there, no start-up wobble.
    f = RollFilter(DT)
    outs = [f.update(0.003) for _ in range(100)]
    for out in outs:
      self.assertAlmostEqual(out, 0.003, places=12)
    f.reset()
    self.assertEqual(f.update(-0.001), -0.001)

  def test_step_into_a_curve(self):
    # A notch answers a step at once, eases off for the half second in which the steering
    # system would otherwise be overshooting, then comes back. Pin that shape down so a change
    # to the constants that makes it sag deeper, ring, or settle somewhere else is noticed.
    f = RollFilter(DT)
    for _ in range(40):
      f.update(0.0)
    outs = [f.update(0.002) / 0.002 for _ in range(200)]
    self.assertGreater(outs[0], 0.85)
    self.assertGreater(min(outs), 0.48)
    self.assertLess(outs.index(min(outs)) * DT, 0.5)
    self.assertLess(max(outs), 1.10)
    for out in outs[int(1.5 / DT):]:
      self.assertAlmostEqual(out, 1.0, delta=0.03)
    self.assertAlmostEqual(outs[-1], 1.0, delta=1e-4)
    # At half strength the easing off is half as deep.
    f.reset()
    f.update(0.0)
    half = [apply(0.002, f.update(0.002), 50) / 0.002 for _ in range(200)]
    self.assertGreater(min(half), 0.74)
    self.assertLess(max(half), 1.05)

  def test_delay_on_slow_changes_is_what_the_app_says(self):
    # tuning.py tells the user "about 0.18 s at 100".
    self.assertAlmostEqual(lag_s(0.05), 0.18, delta=0.02)
    self.assertAlmostEqual(lag_s(0.05, percent=50), 0.09, delta=0.02)
    self.assertLess(lag_s(0.3), 0.25)

  def test_setting_scales_how_much_is_removed(self):
    left = [passed(CENTER_HZ, percent) for percent in (0, 20, 50, 80, 100)]
    self.assertAlmostEqual(left[0], 1.0, places=12)
    self.assertEqual(left, sorted(left, reverse=True))
    self.assertAlmostEqual(left[2], 0.55, delta=0.03)

  def test_zero_is_exactly_the_command(self):
    f = RollFilter(DT)
    for x in swing(CENTER_HZ, 5.0):
      self.assertIs(apply(x, f.update(x), 0), x)
    self.assertIs(apply(0.001, float("nan"), 100), 0.001)

  def test_setting_is_clamped_and_unreadable_means_off(self):
    self.assertEqual([sanitize_percent(v) for v in (0, 30, 100, 250, -5, 49.9)], [0, 30, MAX_PERCENT, MAX_PERCENT, 0, 49])
    self.assertEqual([sanitize_percent(v) for v in (None, b"", b"abc", "x", float("nan"), float("inf"), [])], [0] * 7)
    self.assertEqual([sanitize_percent(v) for v in (b"70", "40")], [70, 40])

  def test_bad_samples_are_ignored(self):
    f = RollFilter(DT)
    f.update(0.001)
    before = f.update(0.0012)
    self.assertEqual(f.update(float("nan")), before)
    self.assertEqual(f.update(float("inf")), before)
    self.assertTrue(math.isfinite(f.update(0.0012)))

  def test_same_input_gives_same_output(self):
    a, b = RollFilter(DT), RollFilter(DT)
    command = swing(0.8, 10.0, mean=0.001) + swing(0.3, 10.0)
    self.assertEqual([a.update(x) for x in command], [b.update(x) for x in command])


if __name__ == "__main__":
  unittest.main()
