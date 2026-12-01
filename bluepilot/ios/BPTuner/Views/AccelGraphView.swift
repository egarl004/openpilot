import SwiftUI

/// A moment of the stream held still so it can be inspected.
struct FrozenGraph: Equatable {
    var now: Double
    var samples: [SensorSample]
}

/// Scrolling plot of accelerometer X/Y/Z against time. Newest data is at the right edge.
struct AccelGraphView: View {
    let stream: SensorStream
    /// Seconds of history shown.
    let window: Double
    /// Subtract each axis's mean over the window, so gravity doesn't swamp small bumps.
    let centered: Bool
    let visibleAxes: Set<Axis>
    /// When set, the graph shows this instead of live data.
    let frozen: FrozenGraph?

    @State private var probeX: CGFloat?

    var body: some View {
        TimelineView(.animation(paused: frozen != nil)) { timeline in
            GraphFrame(stream: stream, date: timeline.date, window: window, centered: centered,
                       visibleAxes: visibleAxes, frozen: frozen, probeX: probeX)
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
    let centered: Bool
    let visibleAxes: Set<Axis>
    let frozen: FrozenGraph?
    let probeX: CGFloat?

    var body: some View {
        let plot = PlotData(now: frozen?.now ?? stream.displayNow(at: date),
                            samples: frozen?.samples,
                            buffer: stream.buffer,
                            window: window, centered: centered, visibleAxes: visibleAxes)
        let probeX = probeX

        Canvas { context, size in
            plot.draw(in: &context, size: size, probeX: probeX)
        }
    }
}

private struct PlotData {
    var now: Double
    var window: Double
    var samples: [SensorSample]
    var offsets: [Float]          // per axis, subtracted before plotting
    var axes: [Axis]
    var yLower: Double
    var yUpper: Double
    var yStep: Double
    var centered: Bool

    init(now: Double?, samples: [SensorSample]?, buffer: SampleBuffer,
         window: Double, centered: Bool, visibleAxes: Set<Axis>) {
        let now = now ?? 0
        self.now = now
        self.window = window
        self.centered = centered
        self.axes = Axis.allCases.filter(visibleAxes.contains)
        let cutoff = now - window
        self.samples = samples?.filter { $0.t >= cutoff } ?? buffer.samples(since: cutoff)

        var offsets: [Float] = [0, 0, 0]
        if centered, !self.samples.isEmpty {
            var sums: [Double] = [0, 0, 0]
            for sample in self.samples {
                sums[0] += Double(sample.x)
                sums[1] += Double(sample.y)
                sums[2] += Double(sample.z)
            }
            let count = Double(self.samples.count)
            offsets = sums.map { Float($0 / count) }
        }
        self.offsets = offsets

        var lo = Double.infinity
        var hi = -Double.infinity
        for sample in self.samples {
            for axis in axes {
                let value = Double(sample[axis] - offsets[axis.rawValue])
                lo = min(lo, value)
                hi = max(hi, value)
            }
        }
        if lo > hi {
            (lo, hi) = centered ? (-1, 1) : (0, 10)
        }
        if centered {
            // Keep zero in the middle so up and down excursions compare at a glance.
            let reach = max(abs(lo), abs(hi), 0.25)
            (lo, hi) = (-reach, reach)
        } else if hi - lo < 0.5 {
            let mid = (lo + hi) / 2
            (lo, hi) = (mid - 0.25, mid + 0.25)
        }

        // Fit the data with a little headroom; gridlines land on round values inside that range.
        let padding = (hi - lo) * 0.06
        self.yLower = lo - padding
        self.yUpper = hi + padding
        self.yStep = Self.niceStep(for: yUpper - yLower)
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

        guard !samples.isEmpty else { return }

        // Traces.
        var traces = context
        traces.clip(to: Path(plot))
        for axis in axes {
            let offset = offsets[axis.rawValue]
            var path = Path()
            var started = false
            var previousT = 0.0
            for sample in samples {
                let point = CGPoint(x: xPosition(sample.t), y: yPosition(Double(sample[axis] - offset)))
                // Lift the pen across dropouts instead of drawing a misleading straight line.
                if started, sample.t - previousT < 0.1 {
                    path.addLine(to: point)
                } else {
                    path.move(to: point)
                    started = true
                }
                previousT = sample.t
            }
            traces.stroke(path, with: .color(axis.color),
                          style: StrokeStyle(lineWidth: 2, lineCap: .round, lineJoin: .round))
        }

        // Probe: the sample nearest the finger.
        guard let probeX, let probed = nearestSample(toAge: Double((plot.maxX - probeX) / plot.width) * window) else {
            return
        }
        let x = xPosition(probed.t)
        guard x >= plot.minX - 1, x <= plot.maxX + 1 else { return }

        var crosshair = Path()
        crosshair.move(to: CGPoint(x: x, y: plot.minY))
        crosshair.addLine(to: CGPoint(x: x, y: plot.maxY))
        context.stroke(crosshair, with: .color(.secondary), lineWidth: 1)

        for axis in axes {
            let center = CGPoint(x: x, y: yPosition(Double(probed[axis] - offsets[axis.rawValue])))
            let ring = CGRect(x: center.x - 6, y: center.y - 6, width: 12, height: 12)
            context.fill(Path(ellipseIn: ring), with: .color(.chartSurface))
            context.fill(Path(ellipseIn: ring.insetBy(dx: 2, dy: 2)), with: .color(axis.color))
        }

        drawProbeReadout(for: probed, at: x, plot: plot, in: &context)
    }

    private func nearestSample(toAge age: Double) -> SensorSample? {
        let target = now - age
        return samples.min { abs($0.t - target) < abs($1.t - target) }
    }

    private func drawProbeReadout(for sample: SensorSample, at x: CGFloat, plot: CGRect,
                                  in context: inout GraphicsContext) {
        let font = Font.system(size: 12, weight: .medium).monospacedDigit()
        let age = now - sample.t
        var parts: [(swatch: Color?, text: GraphicsContext.ResolvedText)] = []
        parts.append((nil, context.resolve(
            Text("−\(age.formatted(.number.precision(.fractionLength(2)))) s").font(font).foregroundStyle(.secondary))))
        for axis in axes {
            let value = Double(sample[axis] - offsets[axis.rawValue])
            let text = "\(axis.label) \(value.formatted(.number.precision(.fractionLength(2)).sign(strategy: .always())))"
            parts.append((axis.color, context.resolve(Text(text).font(font).foregroundStyle(.primary))))
        }

        let swatch: CGFloat = 8
        let gap: CGFloat = 10
        let padding: CGFloat = 8
        let sizes = parts.map { $0.text.measure(in: CGSize(width: 400, height: 40)) }
        let contentWidth = zip(parts, sizes).reduce(CGFloat(0)) { $0 + $1.1.width + ($1.0.swatch == nil ? 0 : swatch + 4) }
            + gap * CGFloat(parts.count - 1)
        let height = (sizes.map(\.height).max() ?? 14) + padding
        let width = contentWidth + padding * 2
        let originX = min(max(x - width / 2, plot.minX), plot.maxX - width)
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
