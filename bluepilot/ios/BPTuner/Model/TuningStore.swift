import Foundation
import Observation

/// Reads the comma 3X's lateral tuning controls and writes changes back.
@MainActor
@Observable
final class TuningStore {
    enum Phase: Equatable {
        case idle
        case loading
        case loaded
        case failed(String)
    }

    private(set) var phase: Phase = .idle
    private(set) var sections: [TuningSection] = []
    /// Keys with a write in flight.
    private(set) var saving: Set<String> = []
    /// Last write failure per key, cleared on the next attempt.
    private(set) var errors: [String: String] = [:]

    @ObservationIgnored private var host = ""
    /// What the device last confirmed, for undoing an optimistic change that failed.
    @ObservationIgnored private var confirmed: [String: TuningValue] = [:]
    /// Newest value the user asked for that the device hasn't confirmed yet.
    @ObservationIgnored private var wanted: [String: TuningValue] = [:]
    /// Counts every change the user makes and every answer the device gives to one.
    @ObservationIgnored private var writeCount = 0
    /// `writeCount` when each control was last changed or confirmed. A refresh that was already
    /// on its way before then describes the device as it was BEFORE that write and must not
    /// overrule it: it used to, which left a switch showing off (and event clips recording
    /// it as off) while the device had it on.
    @ObservationIgnored private var lastWrite: [String: Int] = [:]
    /// A pending re-read of the device, see `verifySoon`.
    @ObservationIgnored private var verification: Task<Void, Never>?
    @ObservationIgnored private let session: URLSession = {
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 5
        config.waitsForConnectivity = false
        // Settings must always come from the device itself, never from a remembered answer.
        config.requestCachePolicy = .reloadIgnoringLocalCacheData
        config.urlCache = nil
        return URLSession(configuration: config)
    }()

    /// Every setting the device listed, by key.
    var values: [String: TuningValue] {
        Dictionary(sections.flatMap(\.items).map { ($0.key, $0.value) }, uniquingKeysWith: { first, _ in first })
    }

    func value(for key: String) -> TuningValue? {
        for section in sections {
            if let item = section.items.first(where: { $0.key == key }) {
                return item.value
            }
        }
        return nil
    }

    /// A control is live only when everything it depends on is set the way it needs.
    func isEnabled(_ item: TuningItem, in section: TuningSection) -> Bool {
        section.enabledWhen.merging(item.enabledWhen) { _, new in new }
            .allSatisfy { key, needed in value(for: key) == needed }
    }

    func load(host: String) async {
        self.host = host
        guard let url = DeviceAddress.url(for: host, path: "/api/tuning") else {
            sections = []
            phase = host.trimmingCharacters(in: .whitespaces).isEmpty ? .idle : .failed("That address isn't valid.")
            return
        }
        if sections.isEmpty {
            phase = .loading
        }
        let writesBefore = writeCount
        do {
            let (data, response) = try await session.data(from: url)
            guard let http = response as? HTTPURLResponse else { throw TuningError.notThePortal }
            guard http.statusCode == 200 else { throw TuningError.http(http.statusCode) }
            let body = try JSONDecoder().decode(TuningResponse.self, from: data)
            guard body.version == TuningResponse.supportedVersion else {
                throw TuningError.unsupportedVersion(body.version)
            }
            guard host == self.host else { return }  // the address changed while this was in flight

            // Controls written while this refresh was in flight: the device answered the write
            // after it read the values in this response, so what the app already holds is newer.
            let newer = confirmed.filter { (lastWrite[$0.key] ?? 0) > writesBefore }
            confirmed = Dictionary(body.sections.flatMap(\.items).map { ($0.key, $0.value) }, uniquingKeysWith: { first, _ in first })
                .merging(newer) { _, written in written }
            sections = body.sections
            for (key, value) in newer {
                apply(value, to: key)
            }
            // Don't let a refresh stomp on a change that is still being written.
            for (key, value) in wanted {
                apply(value, to: key)
            }
            phase = .loaded
        } catch is CancellationError {
            return
        } catch let error as URLError where error.code == .cancelled {
            return
        } catch {
            guard host == self.host else { return }
            phase = .failed(Self.describe(error))
        }
    }

    /// Change a control. The screen updates at once; the device's answer then confirms or undoes it.
    func set(_ key: String, to value: TuningValue) {
        guard self.value(for: key) != value || wanted[key] != nil else { return }
        apply(value, to: key)
        wanted[key] = value
        errors[key] = nil
        writeCount += 1
        lastWrite[key] = writeCount
        guard !saving.contains(key) else { return }  // the running write will pick up the new value
        saving.insert(key)
        Task { await flush(key) }
    }

    private func flush(_ key: String) async {
        defer { saving.remove(key) }
        while let value = wanted[key] {
            do {
                let applied = try await post(key: key, value: value)
                confirmed[key] = applied
                writeCount += 1
                lastWrite[key] = writeCount
                if wanted[key] == value {
                    wanted[key] = nil
                    apply(applied, to: key)  // the device may have clamped or snapped it
                    if applied != value {
                        verifySoon()
                    }
                }
            } catch {
                if wanted[key] == value {
                    wanted[key] = nil
                    errors[key] = Self.describe(error)
                    if let previous = confirmed[key] {
                        apply(previous, to: key)
                    }
                }
            }
        }
    }

    /// The device answered a write with a different value than was asked for. Usually that is
    /// clamping or snapping to a step, but device software before the write-and-wait fix
    /// answered with the value from BEFORE the write, which then showed as the control bouncing
    /// back. Ask again shortly so the screen ends up on what the device really holds.
    private func verifySoon() {
        verification?.cancel()
        verification = Task { [weak self] in
            try? await Task.sleep(for: .milliseconds(500))
            guard !Task.isCancelled, let self else { return }
            await self.load(host: self.host)
        }
    }

    private func post(key: String, value: TuningValue) async throws -> TuningValue {
        guard let url = DeviceAddress.url(for: host, path: "/api/tuning/set") else {
            throw TuningError.notThePortal
        }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try JSONEncoder().encode(SetRequest(key: key, value: value))

        let (data, response) = try await session.data(for: request)
        guard let http = response as? HTTPURLResponse else { throw TuningError.notThePortal }
        let body = try? JSONDecoder().decode(TuningSetResponse.self, from: data)
        if http.statusCode == 200, let applied = body?.value {
            return applied
        }
        if let message = body?.error {
            throw TuningError.refused(message)
        }
        throw TuningError.http(http.statusCode)
    }

    private func apply(_ value: TuningValue, to key: String) {
        for s in sections.indices {
            if let i = sections[s].items.firstIndex(where: { $0.key == key }) {
                if sections[s].items[i].value != value {
                    sections[s].items[i].value = value
                }
                return
            }
        }
    }

    private struct SetRequest: Encodable {
        let key: String
        let value: TuningValue
    }

    private enum TuningError: Error {
        case http(Int)
        case notThePortal
        case unsupportedVersion(Int)
        case refused(String)
    }

    private static func describe(_ error: Error) -> String {
        switch error {
        case TuningError.http(404):
            return "The device's software doesn't have the tuning controls. Install the build from this repo."
        case TuningError.http(let code):
            return "The device answered with HTTP \(code)."
        case TuningError.notThePortal:
            return "Something answered at that address, but it isn't the BluePilot portal."
        case TuningError.unsupportedVersion(let version):
            return "The device sends tuning version \(version); this app needs version \(TuningResponse.supportedVersion)."
        case TuningError.refused(let message):
            return message
        case is DecodingError:
            return "The device's answer wasn't in the expected format."
        default:
            return DeviceAddress.describe(error)
        }
    }
}
