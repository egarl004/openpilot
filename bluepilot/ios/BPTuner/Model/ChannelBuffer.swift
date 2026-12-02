import Foundation

/// The last several seconds of one stream channel, oldest first. Every row starts with the
/// device time, followed by the channel's columns in the order the device listed them.
struct ChannelBuffer: Sendable {
    /// Long enough to cover the longest event clip (15 s before the press, 5 s after) with room to spare.
    static let retention = 24.0

    let columns: [String]
    let units: [String]
    private(set) var rows: [[Double]] = []
    private let index: [String: Int]

    init(columns: [String], units: [String] = []) {
        self.columns = columns
        self.units = units
        index = Dictionary(columns.enumerated().map { ($1, $0) }, uniquingKeysWith: { first, _ in first })
    }

    var lastTime: Double? { rows.last?.first }

    /// Where a column sits in each row, or nil if the device doesn't send it.
    func columnIndex(_ column: String) -> Int? { index[column] }

    mutating func append(_ row: [Double]) {
        guard let t = row.first, t.isFinite else { return }
        // The device clock restarts on reboot; anything older would sit in the "future".
        if let last = lastTime, t < last - 1 {
            rows.removeAll(keepingCapacity: true)
        }
        rows.append(row)
        // Trim in batches so appending stays cheap.
        if let first = rows.first?.first, t - first > Self.retention * 1.5 {
            let cutoff = t - Self.retention
            rows.removeFirst(rows.firstIndex { ($0.first ?? 0) >= cutoff } ?? 0)
        }
    }

    mutating func removeAll() {
        rows.removeAll(keepingCapacity: true)
    }

    /// The newest value of a column, or nil if the device doesn't send it or sent no number.
    func latest(_ column: String) -> Double? {
        guard let i = index[column], let row = rows.last, i < row.count, row[i].isFinite else { return nil }
        return row[i]
    }

    func latestFlag(_ column: String) -> Bool? {
        latest(column).map { $0 != 0 }
    }

    /// Rows with `from <= t <= to`, in order.
    func rows(from: Double, to: Double) -> [[Double]] {
        guard let start = rows.firstIndex(where: { ($0.first ?? 0) >= from }) else { return [] }
        let end = rows[start...].firstIndex { ($0.first ?? 0) > to } ?? rows.count
        return Array(rows[start..<end])
    }
}
