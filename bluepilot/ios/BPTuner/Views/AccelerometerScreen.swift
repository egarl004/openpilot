import SwiftUI

struct AccelerometerScreen: View {
    let stream: SensorStream
    /// Bump hold's Sensitivity setting on the device, if it has been loaded.
    let deviceThreshold: Double?
    /// Whether bump hold is switched on in the device's settings, if they have been loaded.
    let bumpHoldEnabled: Bool?
    let editConnection: () -> Void

    @AppStorage("graphWindowSeconds") private var window: Double = 10
    @AppStorage("graphMode") private var mode: GraphMode = .raw
    @State private var visibleAxes: Set<Axis> = Set(Axis.allCases)
    @State private var frozen: FrozenGraph?

    private var threshold: Double { deviceThreshold ?? BumpSignal.defaultThreshold }

    private static let windows: [Double] = [5, 10, 30]

    var body: some View {
        VStack(spacing: 12) {
            StatusRow(stream: stream, editConnection: editConnection)
            StatusTiles(status: stream.status,
                        bumpHoldEnabled: bumpHoldEnabled,
                        needsDeviceUpdate: stream.phase == .live && !stream.channelNames.contains(StreamChannel.car))

            // Refreshed a few times a second; the graph itself redraws every display frame.
            TimelineView(.periodic(from: .now, by: 0.2)) { _ in
                VStack(spacing: 12) {
                    if mode == .bump {
                        let stats = BumpStats(history: currentSamples(lead: BumpSignal.leadIn),
                                              window: window, threshold: threshold)
                        BumpLegend(stats: stats, threshold: threshold, fromDevice: deviceThreshold != nil)
                        graphCard
                        BumpCountRow(stats: stats, window: window)
                    } else {
                        let stats = WindowStats(samples: currentSamples())
                        AxisLegend(stats: stats, visibleAxes: $visibleAxes)
                        graphCard
                        PeakToPeakRow(stats: stats, window: window)
                    }
                }
            }

            controls
        }
        .padding(.horizontal, 16)
        .padding(.bottom, 12)
        .background(Color(.systemGroupedBackground))
        .onChange(of: stream.phase) { _, phase in
            // A frozen view of a stream that has gone away would look like live-but-stuck data.
            if phase == .idle { frozen = nil }
        }
    }

    private var graphCard: some View {
        AccelGraphView(stream: stream, window: window, mode: mode,
                       visibleAxes: visibleAxes, threshold: threshold, frozen: frozen)
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .padding(.vertical, 6)
            .background(Color.chartSurface, in: RoundedRectangle(cornerRadius: 12))
            .overlay(alignment: .topLeading) {
                Text(unitCaption)
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                    .padding(.leading, 46)
                    .padding(.top, 10)
            }
            .overlay {
                if stream.buffer.isEmpty && frozen == nil {
                    Text("No samples yet")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                }
            }
    }

    private var unitCaption: String {
        switch mode {
        case .raw: "m/s²"
        case .centered: "m/s², mean removed"
        case .bump: "m/s², vertical jolt"
        }
    }

    private var controls: some View {
        VStack(spacing: 10) {
            Picker("Graph shows", selection: $mode) {
                ForEach(GraphMode.allCases) { mode in
                    Text(mode.label).tag(mode)
                }
            }
            .pickerStyle(.segmented)

            HStack(spacing: 12) {
                Picker("Time window", selection: $window) {
                    ForEach(Self.windows, id: \.self) { seconds in
                        Text("\(Int(seconds)) s").tag(seconds)
                    }
                }
                .pickerStyle(.segmented)

                Button {
                    togglePause()
                } label: {
                    Label(frozen == nil ? "Pause" : "Resume", systemImage: frozen == nil ? "pause.fill" : "play.fill")
                        .labelStyle(.iconOnly)
                        .frame(width: 28, height: 20)
                }
                .buttonStyle(.borderedProminent)
                .disabled(frozen == nil && stream.buffer.isEmpty)
            }
        }
    }

    private func togglePause() {
        if frozen != nil {
            frozen = nil
        } else if let now = stream.displayNow(at: .now) {
            // Keep the longest window's worth (plus the bump detector's warm-up) so the window
            // and mode pickers still work while paused.
            let longest = (Self.windows.max() ?? window) + BumpSignal.leadIn
            frozen = FrozenGraph(now: now, samples: stream.buffer.samples(since: now - longest))
        }
    }

    /// Samples in the visible window, plus `lead` seconds before it.
    private func currentSamples(lead: Double = 0) -> [SensorSample] {
        if let frozen {
            return frozen.samples.filter { $0.t >= frozen.now - window - lead }
        }
        guard let now = stream.displayNow(at: .now) else { return [] }
        return stream.buffer.samples(since: now - window - lead)
    }
}

/// What the bump detector made of the visible window.
private struct BumpStats {
    var latest: Float?
    var peak: Float = 0
    var bumps = 0

    init(history: [SensorSample], window: Double, threshold: Double) {
        guard let newest = history.last else { return }
        let levels = BumpSignal.levels(for: history)
        let start = history.firstIndex { $0.t >= newest.t - window } ?? history.count
        let visible = levels[start...]
        latest = visible.last
        peak = visible.max() ?? 0
        bumps = BumpSignal.bumpCount(in: history[start...], levels: visible, above: Float(threshold))
    }
}

private struct BumpLegend: View {
    let stats: BumpStats
    let threshold: Double
    let fromDevice: Bool

    var body: some View {
        HStack(spacing: 8) {
            chip {
                RoundedRectangle(cornerRadius: 2).fill(Color.joltSeries).frame(width: 14, height: 4)
                Text("Jolt").font(.subheadline.weight(.semibold))
                Spacer(minLength: 0)
                Text(stats.latest.map { Double($0).formatted(.number.precision(.fractionLength(2))) } ?? "–")
                    .font(.subheadline.monospacedDigit())
            }
            chip {
                Text(fromDevice ? "Sensitivity" : "Sensitivity (default)")
                    .font(.subheadline.weight(.semibold))
                    .lineLimit(1)
                    .minimumScaleFactor(0.8)
                Spacer(minLength: 0)
                Text(threshold.formatted(.number.precision(.fractionLength(1))))
                    .font(.subheadline.monospacedDigit())
            }
        }
    }

    private func chip(@ViewBuilder content: () -> some View) -> some View {
        HStack(spacing: 6, content: content)
            .padding(.horizontal, 10)
            .padding(.vertical, 8)
            .frame(maxWidth: .infinity)
            .background(Color(.secondarySystemGroupedBackground), in: RoundedRectangle(cornerRadius: 10))
            .accessibilityElement(children: .combine)
    }
}

private struct BumpCountRow: View {
    let stats: BumpStats
    let window: Double

    var body: some View {
        HStack(spacing: 8) {
            Text(stats.latest == nil
                 ? "Waiting for samples"
                 : "^[\(stats.bumps) bump](inflect: true) over the line in the last \(Int(window)) s")
                .font(.footnote)
                .foregroundStyle(.secondary)
            Spacer(minLength: 4)
            Text("Peak \(Double(stats.peak).formatted(.number.precision(.fractionLength(2))))")
                .font(.footnote.monospacedDigit())
        }
        .padding(.horizontal, 4)
    }
}

/// Latest value and spread of each axis over the visible window.
private struct WindowStats {
    var latest: SensorSample?
    var peakToPeak: [Float] = [0, 0, 0]

    init(samples: [SensorSample]) {
        latest = samples.last
        guard let first = samples.first else { return }
        var lo = [first.x, first.y, first.z]
        var hi = lo
        for sample in samples {
            for axis in Axis.allCases {
                lo[axis.rawValue] = min(lo[axis.rawValue], sample[axis])
                hi[axis.rawValue] = max(hi[axis.rawValue], sample[axis])
            }
        }
        peakToPeak = zip(hi, lo).map { $0 - $1 }
    }
}

private struct StatusRow: View {
    let stream: SensorStream
    let editConnection: () -> Void

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Image(systemName: icon)
                .foregroundStyle(tint)
                .frame(width: 22)
            VStack(alignment: .leading, spacing: 2) {
                Text(title).font(.subheadline.weight(.semibold))
                if let detail {
                    Text(detail)
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            Spacer(minLength: 8)
            Button(stream.host.isEmpty ? "Connect" : "Change", action: editConnection)
                .font(.subheadline)
        }
        .padding(12)
        .background(Color(.secondarySystemGroupedBackground), in: RoundedRectangle(cornerRadius: 12))
    }

    private var icon: String {
        switch stream.phase {
        case .idle: "wifi.slash"
        case .connecting: "arrow.triangle.2.circlepath"
        case .live: "dot.radiowaves.left.and.right"
        case .waitingForSensor: "powersleep"
        case .failed: "exclamationmark.triangle.fill"
        }
    }

    private var tint: Color {
        switch stream.phase {
        case .idle, .connecting: .secondary
        case .live: .green
        case .waitingForSensor: .orange
        case .failed: .red
        }
    }

    private var title: String {
        switch stream.phase {
        case .idle: "Not connected"
        case .connecting: "Connecting to \(stream.host)…"
        case .live: "Live from \(stream.host)"
        case .waitingForSensor: "Connected, no sensor data"
        case .failed: "Can't reach \(stream.host)"
        }
    }

    private var detail: String? {
        switch stream.phase {
        case .idle:
            stream.host.isEmpty ? "Enter your comma 3X's address to start." : nil
        case .connecting:
            nil
        case .live:
            stream.measuredHz > 0 ? "\(Int(stream.measuredHz.rounded())) samples/s" : nil
        case .waitingForSensor(let onroad):
            onroad
                ? "The car is on but the accelerometer isn't publishing yet."
                : "The accelerometer only runs while the car is on. Start the car to see data."
        case .failed(let message):
            message + " Retrying…"
        }
    }
}

private struct AxisLegend: View {
    let stats: WindowStats
    @Binding var visibleAxes: Set<Axis>

    var body: some View {
        HStack(spacing: 8) {
            ForEach(Axis.allCases) { axis in
                let isOn = visibleAxes.contains(axis)
                Button {
                    // Always leave at least one trace on screen.
                    if isOn {
                        if visibleAxes.count > 1 { visibleAxes.remove(axis) }
                    } else {
                        visibleAxes.insert(axis)
                    }
                } label: {
                    HStack(spacing: 6) {
                        RoundedRectangle(cornerRadius: 2)
                            .fill(isOn ? axis.color : Color.secondary.opacity(0.35))
                            .frame(width: 14, height: 4)
                        Text(axis.label)
                            .font(.subheadline.weight(.semibold))
                        Spacer(minLength: 0)
                        Text(stats.latest.map { format($0[axis]) } ?? "–")
                            .font(.subheadline.monospacedDigit())
                    }
                    .foregroundStyle(isOn ? .primary : .secondary)
                    .padding(.horizontal, 10)
                    .padding(.vertical, 8)
                    .frame(maxWidth: .infinity)
                    .background(Color(.secondarySystemGroupedBackground), in: RoundedRectangle(cornerRadius: 10))
                }
                .buttonStyle(.plain)
                .accessibilityLabel("\(axis.label) axis")
                .accessibilityValue(stats.latest.map { "\(format($0[axis])) meters per second squared" } ?? "no data")
                .accessibilityAddTraits(isOn ? .isSelected : [])
            }
        }
    }

    private func format(_ value: Float) -> String {
        Double(value).formatted(.number.precision(.fractionLength(2)))
    }
}

private struct PeakToPeakRow: View {
    let stats: WindowStats
    let window: Double

    var body: some View {
        HStack(spacing: 8) {
            Text("Peak-to-peak, last \(Int(window)) s")
                .font(.footnote)
                .foregroundStyle(.secondary)
            Spacer(minLength: 4)
            ForEach(Axis.allCases) { axis in
                HStack(spacing: 4) {
                    Circle().fill(axis.color).frame(width: 8, height: 8)
                    Text(stats.latest == nil
                         ? "–"
                         : Double(stats.peakToPeak[axis.rawValue]).formatted(.number.precision(.fractionLength(2))))
                        .font(.footnote.monospacedDigit())
                }
                .accessibilityElement(children: .ignore)
                .accessibilityLabel("\(axis.label) peak to peak")
                .accessibilityValue(stats.latest == nil ? "no data"
                                    : "\(Double(stats.peakToPeak[axis.rawValue]).formatted(.number.precision(.fractionLength(2))))")
            }
        }
        .padding(.horizontal, 4)
    }
}
