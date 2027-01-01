# BP Tuner (iOS)

An iPhone companion for a comma 3X running this BluePilot fork. It talks to the
BluePilot Portal on the device over Wi-Fi.

It has three tabs:

- **Sensors**: three status tiles (hands on the wheel, self-driving, bump hold) and a live
  graph of the accelerometer (104 samples per second), as raw X/Y/Z, as X/Y/Z with gravity
  removed, or as the single "jolt" number bump hold reacts to.
- **Tuning**: sliders and switches for the lateral tuning settings, including bump hold and
  an Experimental section. Changes are written to the comma 3X as you make them.
- **Events**: the clips saved with **Mark Event**, each with a name, a preview, and a file
  you can share.

**Mark Event** sits above the tab bar on every tab.

## What the comma 3X needs

- This branch installed. The app uses `GET /api/sensors/stream`
  (`bluepilot/backend/realtime/sensor_stream.py`) and `/api/tuning`
  (`bluepilot/backend/params/tuning.py`).
- **Enable Web Routes Server** turned on in the BluePilot settings. That starts
  the portal on port 8088.
- The phone and the comma 3X on the same Wi-Fi network or hotspot.
- The car on. `sensord` only runs while the car is on, so with the car off the
  app connects and reports "no sensor data" instead of drawing a graph.

The sensor stream is read-only. The tuning endpoint only accepts the settings the
on-device Lateral Tuning menu offers, and clamps every value to that menu's range.
The graph, the tiles and Mark Event need the car on; the Tuning tab works with the car off.

An app newer than the comma 3X's software still connects: it gets the channels that
software has, and says so under the tiles if hands and self-driving are missing.

Network names in the connection history come from the comma 3X
(`bluepilot/backend/system/identity.py`), so the app needs no location permission or Wi-Fi
entitlement. A comma 3X with older software is listed as "Unknown network" until it is updated.

## Connection history

The Connection sheet lists every comma 3X the app has reached, by Wi-Fi network name and then
address. Tap one to connect. The star moves it to **Favorites**, which are never dropped; the
12 most recent others are kept. Swipe left to remove one. The same address on two networks is
listed twice.

## Update flag

When the comma 3X isn't running the newest commit on its branch, a small orange arrow appears
in the navigation bar. Tap it to see how many commits behind it is. The app reads the running
commit from the comma 3X and compares it with the same repository and branch on GitHub (the ones
the comma 3X was installed from), each time it connects and every 15 minutes after.

- This works with device software from before this feature, too.
- The phone needs internet and the repository has to be public. If GitHub can't be reached, the
  flag keeps its last state and the sheet says why.
- Only commits are compared. Files edited by hand on the comma 3X don't raise the flag.
- An update that is downloaded but not installed still counts as needed.

## Run it on your iPhone

1. Create `Config/Local.xcconfig` (git-ignored) with your signing details:

   ```
   DEVELOPMENT_TEAM = <your 10-character Apple team ID>
   BP_BUNDLE_ID_PREFIX = <reverse-DNS prefix unique to you, e.g. com.yourname>
   ```

2. Open `BPTuner.xcodeproj` in Xcode, pick your iPhone as the run destination, and Run.
3. In the app, enter the comma 3X's IP address. iOS asks once for permission to
   reach devices on the local network; allow it.

## Run it without a comma 3X

`tools/mock_portal.py` stands in for the comma 3X. It plays a made-up highway drive on
every stream channel (road noise and a bump every 4 seconds, a gentle left-right weave,
hands on the wheel for 4 seconds in every 30, self-driving off for 8 seconds in every 60)
and keeps tuning settings in memory. It uses the device's own stream and tuning code, and
runs the car's real bump hold logic, so turning bump hold on in the Tuning tab makes the
Bump hold tile show holds.

```bash
python3 bluepilot/ios/tools/mock_portal.py
```

Then run the app in the iOS Simulator and connect to `127.0.0.1`. Add `--offroad`
to the mock to see the car-off state, or `--commit <older commit>` to see the update flag.

## Using the graph

- **Raw** shows X/Y/Z as the sensor reports them, gravity included. Tap **X**, **Y** or
  **Z** to hide or show a trace.
- **Centered** subtracts each axis's average over the visible window, so the ~9.8 m/s² of
  gravity stops hiding small bumps.
- **Bump** shows the jolt: how hard the device is being pushed along the direction of
  gravity, in m/s². The dashed line is bump hold's Sensitivity setting as stored on the
  comma 3X. A bump that crosses the line is one bump hold would react to.
- Pause freezes the graph. Touch and drag on it to read the values at a point in time.

## Status tiles

Each tile uses the car software's own definition, so it lights for exactly the condition
the driving code acts on.

- **Hands**: the driver-torque flag (`carState.steeringPressed`). It senses torque on the
  wheel, not touch, so hands resting lightly read as Off. This is the same flag that stops
  a bump hold from starting.
- **Self-driving**: whether the system is steering, controlling speed, or both
  (`carControl.latActive` and `longActive`).
- **Bump hold**: **Holding** while the car controller is steering from the inputs it had
  just before a bump. **Bump** when a jolt crossed the Sensitivity line but nothing was held
  (bump hold is off, or one of its conditions wasn't met). Otherwise **Armed** or **Off**,
  following the setting. Bump and Holding stay lit for a second so a 50 ms hold is visible.

## Event clips

Tap **Mark Event** when the car does something worth a closer look. The app saves what
the comma 3X streamed in the lead-in before the tap and the 5 seconds after, then asks
what it was: **Ping-ponging**, **Lateral rolling**, or **Other** with your own words. You
can skip that and name it later from the Events tab.

The lead-in is 10 seconds unless you pick 5 or 15 at the top of the Events tab. It only
exists while the app is open and connected, so keep it running while you drive. A clip
that came up short (pressed just after connecting, or the connection dropped) is still
saved and marked partial.

Each clip is one JSON file with every channel at full rate:

| Channel | Rate | What it holds |
|---|---|---|
| `accelerometer`, `gyroscope` | 104 Hz | raw IMU, device frame |
| `car` | 100 Hz | speed, acceleration, steering angle and rate, driver torque, hands-on flag, yaw rate, pedals, blinkers, cruise |
| `control` | 100 Hz | steering/speed active, requested curvature and acceleration, measured curvature |
| `output` | 100 Hz | curvature and acceleration the car controller actually sent |
| `bp` | 100 Hz | bump hold active and jolt level, steering limit flags, lateral mode |
| `model` | 20 Hz | lane line positions and confidence, the model's desired curvature and acceleration, lane change state |
| `lead` | 20 Hz | lead car distance and relative speed |
| `plan` | 20 Hz | target acceleration |
| `params` | 20 Hz | road roll, steering angle offset, steer ratio, tire stiffness |
| `steer` | 20 Hz | the steering frame as sent (path angle, path offset, curvature, curvature rate) and, in Angle mode, the curvature it came from, the gain applied, what that gain was chosen from, the model's predicted curvature and lookup time |
| `pscm` | 20 Hz | the steering system's own status off CAN: control state, limit state, hands-off flag, motor current, driver torque |
| `delay` | 4 Hz | the 3X's running estimate of steering delay |
| `pose` | 20 Hz | body roll and pitch, their rates, yaw rate and acceleration from the 3X's motion estimate |

Every channel lists its column names and units, every row starts with `t` (seconds on the
device's clock), and `markerT` is the tap on that same clock. The file also records the
lateral tuning settings as they were at the tap.

To get clips off the phone, use **Share File** on a clip or **Share All** in the Events
tab (AirDrop, Save to Files, Mail), or open the Files app: On My iPhone › BP Tuner › Events.

## Experimental tuning (Angle mode)

Four controls at the bottom of the Tuning tab. They exist only in the app, not on the comma
3X's own menu, and off and 0 are exactly the stock behavior.

- **Smooth Gain Step**: Angle mode passes a smaller share of the steering request on
  highway straights (High Speed Low Curve Factor) than in curves (High Speed Adjustment
  Factor), switching between the two as the request crosses a narrow band. With this on,
  that choice follows how curved the road is over the next two seconds instead of the
  instant request, so a request that swings back and forth no longer flips the gain with
  it. It does not apply during a lane change.
- **Highway Lookahead**: 0 to 150 ms added to how far ahead the steering request reads the
  model's plan. Full effect above 55 mph, none below 25 mph.
- **Roll Filter**: 0 to 100 %. Road clips show the wheel swinging about 0.8 times a second,
  at every speed, and swinging further than the request does at that rate. This takes that
  rate out of the request so the corrections stop feeding the swing. At 100 a swing in the
  request is cut to a tenth. The cost is that slow changes, such as a curve arriving, are
  answered later: about 0.18 s at 100, half that at 50. It cannot stop a swing the truck's
  steering keeps going by itself with a steady request.
- **Comfort Steering**: BluePilot asks the truck's steering system for its Precise response.
  With this on it asks for Comfortable, which is what Ford's own lane centering uses and what
  BluePilot already sends in the middle of a lane change. What the steering system does
  differently is not documented; the switch is there to find out whether it swings less.

The `steer` channel records what Smooth Gain Step would have chosen (`smoothCurvature`)
next to what was actually used (`gainCurvature`) whether or not the switch is on, so a
clip taken with it off shows what it would have done. The logic is in
`opendbc_repo/opendbc/sunnypilot/car/ford/gain_schedule.py`.

In the same way `request` is the steering request before the Roll Filter and `rollFiltered`
is what the filter makes of it at 100 %, recorded at any setting, and `precision` is what
was sent to the steering system (0 comfortable, 1 precise). The filter is in
`opendbc_repo/opendbc/sunnypilot/car/ford/roll_filter.py`.

## Bump hold

Off by default. Turn it on in the Tuning tab or on the comma 3X under
BluePilot → Lateral Tuning.

When the jolt crosses **Sensitivity**, steering keeps working from the planned path it
had just before the bump, for **Hold Time** (50 to 1000 ms). The aim is to stop camera
shake from a bump twitching the wheel.

A hold only starts above about 20 mph while the system is steering, with no hand torque
on the wheel, no blinker and no lane change. It ends early if any of those change, or if
the planned path moves away from the held one. After a hold, the next one cannot start
until at least as much time has passed again. The logic and its limits are in
`opendbc_repo/opendbc/sunnypilot/car/ford/bump_hold.py`.

To pick a Sensitivity, drive with the Bump graph open and bump hold off, and set the
line just under the bumps you want it to react to and above ordinary road texture.

## Tests

These run without a device:

```bash
python3 -m unittest bluepilot.backend.realtime.test_sensor_stream bluepilot.backend.params.test_tuning bluepilot.backend.system.test_identity bluepilot.selfdrive.car.test_bp_card_publisher
```

```bash
cd opendbc_repo && python3 -m unittest opendbc.sunnypilot.car.ford.tests.test_bump_hold opendbc.sunnypilot.car.ford.tests.test_gain_schedule
```

With `pycapnp` installed, the first command also checks every stream column against the
real cereal schema; without it those tests are skipped.

For checking the recording flow in the Simulator without touching the screen, debug builds
accept `-debugMarkAfter <seconds>` (presses Mark Event that long after data starts),
`-debugOpenNewestEvent YES` (opens the newest clip) and `-debugTuningScrollTo <control key>`
(opens the Tuning list at that control).
