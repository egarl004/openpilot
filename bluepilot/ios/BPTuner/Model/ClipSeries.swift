import Foundation

/// One measurement over the length of a clip, with time relative to the button press.
struct ClipSeries: Identifiable {
    struct Point: Identifiable {
        let x: Double
        let y: Double
        var id: Double { x }
    }

    let title: String
    let unit: String
    let points: [Point]

    var id: String { title }

    /// The previews worth showing for whatever channels the clip has.
    static func all(for clip: EventClip) -> [ClipSeries] {
        var out: [ClipSeries] = []
        func add(_ title: String, _ unit: String, _ points: [Point]) {
            if points.count > 1 {
                out.append(ClipSeries(title: title, unit: unit, points: points))
            }
        }
        add("Steering angle", "deg", clip.points(StreamChannel.car) { $0("steeringAngleDeg") })
        // Where the middle of the lane is relative to the car, from the two lane lines.
        add("Lane center offset", "m", clip.points(StreamChannel.model) { value in
            guard let left = value("laneLeftY"), let right = value("laneRightY") else { return nil }
            return (left + right) / 2
        })
        add("Acceleration", "m/s²", clip.points(StreamChannel.car) { $0("aEgo") })
        // Angle mode: the share of the steering request that was passed on.
        add("Steering gain", "share of request", clip.points(StreamChannel.steer) { value in
            guard value("txActive") == 1, let gain = value("gain"), gain > 0 else { return nil }
            return gain
        })
        if out.isEmpty {
            // Older device software only streams the IMU.
            add("Accelerometer Z", "m/s²", clip.points(StreamChannel.accelerometer) { $0("z") })
        }
        return out
    }
}

extension EventClip {
    /// A value per row of `channel`, computed from that row's named columns. Rows where it is nil are skipped.
    func points(_ channel: String, _ value: ((String) -> Double?) -> Double?) -> [ClipSeries.Point] {
        guard let data = channels[channel] else { return [] }
        let index = Dictionary(data.columns.enumerated().map { ($1, $0) }, uniquingKeysWith: { first, _ in first })
        return data.rows.compactMap { row in
            guard let t = row.first ?? nil else { return nil }
            let y = value { name in
                guard let i = index[name], i < row.count else { return nil }
                return row[i]
            }
            return y.map { ClipSeries.Point(x: t - markerT, y: $0) }
        }
    }

    /// The value of a column in the row nearest the button press.
    func valueAtMarker(_ channel: String, _ column: String) -> Double? {
        points(channel) { $0(column) }.min { abs($0.x) < abs($1.x) }?.y
    }
}

extension EventSummary {
    /// "10 s", or "7 s (partial)" when the clip is shorter than asked for.
    var durationText: String {
        let seconds = Int((capturedBefore + capturedAfter).rounded())
        return isComplete ? "\(seconds) s" : "\(seconds) s (partial)"
    }
}
