# BP Tuner (iOS)

An iPhone companion for a comma 3X running this BluePilot fork. It talks to the
BluePilot Portal on the device over Wi-Fi.

It has two tabs:

- **Sensors**: a live graph of the accelerometer (104 samples per second), as raw X/Y/Z,
  as X/Y/Z with gravity removed, or as the single "jolt" number bump hold reacts to.
- **Tuning**: sliders and switches for the lateral tuning settings, including bump hold.
  Changes are written to the comma 3X as you make them.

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
The graph needs the car on; the Tuning tab works with the car off.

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

`tools/mock_portal.py` stands in for the comma 3X. It serves synthetic accelerometer data
(road noise and a bump every few seconds) and keeps tuning settings in memory, using the
device's own stream and tuning code.

```bash
python3 bluepilot/ios/tools/mock_portal.py
```

Then run the app in the iOS Simulator and connect to `127.0.0.1`. Add `--offroad`
to the mock to see the car-off state.

## Using the graph

- **Raw** shows X/Y/Z as the sensor reports them, gravity included. Tap **X**, **Y** or
  **Z** to hide or show a trace.
- **Centered** subtracts each axis's average over the visible window, so the ~9.8 m/s² of
  gravity stops hiding small bumps.
- **Bump** shows the jolt: how hard the device is being pushed along the direction of
  gravity, in m/s². The dashed line is bump hold's Sensitivity setting as stored on the
  comma 3X. A bump that crosses the line is one bump hold would react to.
- Pause freezes the graph. Touch and drag on it to read the values at a point in time.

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
python3 -m unittest bluepilot.backend.realtime.test_sensor_stream bluepilot.backend.params.test_tuning
```

```bash
cd opendbc_repo && python3 -m unittest opendbc.sunnypilot.car.ford.tests.test_bump_hold
```
