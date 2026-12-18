import Charts
import SwiftUI

/// The saved event clips, newest first. Rows link to an `EventSummary.ID`; the navigation stack
/// that hosts this screen supplies the destination (`EventDetailScreen`).
struct EventsScreen: View {
    @Bindable var events: EventStore

    var body: some View {
        List {
            Section {
                Picker("Lead-in", selection: $events.leadIn) {
                    ForEach(EventStore.leadInOptions, id: \.self) { seconds in
                        Text("\(Int(seconds)) s").tag(seconds)
                    }
                }
                .pickerStyle(.segmented)
            } header: {
                Text("Saved before each press")
            } footer: {
                Text("\(Int(EventStore.postSeconds)) seconds are always saved after the press.")
            }

            Section {
                ForEach(events.events) { event in
                    NavigationLink(value: event.id) {
                        EventRow(event: event)
                    }
                }
                .onDelete { offsets in
                    for id in offsets.map({ events.events[$0].id }) {
                        events.delete(id)
                    }
                }
                if events.events.isEmpty {
                    ContentUnavailableView("No Events Yet", systemImage: "record.circle",
                                           description: Text("Tap Mark Event while driving to save what led up to that moment and the \(Int(EventStore.postSeconds)) seconds after."))
                        .listRowBackground(Color.clear)
                }
            } footer: {
                if let build = AppBuild.label {
                    Text(build)
                }
            }
        }
        .toolbar {
            if !events.events.isEmpty {
                ToolbarItem(placement: .topBarTrailing) {
                    ShareLink(items: events.events.map(\.fileURL)) {
                        Label("Share All", systemImage: "square.and.arrow.up")
                    }
                }
            }
        }
    }
}

private struct EventRow: View {
    let event: EventSummary

    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(event.label)
                .font(.body.weight(.medium))
                .foregroundStyle(event.kind == .unlabeled ? .secondary : .primary)
                .italic(event.kind == .unlabeled)
            Text("\(event.createdAt.formatted(date: .abbreviated, time: .standard)) · \(event.durationText)")
                .font(.footnote)
                .foregroundStyle(.secondary)
        }
        .padding(.vertical, 2)
    }
}

/// One clip: what it was called, a look at what it caught, and a way to get the file out.
struct EventDetailScreen: View {
    let events: EventStore
    let id: EventSummary.ID

    @State private var clip: EventClip?
    @State private var loadFailed = false
    @State private var renaming = false
    @State private var confirmingDelete = false
    @Environment(\.dismiss) private var dismiss

    private var summary: EventSummary? { events.events.first { $0.id == id } }

    var body: some View {
        List {
            if let summary {
                Section {
                    HStack {
                        Text(summary.label)
                            .font(.headline)
                            .foregroundStyle(summary.kind == .unlabeled ? .secondary : .primary)
                        Spacer()
                        Button(summary.kind == .unlabeled ? "Name" : "Rename") { renaming = true }
                    }
                }

                if let clip {
                    let charts = ClipSeries.all(for: clip)
                    Section("Around the press") {
                        if charts.isEmpty {
                            Text("This clip has no rows to draw.")
                                .foregroundStyle(.secondary)
                        }
                        ForEach(charts) { series in
                            ClipChart(series: series, before: clip.preSeconds, after: clip.postSeconds)
                        }
                    }
                    Section("Details") {
                        ForEach(ClipFacts.rows(for: clip), id: \.0) { name, value in
                            LabeledContent(name, value: value)
                        }
                    }
                } else if loadFailed {
                    Section {
                        Text("This clip's file couldn't be read.")
                            .foregroundStyle(.secondary)
                    }
                } else {
                    Section {
                        ProgressView().frame(maxWidth: .infinity)
                    }
                }

                Section {
                    ShareLink(item: summary.fileURL) {
                        Label("Share File", systemImage: "square.and.arrow.up")
                    }
                    Button(role: .destructive) {
                        confirmingDelete = true
                    } label: {
                        Label("Delete Event", systemImage: "trash")
                    }
                } footer: {
                    Text("The file holds every channel at full rate, with its settings. It is also in the Files app under On My iPhone › BP Tuner › Events.")
                }
            }
        }
        .navigationTitle("Event")
        .navigationBarTitleDisplayMode(.inline)
        .task(id: summary?.fileURL) {
            clip = await events.clip(for: id)
            loadFailed = clip == nil
        }
        .sheet(isPresented: $renaming) {
            if let summary {
                EventLabelSheet(event: summary, title: "Rename Event", dismissTitle: "Cancel") { kind, text in
                    Task { await events.setLabel(id, kind: kind, text: text) }
                }
            }
        }
        .confirmationDialog("Delete this event?", isPresented: $confirmingDelete, titleVisibility: .visible) {
            Button("Delete Event", role: .destructive) {
                events.delete(id)
                dismiss()
            }
        } message: {
            Text("The recording is removed from this iPhone. This can't be undone.")
        }
    }
}

private enum ClipFacts {
    static func rows(for clip: EventClip) -> [(String, String)] {
        var rows: [(String, String)] = [
            ("Recorded", clip.createdAt.formatted(date: .abbreviated, time: .standard)),
            ("Length", "\(seconds(clip.capturedBefore)) before, \(seconds(clip.capturedAfter)) after"),
        ]
        if let speed = clip.valueAtMarker(StreamChannel.car, "vEgo") {
            rows.append(("Speed", "\(Int((speed * 2.23694).rounded())) mph"))
        }
        if let steering = clip.valueAtMarker(StreamChannel.control, "latActive"),
           let speed = clip.valueAtMarker(StreamChannel.control, "longActive") {
            let state = switch (steering != 0, speed != 0) {
            case (true, true): "Steering and speed"
            case (true, false): "Steering only"
            case (false, true): "Speed only"
            case (false, false): "Off"
            }
            rows.append(("Self-driving", state))
        }
        if let hands = clip.valueAtMarker(StreamChannel.car, "steeringPressed") {
            rows.append(("Hands on wheel", hands != 0 ? "Yes" : "No"))
        }
        if case .number(let mode)? = clip.tuning["FordPrefLateralControl"] {
            rows.append(("Steering mode", mode == 1 ? "Angle" : "Curvature"))
        }
        if case .bool(let on)? = clip.tuning["FordBumpHoldEnabled"] {
            rows.append(("Bump hold", on ? "On" : "Off"))
        }
        if case .bool(let on)? = clip.tuning["FordSmoothGainStep_ang"] {
            rows.append(("Smooth gain step", on ? "On" : "Off"))
        }
        if case .number(let ms)? = clip.tuning["FordHighwayLookaheadMs_ang"] {
            rows.append(("Highway lookahead", ms == 0 ? "Off" : "\(Int(ms)) ms"))
        }
        if case .number(let percent)? = clip.tuning["FordRollFilter_ang"] {
            rows.append(("Roll filter", percent == 0 ? "Off" : "\(Int(percent))%"))
        }
        if case .bool(let on)? = clip.tuning["FordComfortSteering_ang"] {
            rows.append(("Comfort steering", on ? "On" : "Off"))
        }
        let rowCount = clip.channels.values.reduce(0) { $0 + $1.rows.count }
        rows.append(("Data", "\(clip.channels.count) channels, \(rowCount.formatted()) rows"))
        return rows
    }

    private static func seconds(_ value: Double) -> String {
        "\(value.formatted(.number.precision(.fractionLength(1)))) s"
    }
}

// MARK: - Chart

/// A single measurement across the clip. One series, so the title names it and there is no legend.
private struct ClipChart: View {
    let series: ClipSeries
    let before: Double
    let after: Double

    @State private var selectedX: Double?

    private var selected: ClipSeries.Point? {
        guard let selectedX else { return nil }
        return series.points.min { abs($0.x - selectedX) < abs($1.x - selectedX) }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .firstTextBaseline) {
                Text(series.title)
                    .font(.subheadline.weight(.semibold))
                Text(series.unit)
                    .font(.footnote)
                    .foregroundStyle(.secondary)
                Spacer()
                if let selected {
                    Text("\(format(selected.y)) at \(selected.x.formatted(.number.precision(.fractionLength(1)).sign(strategy: .always()))) s")
                        .font(.footnote.monospacedDigit())
                        .foregroundStyle(.secondary)
                }
            }

            Chart {
                RuleMark(x: .value("Pressed", 0))
                    .foregroundStyle(Color.chartZeroLine)
                    .lineStyle(StrokeStyle(lineWidth: 1, dash: [4, 3]))
                ForEach(series.points) { point in
                    LineMark(x: .value("Seconds from press", point.x), y: .value(series.title, point.y))
                }
                .foregroundStyle(Axis.x.color)
                .lineStyle(StrokeStyle(lineWidth: 2, lineJoin: .round))
                .interpolationMethod(.linear)

                if let selected {
                    RuleMark(x: .value("Selected", selected.x))
                        .foregroundStyle(Color.chartZeroLine)
                    PointMark(x: .value("Seconds from press", selected.x), y: .value(series.title, selected.y))
                        .foregroundStyle(Axis.x.color)
                        .symbolSize(60)
                }
            }
            .chartXScale(domain: -before...after)
            .chartYScale(domain: .automatic(includesZero: false))
            .chartXAxis {
                AxisMarks(values: [-before, -before / 2, 0, after / 2, after]) { value in
                    AxisGridLine().foregroundStyle(Color.chartGrid)
                    AxisValueLabel {
                        if let seconds = value.as(Double.self) {
                            Text(seconds == 0 ? "press" : "\(seconds.formatted(.number.sign(strategy: .always()))) s")
                        }
                    }
                }
            }
            .chartYAxis {
                AxisMarks(position: .leading, values: .automatic(desiredCount: 3)) { value in
                    AxisGridLine().foregroundStyle(Color.chartGrid)
                    AxisValueLabel {
                        // A fixed width, so the charts stacked in this list share one time axis.
                        if let number = value.as(Double.self) {
                            Text(number.formatted(.number.precision(.fractionLength(0...2))))
                                .frame(width: 34, alignment: .trailing)
                        }
                    }
                }
            }
            .chartXSelection(value: $selectedX)
            .frame(height: 120)
            .accessibilityLabel("\(series.title) in \(series.unit), from \(Int(before)) seconds before the press to \(Int(after)) seconds after")
        }
        .padding(.vertical, 4)
    }

    private func format(_ value: Double) -> String {
        value.formatted(.number.precision(.fractionLength(abs(value) < 10 ? 2 : 1)))
    }
}
