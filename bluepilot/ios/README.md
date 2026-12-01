# BP Tuner (iOS)

An iPhone companion for a comma 3X running this BluePilot fork. It talks to the
BluePilot Portal on the device over Wi-Fi.

Today it does one thing: a live graph of the raw accelerometer (X/Y/Z in m/s²,
104 samples per second, gravity included).

## What the comma 3X needs

- This branch installed. The app uses `GET /api/sensors/stream`, added in
  `bluepilot/backend/realtime/sensor_stream.py`.
- **Enable Web Routes Server** turned on in the BluePilot settings. That starts
  the portal on port 8088.
- The phone and the comma 3X on the same Wi-Fi network or hotspot.
- The car on. `sensord` only runs while the car is on, so with the car off the
  app connects and reports "no sensor data" instead of drawing a graph.

The stream is read-only. It subscribes to sensord's `accelerometer` messages and
writes nothing back.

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

`tools/mock_portal.py` serves the same stream with synthetic data (road noise and
a bump every few seconds), using the device's own stream code.

```bash
python3 bluepilot/ios/tools/mock_portal.py
```

Then run the app in the iOS Simulator and connect to `127.0.0.1`. Add `--offroad`
to the mock to see the car-off state.

## Using the graph

- Tap **X**, **Y** or **Z** to hide or show a trace. The number beside each is
  its latest raw value.
- **Center** subtracts each axis's average over the visible window, so the ~9.8
  m/s² of gravity stops hiding small bumps.
- **Peak-to-peak** is the max minus min of each axis over the visible window.
- Pause freezes the graph. Touch and drag on it to read the values at a point in time.

## Tests

The stream code is tested without a device:

```bash
python3 -m unittest bluepilot.backend.realtime.test_sensor_stream
```
