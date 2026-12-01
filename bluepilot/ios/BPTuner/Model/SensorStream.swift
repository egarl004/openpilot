import Foundation
import Observation

/// Holds a connection to the comma 3X portal's live accelerometer stream and
/// keeps the most recent samples for the graph.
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
    static let defaultPort = 8088

    private(set) var phase: Phase = .idle
    /// Samples per second actually received, measured over the last second.
    private(set) var measuredHz: Double = 0

    /// What the user typed: an IP or hostname, optionally with a port.
    var host: String {
        didSet { UserDefaults.standard.set(host, forKey: Self.hostDefaultsKey) }
    }

    // The graph redraws on its own clock and reads these directly, so changes
    // to them deliberately do not invalidate SwiftUI views.
    @ObservationIgnored private(set) var buffer = SampleBuffer(capacity: 4096)  // ~39 s at 104 Hz
    @ObservationIgnored private var clockOffset: Double?
    @ObservationIgnored private var task: Task<Void, Never>?
    @ObservationIgnored private var rateWindowStart = Date.timeIntervalSinceReferenceDate
    @ObservationIgnored private var rateWindowCount = 0

    init() {
        host = UserDefaults.standard.string(forKey: Self.hostDefaultsKey) ?? ""
    }

    var isRunning: Bool { task != nil }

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
        var text = input.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return nil }
        if !text.contains("://") {
            text = "http://" + text
        }
        guard var components = URLComponents(string: text),
              let scheme = components.scheme, scheme == "http" || scheme == "https",
              let hostName = components.host, !hostName.isEmpty
        else { return nil }
        if components.port == nil {
            components.port = defaultPort
        }
        components.path = "/api/sensors/stream"
        components.query = nil
        components.fragment = nil
        return components.url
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
            case .hello(let version):
                guard version == SensorMessage.supportedVersion else {
                    throw StreamError.unsupportedVersion(version)
                }
                sawHello = true
            case .samples(let samples):
                guard sawHello else { throw StreamError.notThePortal }
                ingest(samples)
            case .status(let onroad, let alive):
                guard sawHello else { throw StreamError.notThePortal }
                if alive {
                    phase = .live
                } else {
                    phase = .waitingForSensor(onroad: onroad)
                    measuredHz = 0
                }
            }
        }
    }

    private func ingest(_ samples: [SensorSample]) {
        guard let newest = samples.last else { return }
        let now = Date.timeIntervalSinceReferenceDate

        // The device clock restarts on reboot; old samples would be in the "future".
        if let last = buffer.last, newest.t < last.t - 1 {
            buffer.removeAll()
            clockOffset = nil
        }
        for sample in samples {
            buffer.append(sample)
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
        case let urlError as URLError:
            switch urlError.code {
            case .timedOut:
                return "No response. Check the address and that the phone and comma 3X are on the same network."
            case .cannotConnectToHost:
                return "Connection refused. Turn on Enable Web Routes Server on the comma 3X."
            case .cannotFindHost, .dnsLookupFailed:
                return "Can't find a device at that address."
            case .notConnectedToInternet, .networkConnectionLost:
                return "Network connection lost."
            default:
                return urlError.localizedDescription
            }
        default:
            return error.localizedDescription
        }
    }
}
