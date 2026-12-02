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

/// The channels the app asks the portal for. A device on older software knows fewer of them and
/// leaves the rest out of its hello line, which is how the app finds out.
enum StreamChannel {
    static let accelerometer = "accelerometer"
    static let gyroscope = "gyroscope"
    /// carState: speed, steering angle, driver torque, pedals, blinkers.
    static let car = "car"
    /// carControl: whether steering and speed control are active, and what was asked for.
    static let control = "control"
    /// carOutput: what the car controller actually sent.
    static let output = "output"
    /// BluePilot controller state, including bump hold.
    static let bp = "bp"
    static let model = "model"
    static let lead = "lead"
    static let plan = "plan"
    static let params = "params"
    /// The lateral frame as sent to the steering system, and how angle mode arrived at it.
    static let steer = "steer"
    /// The steering system's own status, read back off CAN.
    static let pscm = "pscm"
    /// The device's running estimate of steering delay.
    static let delay = "delay"
    /// Body attitude and rates from the device's motion estimate.
    static let pose = "pose"

    static let all = [accelerometer, gyroscope, car, control, output, bp, model, lead, plan, params,
                      steer, pscm, delay, pose]
}

/// A line of the portal's `/api/sensors/stream` response
/// (see bluepilot/backend/realtime/sensor_stream.py for the format).
enum SensorMessage: Equatable {
    /// `columns` and `units` are per channel, both starting with the time column.
    case hello(version: Int, services: [String], columns: [String: [String]], units: [String: [String]])
    /// Rows per channel, each starting with the device time. A value the device could not
    /// express as a number arrives as NaN.
    case samples([String: [[Double]]])
    case status(onroad: Bool, alive: [String: Bool])

    static let supportedVersion = 1

    /// What the two IMU channels carry on a device too old to describe its channels.
    private static let imuColumns = ["t", "x", "y", "z"]

    static func decode(line: String) -> SensorMessage? {
        guard let data = line.data(using: .utf8),
              let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let type = object["type"] as? String
        else { return nil }

        switch type {
        case "hello":
            let services = object["services"] as? [String] ?? []
            var columns = object["columns"] as? [String: [String]] ?? [:]
            for service in services where columns[service] == nil {
                columns[service] = imuColumns
            }
            return .hello(version: object["version"] as? Int ?? 0,
                          services: services,
                          columns: columns,
                          units: object["units"] as? [String: [String]] ?? [:])
        case "samples":
            var channels: [String: [[Double]]] = [:]
            for (key, value) in object where key != "type" {
                guard let rows = value as? [[Any]] else { continue }
                channels[key] = rows.map { row in
                    row.map { ($0 as? NSNumber)?.doubleValue ?? .nan }
                }
            }
            return .samples(channels)
        case "status":
            return .status(onroad: object["onroad"] as? Bool ?? false,
                           alive: object["alive"] as? [String: Bool] ?? [:])
        default:
            return nil
        }
    }
}
