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
    @ObservationIgnored private let session: URLSession = {
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 5
        config.waitsForConnectivity = false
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
        do {
            let (data, response) = try await session.data(from: url)
            guard let http = response as? HTTPURLResponse else { throw TuningError.notThePortal }
            guard http.statusCode == 200 else { throw TuningError.http(http.statusCode) }
            let body = try JSONDecoder().decode(TuningResponse.self, from: data)
            guard body.version == TuningResponse.supportedVersion else {
                throw TuningError.unsupportedVersion(body.version)
            }
            guard host == self.host else { return }  // the address changed while this was in flight

            confirmed = Dictionary(uniqueKeysWithValues: body.sections.flatMap(\.items).map { ($0.key, $0.value) })
            sections = body.sections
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
                if wanted[key] == value {
                    wanted[key] = nil
                    apply(applied, to: key)  // the device may have clamped or snapped it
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
