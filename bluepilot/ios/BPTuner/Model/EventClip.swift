import Foundation

/// A saved recording of everything the device streamed around the moment "Mark Event" was
/// pressed. One clip is one JSON file, written to be read later by other tools: every channel
/// carries its own column names and units, and nothing in it depends on this app.
struct EventClip: Codable, Identifiable, Sendable {
    /// What the driver said it was.
    enum Kind: String, Codable, CaseIterable, Sendable {
        case unlabeled
        case pingPonging
        case lateralRolling
        case other

        /// The preset name, for the kinds that have one.
        var presetLabel: String? {
            switch self {
            case .unlabeled: "Unlabeled"
            case .pingPonging: "Ping-ponging"
            case .lateralRolling: "Lateral rolling"
            case .other: nil
            }
        }
    }

    struct Channel: Codable, Sendable {
        /// Column names; the first is always "t".
        var columns: [String]
        var units: [String]
        /// One row per message. A value the device could not express as a number is null.
        var rows: [[Double?]]
    }

    static let formatName = "bp-tuner-event"
    static let currentVersion = 1

    var format = EventClip.formatName
    var version = EventClip.currentVersion
    var id = UUID()
    var kind = Kind.unlabeled
    /// The preset's name, or whatever the driver typed for `.other`.
    var label = Kind.unlabeled.presetLabel ?? ""
    /// Wall-clock time the button was pressed.
    var createdAt: Date
    /// The same moment on the device's monotonic clock, in seconds. Every row's "t" is on this clock.
    var markerT: Double
    /// How much was asked for either side of the marker.
    var preSeconds: Double
    var postSeconds: Double
    /// How much the accelerometer actually covers either side of the marker.
    var capturedBefore: Double
    var capturedAfter: Double
    /// The address the device was reached at.
    var host: String
    /// The lateral tuning settings on the device when the button was pressed.
    var tuning: [String: TuningValue]
    var channels: [String: Channel]

    /// False if the app had not been connected long enough, or the stream dropped mid-recording.
    var isComplete: Bool {
        capturedBefore >= preSeconds - 0.25 && capturedAfter >= postSeconds - 0.25
    }
}

/// What the event list needs to know about a clip, without its rows.
struct EventSummary: Identifiable, Equatable, Sendable {
    var id: UUID
    var kind: EventClip.Kind
    var label: String
    var createdAt: Date
    var capturedBefore: Double
    var capturedAfter: Double
    var isComplete: Bool
    var fileURL: URL

    init(_ clip: EventClip, fileURL: URL) {
        id = clip.id
        kind = clip.kind
        label = clip.label
        createdAt = clip.createdAt
        capturedBefore = clip.capturedBefore
        capturedAfter = clip.capturedAfter
        isComplete = clip.isComplete
        self.fileURL = fileURL
    }

    fileprivate init(_ header: EventClipFile.Header, fileURL: URL) {
        id = header.id
        kind = header.kind
        label = header.label
        createdAt = header.createdAt
        capturedBefore = header.capturedBefore
        capturedAfter = header.capturedAfter
        isComplete = header.capturedBefore >= header.preSeconds - 0.25 && header.capturedAfter >= header.postSeconds - 0.25
        self.fileURL = fileURL
    }
}

/// Reading and writing clip files. Nothing here touches the main actor.
enum EventClipFile {
    /// The clip's fields minus `channels`, so listing a folder doesn't build every row in memory.
    fileprivate struct Header: Decodable {
        var format: String
        var id: UUID
        var kind: EventClip.Kind
        var label: String
        var createdAt: Date
        var preSeconds: Double
        var postSeconds: Double
        var capturedBefore: Double
        var capturedAfter: Double
    }

    /// ISO 8601 with milliseconds, so the press can be lined up against other logs.
    private static let timestamp = Date.ISO8601FormatStyle(includingFractionalSeconds: true)

    private static func encoder() -> JSONEncoder {
        let encoder = JSONEncoder()
        encoder.dateEncodingStrategy = .custom { date, encoder in
            var container = encoder.singleValueContainer()
            try container.encode(date.formatted(timestamp))
        }
        encoder.outputFormatting = [.sortedKeys]
        return encoder
    }

    private static func decoder() -> JSONDecoder {
        let decoder = JSONDecoder()
        decoder.dateDecodingStrategy = .custom { decoder in
            let text = try decoder.singleValueContainer().decode(String.self)
            if let date = (try? timestamp.parse(text)) ?? (try? Date.ISO8601FormatStyle().parse(text)) {
                return date
            }
            throw DecodingError.dataCorrupted(.init(codingPath: decoder.codingPath, debugDescription: "Not an ISO 8601 date: \(text)"))
        }
        return decoder
    }

    /// `event_20261202-143107_ping-ponging.json`: sorts by time and says what it is.
    static func fileName(for clip: EventClip) -> String {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.dateFormat = "yyyyMMdd-HHmmss"
        return "event_\(formatter.string(from: clip.createdAt))_\(slug(clip.label)).json"
    }

    static func slug(_ label: String) -> String {
        let words = label.lowercased()
            .components(separatedBy: CharacterSet.alphanumerics.inverted)
            .filter { !$0.isEmpty }
        let slug = String(words.joined(separator: "-").prefix(40))
        return slug.isEmpty ? "event" : slug
    }

    /// Writes the clip into `directory`, removing `replacing` if the name changed. Returns where it went.
    @discardableResult
    static func write(_ clip: EventClip, in directory: URL, replacing old: URL? = nil) throws -> URL {
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let url = directory.appendingPathComponent(fileName(for: clip))
        try encoder().encode(clip).write(to: url, options: .atomic)
        if let old, old != url {
            try? FileManager.default.removeItem(at: old)
        }
        return url
    }

    static func read(_ url: URL) throws -> EventClip {
        try decoder().decode(EventClip.self, from: Data(contentsOf: url))
    }

    /// Every clip in `directory`, newest first. Files that aren't clips are skipped.
    static func summaries(in directory: URL) -> [EventSummary] {
        let urls = (try? FileManager.default.contentsOfDirectory(at: directory, includingPropertiesForKeys: nil)) ?? []
        return urls
            .filter { $0.pathExtension == "json" }
            .compactMap { url -> EventSummary? in
                guard let data = try? Data(contentsOf: url),
                      let header = try? decoder().decode(Header.self, from: data),
                      header.format == EventClip.formatName
                else { return nil }
                return EventSummary(header, fileURL: url)
            }
            .sorted { $0.createdAt > $1.createdAt }
    }
}
