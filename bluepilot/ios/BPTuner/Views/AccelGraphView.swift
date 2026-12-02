import SwiftUI

/// What the graph plots.
enum GraphMode: String, CaseIterable, Identifiable {
    /// X/Y/Z exactly as the sensor reports them.
    case raw
    /// X/Y/Z with each axis's average over the window removed, so gravity doesn't swamp small bumps.
    case centered
    /// The single number the car's bump detector compares against the Sensitivity setting.
    case bump

    var id: String { rawValue }

    var label: String {
        switch self {
        case .raw: "Raw"
        case .centered: "Centered"
        case .bump: "Bump"
        }
    }
}

/// A moment of the stream held still so it can be inspected.
struct FrozenGraph: Equatable {
    var now: Double
    var samples: [SensorSample]
}

/// Scrolling plot of the accelerometer against time. Newest data is at the right edge.
struct AccelGraphView: View {
    let stream: SensorStream
    /// Seconds of history shown.
    let window: Double
    let mode: GraphMode
    let visibleAxes: Set<Axis>
    /// Bump hold's Sensitivity setting, drawn as a line in `.bump` mode.
    let threshold: Double
    /// When set, the graph shows this instead of live data.
    let frozen: FrozenGraph?

    @State private var probeX: CGFloat?

    var body: some View {
        TimelineView(.animation(paused: frozen != nil)) { timeline in
            GraphFrame(stream: stream, date: timeline.date, window: window, mode: mode,
                       visibleAxes: visibleAxes, threshold: threshold, frozen: frozen, probeX: probeX)
        }
        .contentShape(Rectangle())
        .gesture(
            DragGesture(minimumDistance: 0)
                .onChanged { probeX = $0.location.x }
                .onEnded { _ in probeX = nil }
        )
        .accessibilityElement()
        .accessibilityLabel("Accelerometer graph, last \(Int(window)) seconds")
    }
}

/// One rendered frame. Gathers the data on the main actor, then draws from plain values.
private struct GraphFrame: View {
    let stream: SensorStream
    let date: Date
    let window: Double
    let mode: GraphMode
    let visibleAxes: Set<Axis>
    let threshold: Double
    let frozen: FrozenGraph?
    let probeX: CGFloat?

    var body: some View {
        let now = frozen?.now ?? stream.displayNow(at: date) ?? 0
        // Bump mode needs extra history ahead of the window to warm its detector up.
        let lead = mode == .bump ? BumpSignal.leadIn : 0
        let history = frozen?.samples.filter { $0.t >= now - window - lead }
            ?? stream.buffer.samples(since: now - window - lead)
        let plot = PlotData(now: now, history: history, window: window, mode: mode,
                            visibleAxes: visibleAxes, threshold: threshold)
        let probeX = probeX

        Canvas { context, size in
            plot.draw(in: &context, size: size, probeX: probeX)
        }
    }
}

private struct PlotData {
    struct Series {
        var label: String
        var color: Color
        var values: [Float]
        var signed: Bool
    }

    var now: Double
    var window: Double
    var times: [Double]
    var series: [Series]
    var threshold: Double?
    var yLower: Double
    var yUpper: Double
    var yStep: Double

    init(now: Double, history: [SensorSample], window: Double, mode: GraphMode,
         visibleAxes: Set<Axis>, threshold: Double) {
        self.now = now
        self.window = window
        let cutoff = now - window
        let start = history.firstIndex { $0.t >= cutoff } ?? history.count
        let samples = history[start...]
        times = samples.map(\.t)

        var lo = Double.infinity
        var hi = -Double.infinity

        switch mode {
        case .bump:
            let levels = Array(BumpSignal.levels(for: history)[start...])
            series = [Series(label: "Jolt", color: .joltSeries, values: levels, signed: false)]
            self.threshold = threshold
            lo = 0
            hi = max(Double(levels.max() ?? 0), threshold, 1)

        case .raw, .centered:
            self.threshold = nil
            series = Axis.allCases.filter(visibleAxes.contains).map { axis in
                var values = samples.map { $0[axis] }
                if mode == .centered, !values.isEmpty {
                    let mean = Float(values.reduce(0.0) { $0 + Double($1) } / Double(values.count))
                    for i in values.indices {
                        values[i] -= mean
                    }
                }
                return Series(label: axis.label, color: axis.color, values: values, signed: true)
            }
            for s in series {
                for value in s.values {
                    lo = min(lo, Double(value))
                    hi = max(hi, Double(value))
                }
            }
            if lo > hi {
                (lo, hi) = mode == .centered ? (-1, 1) : (0, 10)
            }
            if mode == .centered {
                // Keep zero in the middle so up and down excursions compare at a glance.
                let reach = max(abs(lo), abs(hi), 0.25)
                (lo, hi) = (-reach, reach)
            } else if hi - lo < 0.5 {
                let mid = (lo + hi) / 2
                (lo, hi) = (mid - 0.25, mid + 0.25)
            }
        }

        // Fit the data with a little headroom; gridlines land on round values inside that range.
        let padding = (hi - lo) * 0.06
        yLower = mode == .bump ? 0 : lo - padding
        yUpper = hi + padding
        yStep = Self.niceStep(for: yUpper - yLower)
    }

    static func niceStep(for span: Double, targetTicks: Double = 5) -> Double {
        let raw = max(span, 1e-6) / targetTicks
        let magnitude = pow(10, (log10(raw)).rounded(.down))
        let normalized = raw / magnitude
        let step: Double = normalized < 1.5 ? 1 : normalized < 3 ? 2 : normalized < 7 ? 5 : 10
        return step * magnitude
    }

    private var timeStep: Double {
        window <= 5 ? 1 : window <= 10 ? 2 : 5
    }

    func draw(in context: inout GraphicsContext, size: CGSize, probeX: CGFloat?) {
        let leftGutter: CGFloat = 40
        let bottomGutter: CGFloat = 18
        let plot = CGRect(x: leftGutter, y: 6, width: max(size.width - leftGutter - 8, 1),
                          height: max(size.height - bottomGutter - 6, 1))

        func xPosition(_ t: Double) -> CGFloat {
            plot.maxX - CGFloat((now - t) / window) * plot.width
        }
        func yPosition(_ value: Double) -> CGFloat {
            plot.maxY - CGFloat((value - yLower) / (yUpper - yLower)) * plot.height
        }

        let labelFont = Font.system(size: 10).monospacedDigit()
        let decimals = yStep < 0.1 ? 2 : yStep < 1 ? 1 : 0

        // Horizontal grid + value labels.
        let firstTick = Int((yLower / yStep).rounded(.up))
        let lastTick = Int((yUpper / yStep).rounded(.down))
        for tick in firstTick...max(firstTick, lastTick) {
            let value = Double(tick) * yStep
            let y = yPosition(value)
            var line = Path()
            line.move(to: CGPoint(x: plot.minX, y: y))
            line.addLine(to: CGPoint(x: plot.maxX, y: y))
            let isZero = abs(value) < yStep / 1000
            context.stroke(line, with: .color(isZero ? .chartZeroLine : .chartGrid), lineWidth: 1)
            context.draw(Text(value.formatted(.number.precision(.fractionLength(decimals))))
                            .font(labelFont).foregroundStyle(.secondary),
                         at: CGPoint(x: plot.minX - 5, y: y), anchor: .trailing)
        }

        // Vertical grid + "seconds ago" labels.
        var age = 0.0
        while age <= window + 1e-9 {
            let x = plot.maxX - CGFloat(age / window) * plot.width
            var line = Path()
            line.move(to: CGPoint(x: x, y: plot.minY))
            line.addLine(to: CGPoint(x: x, y: plot.maxY))
            context.stroke(line, with: .color(.chartGrid), lineWidth: 1)
            let label = age == 0 ? "now" : "−\(Int(age))s"
            let anchor: UnitPoint = age == 0 ? .topTrailing : (age >= window - 1e-9 ? .topLeading : .top)
            context.draw(Text(label).font(labelFont).foregroundStyle(.secondary),
                         at: CGPoint(x: x, y: plot.maxY + 3), anchor: anchor)
            age += timeStep
        }

        // Bump hold's trigger level.
        if let threshold {
            let y = yPosition(threshold)
            var line = Path()
            line.move(to: CGPoint(x: plot.minX, y: y))
            line.addLine(to: CGPoint(x: plot.maxX, y: y))
            context.stroke(line, with: .color(.primary.opacity(0.7)), style: StrokeStyle(lineWidth: 1.5, dash: [6, 4]))
        }

        guard !times.isEmpty else { return }

        // Traces.
        var traces = context
        traces.clip(to: Path(plot))
        for s in series {
            var path = Path()
            var previousT = -Double.infinity
            for (t, value) in zip(times, s.values) {
                let point = CGPoint(x: xPosition(t), y: yPosition(Double(value)))
                // Lift the pen across dropouts instead of drawing a misleading straight line.
                if t - previousT < 0.1 {
                    path.addLine(to: point)
                } else {
                    path.move(to: point)
                }
                previousT = t
            }
            traces.stroke(path, with: .color(s.color),
                          style: StrokeStyle(lineWidth: 2, lineCap: .round, lineJoin: .round))
        }

        // Drawn after the traces, on a patch of surface, so a spike can't run through the text.
        // At the right so it stays clear of the unit caption in the top-left corner.
        if let threshold {
            let y = yPosition(threshold)
            let label = context.resolve(
                Text("Sensitivity \(threshold.formatted(.number.precision(.fractionLength(1))))")
                    .font(.system(size: 11, weight: .medium)).foregroundStyle(.primary))
            let labelSize = label.measure(in: CGSize(width: 300, height: 30))
            let patch = CGRect(x: plot.maxX - labelSize.width - 14, y: y - labelSize.height - 5,
                               width: labelSize.width + 8, height: labelSize.height + 2)
            context.fill(Path(roundedRect: patch, cornerRadius: 3), with: .color(.chartSurface.opacity(0.9)))
            context.draw(label, at: CGPoint(x: patch.minX + 4, y: patch.midY), anchor: .leading)
        }

        // Probe: the sample nearest the finger.
        guard let probeX else { return }
        let target = now - Double((plot.maxX - probeX) / plot.width) * window
        guard let index = times.indices.min(by: { abs(times[$0] - target) < abs(times[$1] - target) }) else { return }
        let x = xPosition(times[index])
        guard x >= plot.minX - 1, x <= plot.maxX + 1 else { return }

        var crosshair = Path()
        crosshair.move(to: CGPoint(x: x, y: plot.minY))
        crosshair.addLine(to: CGPoint(x: x, y: plot.maxY))
        context.stroke(crosshair, with: .color(.secondary), lineWidth: 1)

        for s in series {
            let center = CGPoint(x: x, y: yPosition(Double(s.values[index])))
            let ring = CGRect(x: center.x - 6, y: center.y - 6, width: 12, height: 12)
            context.fill(Path(ellipseIn: ring), with: .color(.chartSurface))
            context.fill(Path(ellipseIn: ring.insetBy(dx: 2, dy: 2)), with: .color(s.color))
        }

        drawProbeReadout(at: index, x: x, plot: plot, in: &context)
    }

    private func drawProbeReadout(at index: Int, x: CGFloat, plot: CGRect, in context: inout GraphicsContext) {
        let font = Font.system(size: 12, weight: .medium).monospacedDigit()
        let age = now - times[index]
        var parts: [(swatch: Color?, text: GraphicsContext.ResolvedText)] = []
        parts.append((nil, context.resolve(
            Text("−\(age.formatted(.number.precision(.fractionLength(2)))) s").font(font).foregroundStyle(.secondary))))
        for s in series {
            let value = Double(s.values[index])
            let number = s.signed
                ? value.formatted(.number.precision(.fractionLength(2)).sign(strategy: .always()))
                : value.formatted(.number.precision(.fractionLength(2)))
            parts.append((s.color, context.resolve(Text("\(s.label) \(number)").font(font).foregroundStyle(.primary))))
        }

        let swatch: CGFloat = 8
        let gap: CGFloat = 10
        let padding: CGFloat = 8
        let sizes = parts.map { $0.text.measure(in: CGSize(width: 400, height: 40)) }
        let contentWidth = zip(parts, sizes).reduce(CGFloat(0)) { $0 + $1.1.width + ($1.0.swatch == nil ? 0 : swatch + 4) }
            + gap * CGFloat(parts.count - 1)
        let height = (sizes.map(\.height).max() ?? 14) + padding
        let width = contentWidth + padding * 2
        let originX = min(max(x - width / 2, plot.minX), max(plot.maxX - width, plot.minX))
        let box = CGRect(x: originX, y: plot.minY + 2, width: width, height: height)

        let background = Path(roundedRect: box, cornerRadius: 6)
        context.fill(background, with: .color(.chartSurface.opacity(0.94)))
        context.stroke(background, with: .color(.chartZeroLine), lineWidth: 1)

        var cursor = box.minX + padding
        for (part, size) in zip(parts, sizes) {
            if let color = part.swatch {
                let dot = CGRect(x: cursor, y: box.midY - swatch / 2, width: swatch, height: swatch)
                context.fill(Path(ellipseIn: dot), with: .color(color))
                cursor += swatch + 4
            }
            context.draw(part.text, at: CGPoint(x: cursor, y: box.midY), anchor: .leading)
            cursor += size.width + gap
        }
    }
}
