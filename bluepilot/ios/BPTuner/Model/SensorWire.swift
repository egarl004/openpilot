import Foundation

/// One accelerometer reading as published by sensord on the comma 3X.
struct SensorSample: Sendable, Equatable {
    /// Seconds on the device's monotonic clock.
    var t: Double
    /// m/s², device frame, gravity included.
    var x: Float
    var y: Float
    var z: Float

    subscript(axis: Axis) -> Float {
        switch axis {
        case .x: x
        case .y: y
        case .z: z
        }
    }
}

enum Axis: Int, CaseIterable, Identifiable, Sendable {
    case x, y, z

    var id: Int { rawValue }

    var label: String {
        switch self {
        case .x: "X"
        case .y: "Y"
        case .z: "Z"
        }
    }
}

/// A line of the portal's `/api/sensors/stream` response
/// (see bluepilot/backend/realtime/sensor_stream.py for the format).
enum SensorMessage: Equatable {
    case hello(version: Int)
    case samples([SensorSample])
    case status(onroad: Bool, accelerometerAlive: Bool)

    static let supportedVersion = 1

    static func decode(line: String) -> SensorMessage? {
        guard let data = line.data(using: .utf8),
              let envelope = try? JSONDecoder().decode(Envelope.self, from: data)
        else { return nil }

        switch envelope.type {
        case "hello":
            return .hello(version: envelope.version ?? 0)
        case "samples":
            let samples = (envelope.accelerometer ?? []).compactMap { row -> SensorSample? in
                guard row.count >= 4 else { return nil }
                return SensorSample(t: row[0], x: Float(row[1]), y: Float(row[2]), z: Float(row[3]))
            }
            return .samples(samples)
        case "status":
            return .status(onroad: envelope.onroad ?? false,
                           accelerometerAlive: envelope.alive?["accelerometer"] ?? false)
        default:
            return nil
        }
    }

    private struct Envelope: Decodable {
        let type: String
        let version: Int?
        let accelerometer: [[Double]]?
        let onroad: Bool?
        let alive: [String: Bool]?
    }
}
