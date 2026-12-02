import Foundation

/// The size of vertical jolt the comma 3X's bump detector sees in a run of accelerometer samples.
///
/// This is a port of `BumpDetector` in opendbc_repo/opendbc/sunnypilot/car/ford/bump_hold.py, so
/// the graph shows the same number the car compares against the Sensitivity setting. Keep the
/// constants and the arithmetic identical to that file.
enum BumpSignal {
    static let gravityTau = 2.0
    static let warmup = 4.0
    static let sampleGapReset = 0.25
    static let gravityNormRange = 7.0...12.5
    static let defaultThreshold = 3.0

    /// History needed ahead of the part being displayed, so the detector is warmed up by then.
    static let leadIn = warmup + 1.0

    /// The detector itself, fed one sample at a time.
    struct Detector: Sendable {
        private var gravity: (x: Double, y: Double, z: Double)?
        private var lastT = 0.0
        private var warm = 0.0

        /// Jolt size in m/s² for this sample. Zero while warming up.
        mutating func update(_ sample: SensorSample) -> Float {
            let (x, y, z) = (Double(sample.x), Double(sample.y), Double(sample.z))
            guard let g = gravity, sample.t - lastT <= BumpSignal.sampleGapReset else {
                gravity = (x, y, z)
                lastT = sample.t
                warm = 0
                return 0
            }
            let dt = sample.t - lastT
            guard dt > 0 else { return 0 }
            lastT = sample.t

            var level: Float = 0
            let norm = (g.x * g.x + g.y * g.y + g.z * g.z).squareRoot()
            if warm >= BumpSignal.warmup, BumpSignal.gravityNormRange.contains(norm) {
                level = Float(abs((x - g.x) * g.x + (y - g.y) * g.y + (z - g.z) * g.z) / norm)
            }

            let alpha = 1 - exp(-dt / BumpSignal.gravityTau)
            gravity = (g.x + alpha * (x - g.x), g.y + alpha * (y - g.y), g.z + alpha * (z - g.z))
            warm += dt
            return level
        }
    }

    /// Jolt size in m/s² for each sample, in order. Zero while the detector is warming up.
    static func levels(for samples: [SensorSample]) -> [Float] {
        var detector = Detector()
        return samples.map { detector.update($0) }
    }

    /// Jolts closer together than this are one bump ringing, not separate bumps.
    static let sameBumpWindow = 0.5

    /// How many separate bumps in `samples` push the jolt above `threshold`. `levels` is parallel
    /// to `samples`. A bump usually rings across the line several times; that counts once.
    static func bumpCount(in samples: ArraySlice<SensorSample>, levels: ArraySlice<Float>, above threshold: Float) -> Int {
        var count = 0
        var lastAbove = -Double.infinity
        for (sample, level) in zip(samples, levels) where level > threshold {
            if sample.t - lastAbove > sameBumpWindow {
                count += 1
            }
            lastAbove = sample.t
        }
        return count
    }
}
