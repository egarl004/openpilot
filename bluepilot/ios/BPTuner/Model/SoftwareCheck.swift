import Foundation
import Observation

/// Compares the commit the comma 3X is running with the newest one on GitHub.
///
/// The comparison is against the repository and branch the device itself was installed from,
/// because that is what its own updater would install.
@MainActor
@Observable
final class SoftwareCheck {
    enum Verdict: Equatable, Sendable {
        case upToDate
        /// GitHub has this many commits the device doesn't.
        case behind(Int)
        /// The device has commits that its branch on GitHub doesn't, and is missing none.
        case ahead
        /// GitHub has never seen the commit the device is running.
        case notOnGitHub

        var needsUpdate: Bool {
            switch self {
            case .behind, .notOnGitHub: true
            case .upToDate, .ahead: false
            }
        }
    }

    private(set) var identity: DeviceIdentity?
    private(set) var verdict: Verdict?
    /// Why the last check has no answer, or why the answer shown may be old.
    private(set) var problem: String?
    private(set) var isChecking = false

    var needsUpdate: Bool { verdict?.needsUpdate ?? false }

    /// GitHub allows 60 anonymous requests an hour, and a shaky connection reconnects often.
    private static let tipLifetime: TimeInterval = 5 * 60

    @ObservationIgnored private var host = ""
    @ObservationIgnored private var checkNumber = 0
    @ObservationIgnored private var tip: (source: GitHubSource, commit: String, fetched: Date)?
    @ObservationIgnored private var compared: (base: String, head: String, verdict: Verdict)?
    @ObservationIgnored private let session: URLSession

    init() {
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 8
        config.waitsForConnectivity = false
        config.requestCachePolicy = .reloadIgnoringLocalCacheData
        config.urlCache = nil
        session = URLSession(configuration: config)
    }

    /// Point at a device. What was known about a different one is dropped, so its flag can't linger.
    func select(host: String) {
        guard host != self.host else { return }
        self.host = host
        identity = nil
        verdict = nil
        problem = nil
    }

    /// Ask the device what it runs. Returns nil if it didn't answer.
    func identify(host: String) async -> DeviceIdentity? {
        select(host: host)
        guard let answer = await DeviceIdentity.fetch(host: host, session: session),
              !Task.isCancelled, host == self.host
        else { return nil }
        if answer.commit != identity?.commit || answer.branch != identity?.branch || answer.remote != identity?.remote {
            verdict = nil   // it was about other software
            problem = nil
        }
        identity = answer
        return answer
    }

    /// Compare the identified device with GitHub. `force` asks GitHub again even if it was asked a moment ago.
    func check(force: Bool = false) async {
        guard let identity else { return }
        checkNumber += 1
        let number = checkNumber
        isChecking = true
        defer { if number == checkNumber { isChecking = false } }

        let outcome: Result<Verdict, CheckError>
        do {
            outcome = .success(try await compare(identity, force: force))
        } catch is CancellationError {
            return
        } catch let error as URLError where error.code == .cancelled {
            return
        } catch let error as CheckError {
            outcome = .failure(error)
        } catch {
            outcome = .failure(.unreachable)
        }
        // The address changed, the device was updated, or a newer check started in the meantime.
        guard number == checkNumber, identity == self.identity else { return }

        switch outcome {
        case .success(let verdict):
            self.verdict = verdict
            problem = nil
        case .failure(let error):
            // An earlier answer about this same commit still stands; losing signal doesn't undo it.
            problem = error.message
        }
    }

    private func compare(_ identity: DeviceIdentity, force: Bool) async throws -> Verdict {
        guard let commit = identity.commit, let branch = identity.branch, branch != "HEAD" else {
            throw CheckError.deviceDoesNotSay
        }
        guard let source = GitHubSource(remote: identity.remote, branch: branch) else {
            throw CheckError.notFromGitHub
        }

        let head: String
        if !force, let tip, tip.source == source, Date.now.timeIntervalSince(tip.fetched) < Self.tipLifetime {
            head = tip.commit
        } else {
            let (data, status) = try await get(source.tipURL, accept: "application/vnd.github.sha")
            guard status == 200 else { throw CheckError(status: status, source: source) }
            head = String(decoding: data, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
            tip = (source, head, .now)
        }

        if head == commit { return .upToDate }
        if let compared, compared.base == commit, compared.head == head { return compared.verdict }

        let (data, status) = try await get(source.compareURL(from: commit, to: head), accept: "application/vnd.github+json")
        let verdict: Verdict
        switch status {
        case 200:
            guard let answer = try? JSONDecoder().decode(Comparison.self, from: data) else { throw CheckError.unreachable }
            verdict = answer.ahead_by > 0 ? .behind(answer.ahead_by) : .ahead
        case 404:
            verdict = .notOnGitHub
        default:
            throw CheckError(status: status, source: source)
        }
        compared = (commit, head, verdict)
        return verdict
    }

    private func get(_ url: URL, accept: String) async throws -> (Data, Int) {
        var request = URLRequest(url: url)
        request.setValue(accept, forHTTPHeaderField: "Accept")
        let (data, response) = try await session.data(for: request)
        return (data, (response as? HTTPURLResponse)?.statusCode ?? 0)
    }

    private struct Comparison: Decodable {
        /// Commits on the branch that the device doesn't have.
        let ahead_by: Int
    }

    private enum CheckError: Error {
        case deviceDoesNotSay
        case notFromGitHub
        case rateLimited
        case notFound(GitHubSource)
        case unreachable

        init(status: Int, source: GitHubSource) {
            switch status {
            case 403, 429: self = .rateLimited
            case 404, 422: self = .notFound(source)
            default: self = .unreachable
            }
        }

        var message: String {
            switch self {
            case .deviceDoesNotSay: "The comma 3X didn't say which version it is running."
            case .notFromGitHub: "This software wasn't installed from GitHub, so there is nothing to compare it with."
            case .rateLimited: "GitHub is limiting requests. Try again in a while."
            case .notFound(let source): "Can't find \(source.branch) in \(source.repository) on GitHub."
            case .unreachable: "Couldn't reach GitHub. Check that the phone has internet."
            }
        }
    }
}

/// A branch of a GitHub repository, worked out from the device's git remote.
struct GitHubSource: Equatable, Sendable {
    let repository: String
    let branch: String

    init?(remote: String?, branch: String) {
        // https://github.com/owner/name.git, git@github.com:owner/name.git, ssh://git@github.com/owner/name
        guard let remote, let host = remote.range(of: "github.com", options: .caseInsensitive) else { return nil }
        let before = remote[..<host.lowerBound].last
        guard before == nil || before == "/" || before == "@" else { return nil }
        guard let separator = remote[host.upperBound...].first, separator == "/" || separator == ":" else { return nil }
        var parts = remote[host.upperBound...].dropFirst().split(separator: "/").map(String.init)
        guard parts.count == 2 else { return nil }
        if parts[1].hasSuffix(".git") { parts[1].removeLast(4) }
        guard !parts[0].isEmpty, !parts[1].isEmpty, !branch.isEmpty else { return nil }
        repository = parts.joined(separator: "/")
        self.branch = branch
    }

    var tipURL: URL { Self.api("/repos/\(repository)/commits/heads/\(branch)") }

    /// Asks for page 2 because page 1 also carries the full text of every changed file.
    func compareURL(from base: String, to head: String) -> URL {
        Self.api("/repos/\(repository)/compare/\(base)...\(head)",
                 query: [URLQueryItem(name: "per_page", value: "1"), URLQueryItem(name: "page", value: "2")])
    }

    private static func api(_ path: String, query: [URLQueryItem]? = nil) -> URL {
        var components = URLComponents()
        components.scheme = "https"
        components.host = "api.github.com"
        components.path = path
        components.queryItems = query
        return components.url!   // a scheme, a host and a path starting with "/" always make a URL
    }
}
