import Foundation
import Observation

/// Records event clips and keeps the list of saved ones.
///
/// Pressing "Mark Event" saves what the stream delivered in the seconds before the press (the
/// lead-in, 5 to 15 s) and the 5 seconds after. The lead-in is already in memory, because the
/// stream keeps the last several seconds of every channel; the store then waits for the rest.
@MainActor
@Observable
final class EventStore {
    static let leadInOptions: [Double] = [5, 10, 15]
    static let leadInDefaultsKey = "clipLeadInSeconds"
    static let postSeconds = 5.0
    /// How much longer than `postSeconds` to wait for the device before saving what there is.
    static let patience = 3.0

    struct Capture: Equatable {
        /// When the button was pressed, for the countdown.
        var started: Date
        var markerT: Double
        /// The lead-in setting at the press; changing it mid-recording doesn't affect this clip.
        var preSeconds: Double
    }

    /// Saved clips, newest first.
    private(set) var events: [EventSummary] = []
    /// Set while the seconds after a press are still arriving.
    private(set) var capture: Capture?
    /// The clip that just finished recording and has not been named yet. The app shows the
    /// naming sheet for it.
    var needsLabel: EventSummary?
    private(set) var lastError: String?
    /// Seconds saved before each press. One of `leadInOptions`.
    var leadIn: Double {
        didSet { UserDefaults.standard.set(leadIn, forKey: Self.leadInDefaultsKey) }
    }

    let directory: URL

    init(directory: URL? = nil) {
        self.directory = directory
            ?? FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0].appendingPathComponent("Events")
        let stored = UserDefaults.standard.double(forKey: Self.leadInDefaultsKey)
        // Ten seconds unless the driver chose otherwise: what starts an event is often well before the press.
        leadIn = Self.leadInOptions.contains(stored) ? stored : 10
    }

    var isRecording: Bool { capture != nil }

    func load() async {
        let directory = directory
        events = await Task.detached { EventClipFile.summaries(in: directory) }.value
    }

    /// Start a clip around this moment. Does nothing if one is already recording or nothing is streaming.
    func mark(stream: SensorStream, tuning: TuningStore, now: Date = .now) {
        guard capture == nil, let markerT = stream.latestDeviceTime else { return }
        lastError = nil
        let capture = Capture(started: now, markerT: markerT, preSeconds: leadIn)
        self.capture = capture
        // Settings can be changed while the rest records, so take them at the press.
        let settings = tuning.values

        Task {
            let deadline = ContinuousClock.now + .seconds(Self.postSeconds + Self.patience)
            while (stream.latestDeviceTime ?? 0) < markerT + Self.postSeconds, ContinuousClock.now < deadline {
                try? await Task.sleep(for: .milliseconds(50))
            }
            await finish(capture, stream: stream, tuning: settings)
        }
    }

    private func finish(_ capture: Capture, stream: SensorStream, tuning: [String: TuningValue]) async {
        defer { self.capture = nil }
        let from = capture.markerT - capture.preSeconds
        let to = capture.markerT + Self.postSeconds

        var channels: [String: EventClip.Channel] = [:]
        for (name, buffer) in stream.channels {
            let rows = buffer.rows(from: from, to: to)
            guard !rows.isEmpty else { continue }
            channels[name] = EventClip.Channel(columns: buffer.columns, units: buffer.units,
                                               rows: rows.map { row in row.map { $0.isFinite ? $0 : nil } })
        }
        // Coverage is judged on the accelerometer: it is the densest channel and every device has it.
        let times = (channels[StreamChannel.accelerometer] ?? channels.values.first)?.rows.compactMap { $0.first ?? nil } ?? []
        guard let first = times.first, let last = times.last else {
            lastError = "Nothing was recorded: the stream stopped."
            return
        }

        let clip = EventClip(createdAt: capture.started,
                             markerT: capture.markerT,
                             preSeconds: capture.preSeconds,
                             postSeconds: Self.postSeconds,
                             capturedBefore: max(0, capture.markerT - first),
                             capturedAfter: max(0, last - capture.markerT),
                             host: stream.host,
                             tuning: tuning,
                             channels: channels)
        let directory = directory
        do {
            let url = try await Task.detached { try EventClipFile.write(clip, in: directory) }.value
            let summary = EventSummary(clip, fileURL: url)
            events.insert(summary, at: 0)
            needsLabel = summary
        } catch {
            lastError = "Couldn't save the event: \(error.localizedDescription)"
        }
    }

    /// Name a clip. `text` is only used for `.other`.
    func setLabel(_ id: EventSummary.ID, kind: EventClip.Kind, text: String = "") async {
        guard let index = events.firstIndex(where: { $0.id == id }) else { return }
        let old = events[index].fileURL
        let custom = text.trimmingCharacters(in: .whitespacesAndNewlines)
        let label = kind.presetLabel ?? (custom.isEmpty ? "Other" : custom)
        let directory = directory
        do {
            let (clip, url) = try await Task.detached {
                var clip = try EventClipFile.read(old)
                clip.kind = kind
                clip.label = label
                return (clip, try EventClipFile.write(clip, in: directory, replacing: old))
            }.value
            if let index = events.firstIndex(where: { $0.id == id }) {
                events[index] = EventSummary(clip, fileURL: url)
            }
            lastError = nil
        } catch {
            lastError = "Couldn't rename the event: \(error.localizedDescription)"
        }
    }

    func delete(_ id: EventSummary.ID) {
        guard let index = events.firstIndex(where: { $0.id == id }) else { return }
        try? FileManager.default.removeItem(at: events[index].fileURL)
        events.remove(at: index)
        if needsLabel?.id == id {
            needsLabel = nil
        }
    }

    func clip(for id: EventSummary.ID) async -> EventClip? {
        guard let url = events.first(where: { $0.id == id })?.fileURL else { return nil }
        return await Task.detached { try? EventClipFile.read(url) }.value
    }
}
