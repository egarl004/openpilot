import Foundation
import Observation

/// Holds a connection to the comma 3X portal's live stream and keeps the most recent
/// measurements: accelerometer samples for the graph, and every other channel the device
/// offers for the status tiles and event clips.
@MainActor
@Observable
final class SensorStream {
    enum Phase: Equatable {
        case idle
        case connecting
        /// Samples are arriving.
        case live
        /// Connected, but sensord is not publishing (it only runs while the car is on).
        case waitingForSensor(onroad: Bool)
        case failed(String)
    }

    static let hostDefaultsKey = "deviceHost"
    /// How long a tile stays lit after a bump or a hold, so a 50 ms event is still seen.
    static let bumpLatch = 1.0

    private(set) var phase: Phase = .idle
    /// Samples per second actually received, measured over the last second.
    private(set) var measuredHz: Double = 0
    private(set) var status = DriveStatus()
    /// The channels this device streams. Older device software only has the accelerometer and gyroscope.
    private(set) var channelNames: Set<String> = []

    /// What the user typed: an IP or hostname, optionally with a port.
    var host: String {
        didSet { UserDefaults.standard.set(host, forKey: Self.hostDefaultsKey) }
    }

    /// The jolt size that counts as a bump: bump hold's Sensitivity on the device.
    @ObservationIgnored var bumpThreshold = BumpSignal.defaultThreshold

    // The graph redraws on its own clock and reads these directly, so changes
    // to them deliberately do not invalidate SwiftUI views.
    @ObservationIgnored private(set) var buffer = SampleBuffer(capacity: 4096)  // ~39 s at 104 Hz
    @ObservationIgnored private(set) var channels: [String: ChannelBuffer] = [:]
    @ObservationIgnored private var clockOffset: Double?
    @ObservationIgnored private var task: Task<Void, Never>?
    @ObservationIgnored private var rateWindowStart = Date.timeIntervalSinceReferenceDate
    @ObservationIgnored private var rateWindowCount = 0
    @ObservationIgnored private var detector = BumpSignal.Detector()
    @ObservationIgnored private var lastBumpT: Double?
    @ObservationIgnored private var lastHoldT: Double?

    init() {
        host = UserDefaults.standard.string(forKey: Self.hostDefaultsKey) ?? ""
    }

    var isRunning: Bool { task != nil }

    /// The device is answering, whether or not the car is on.
    var isConnected: Bool {
        switch phase {
        case .live, .waitingForSensor: true
        case .idle, .connecting, .failed: false
        }
    }

    /// The newest time on the device's clock that any channel has reported.
    var latestDeviceTime: Double? {
        channels.values.compactMap(\.lastTime).max() ?? buffer.last?.t
    }

    func start() {
        stop()
        guard let url = Self.streamURL(for: host) else {
            phase = host.trimmingCharacters(in: .whitespaces).isEmpty ? .idle : .failed("That address isn't valid.")
            return
        }
        phase = .connecting
        task = Task { [weak self] in
            await self?.run(url: url)
        }
    }

    func stop() {
        task?.cancel()
        task = nil
        phase = .idle
        measuredHz = 0
        status = DriveStatus()
    }

    /// The device's clock "now", estimated from sample timestamps so the graph can
    /// scroll smoothly between network frames. Holds still once data stops arriving.
    func displayNow(at date: Date) -> Double? {
        guard let last = buffer.last else { return nil }
        guard let clockOffset else { return last.t }
        let estimate = date.timeIntervalSinceReferenceDate + clockOffset
        return min(max(estimate, last.t), last.t + 0.25)
    }

    static func streamURL(for input: String) -> URL? {
        DeviceAddress.url(for: input, path: "/api/sensors/stream",
                          query: [URLQueryItem(name: "services", value: StreamChannel.all.joined(separator: ","))])
    }

    // MARK: - Connection

    private func run(url: URL) async {
        let config = URLSessionConfiguration.ephemeral
        // The device sends a status line every second, so 5 s of silence means the link is gone.
        config.timeoutIntervalForRequest = 5
        config.waitsForConnectivity = false
        config.requestCachePolicy = .reloadIgnoringLocalCacheData
        let session = URLSession(configuration: config)
        defer { session.invalidateAndCancel() }

        while !Task.isCancelled {
            do {
                try await streamOnce(url: url, session: session)
                if Task.isCancelled { return }
                phase = .failed("The device closed the stream.")
            } catch is CancellationError {
                return
            } catch let error as URLError where error.code == .cancelled {
                return
            } catch {
                if Task.isCancelled { return }
                phase = .failed(Self.describe(error))
            }
            measuredHz = 0
            status = DriveStatus()
            try? await Task.sleep(for: .seconds(1.5))
        }
    }

    private func streamOnce(url: URL, session: URLSession) async throws {
        let (bytes, response) = try await session.bytes(from: url)
        guard let http = response as? HTTPURLResponse else {
            throw StreamError.notThePortal
        }
        guard http.statusCode == 200 else {
            throw StreamError.http(http.statusCode)
        }

        var sawHello = false
        for try await line in bytes.lines {
            guard let message = SensorMessage.decode(line: line) else { continue }
            switch message {
            case .hello(let version, let services, let columns, let units):
                guard version == SensorMessage.supportedVersion else {
                    throw StreamError.unsupportedVersion(version)
                }
                sawHello = true
                adopt(services: services, columns: columns, units: units)
            case .samples(let frame):
                guard sawHello else { throw StreamError.notThePortal }
                ingest(frame)
            case .status(let onroad, let alive):
                guard sawHello else { throw StreamError.notThePortal }
                if alive[StreamChannel.accelerometer] ?? false {
                    phase = .live
                } else {
                    phase = .waitingForSensor(onroad: onroad)
                    measuredHz = 0
                }
                refreshStatus()
            }
        }
    }

    /// A new connection may be to different software, so rebuild the channel list from its hello.
    /// Buffers of channels that are still offered are kept: a reconnect shouldn't erase the last
    /// few seconds an event clip may need.
    private func adopt(services: [String], columns: [String: [String]], units: [String: [String]]) {
        var next: [String: ChannelBuffer] = [:]
        for service in services {
            let wanted = columns[service] ?? []
            if let existing = channels[service], existing.columns == wanted {
                next[service] = existing
            } else {
                next[service] = ChannelBuffer(columns: wanted, units: units[service] ?? [])
            }
        }
        channels = next
        if channelNames != Set(services) {
            channelNames = Set(services)
        }
    }

    private func ingest(_ frame: [String: [[Double]]]) {
        for (name, rows) in frame {
            for row in rows {
                channels[name]?.append(row)
            }
        }

        if let rows = frame[StreamChannel.accelerometer] {
            ingestAccelerometer(rows.compactMap { row in
                guard row.count >= 4 else { return nil }
                return SensorSample(t: row[0], x: Float(row[1]), y: Float(row[2]), z: Float(row[3]))
            })
        }
        if let rows = frame[StreamChannel.bp], let column = channels[StreamChannel.bp]?.columnIndex("bumpHoldActive") {
            for row in rows where column < row.count && row[column] != 0 {
                lastHoldT = row[0]
            }
        }
        refreshStatus()
    }

    private func ingestAccelerometer(_ samples: [SensorSample]) {
        guard let newest = samples.last else { return }
        let now = Date.timeIntervalSinceReferenceDate

        // The device clock restarts on reboot; old samples would be in the "future".
        if let last = buffer.last, newest.t < last.t - 1 {
            buffer.removeAll()
            clockOffset = nil
            detector = BumpSignal.Detector()
            lastBumpT = nil
            lastHoldT = nil
        }
        let threshold = Float(bumpThreshold)
        for sample in samples {
            buffer.append(sample)
            if detector.update(sample) > threshold {
                lastBumpT = sample.t
            }
        }

        // Network delay only ever makes a frame arrive late, so the largest offset seen
        // is the best estimate. Let it sag slowly so it can follow clock drift.
        let candidate = newest.t - now
        clockOffset = max(candidate, (clockOffset ?? -.infinity) - 0.0005)

        rateWindowCount += samples.count
        let elapsed = now - rateWindowStart
        if elapsed >= 1 {
            measuredHz = Double(rateWindowCount) / elapsed
            rateWindowCount = 0
            rateWindowStart = now
        }

        if phase != .live {
            phase = .live
        }
    }

    /// Recompute the tiles from the newest rows. Assigns only on change, so SwiftUI isn't
    /// invalidated 25 times a second.
    private func refreshStatus() {
        var next = DriveStatus()
        if let now = latestDeviceTime {
            // A channel that has gone quiet says nothing about the present.
            func fresh(_ name: String) -> ChannelBuffer? {
                guard let channel = channels[name], let t = channel.lastTime, now - t < 1 else { return nil }
                return channel
            }
            next.handsOnWheel = fresh(StreamChannel.car)?.latestFlag("steeringPressed")
            let control = fresh(StreamChannel.control)
            next.steeringActive = control?.latestFlag("latActive")
            next.speedActive = control?.latestFlag("longActive")
            next.reportsBumpHold = fresh(StreamChannel.bp)?.columnIndex("bumpHoldActive") != nil

            if let lastHoldT, now - lastHoldT < Self.bumpLatch {
                next.bump = .holding
            } else if let lastBumpT, now - lastBumpT < Self.bumpLatch {
                next.bump = .detected
            }
        }
        if next != status {
            status = next
        }
    }

    private enum StreamError: Error {
        case http(Int)
        case notThePortal
        case unsupportedVersion(Int)
    }

    private static func describe(_ error: Error) -> String {
        switch error {
        case StreamError.http(404):
            return "The device is reachable, but its software doesn't have the sensor stream. Install the build from this repo."
        case StreamError.http(503):
            return "The device is reachable, but the portal is busy or disabled."
        case StreamError.http(let code):
            return "The device answered with HTTP \(code)."
        case StreamError.notThePortal:
            return "Something answered at that address, but it isn't the BluePilot portal."
        case StreamError.unsupportedVersion(let version):
            return "The device speaks stream version \(version); this app needs version \(SensorMessage.supportedVersion)."
        default:
            return DeviceAddress.describe(error)
        }
    }
}
