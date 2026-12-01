import Foundation

/// Fixed-capacity ring of the most recent samples, oldest first.
struct SampleBuffer: Sendable {
    private var storage: [SensorSample] = []
    private var start = 0
    let capacity: Int

    init(capacity: Int) {
        precondition(capacity > 0)
        self.capacity = capacity
        storage.reserveCapacity(capacity)
    }

    var count: Int { storage.count }
    var isEmpty: Bool { storage.isEmpty }

    var last: SensorSample? {
        guard !storage.isEmpty else { return nil }
        return storage[(start + storage.count - 1) % storage.count]
    }

    mutating func append(_ sample: SensorSample) {
        if storage.count < capacity {
            storage.append(sample)
        } else {
            storage[start] = sample
            start = (start + 1) % capacity
        }
    }

    mutating func removeAll() {
        storage.removeAll(keepingCapacity: true)
        start = 0
    }

    /// Samples with `t >= cutoff`, in chronological order.
    func samples(since cutoff: Double) -> [SensorSample] {
        let n = storage.count
        guard n > 0 else { return [] }

        // Timestamps are monotonic, so binary search for the first sample inside the window.
        var lo = 0
        var hi = n
        while lo < hi {
            let mid = (lo + hi) / 2
            if storage[(start + mid) % n].t < cutoff {
                lo = mid + 1
            } else {
                hi = mid
            }
        }

        var out: [SensorSample] = []
        out.reserveCapacity(n - lo)
        for i in lo..<n {
            out.append(storage[(start + i) % n])
        }
        return out
    }
}
