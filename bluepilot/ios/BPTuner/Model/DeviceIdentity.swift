import Foundation

/// What the comma 3X says about itself: the software it is running and the Wi-Fi it is on.
struct DeviceIdentity: Equatable, Sendable {
    var commit: String?
    var branch: String?
    var remote: String?
    var ssid: String?

    var shortCommit: String? { commit.map { String($0.prefix(7)) } }

    /// Ask the device. Nil if it didn't answer.
    static func fetch(host: String, session: URLSession) async -> DeviceIdentity? {
        guard let url = DeviceAddress.url(for: host, path: "/api/system/device-info"),
              let info: Info = await get(url, session: session)
        else { return nil }
        var identity = DeviceIdentity(commit: info.git_commit, branch: info.git_branch,
                                      remote: info.git_remote, ssid: info.wifi_ssid)

        // Software from before device-info carried these still has them as plain parameters, so
        // the device most in need of an update can be told apart too. It can't say its Wi-Fi name.
        if identity.commit == nil {
            identity.commit = await parameter("GitCommit", host: host, session: session)
            identity.branch = await parameter("GitBranch", host: host, session: session)
            identity.remote = await parameter("GitRemote", host: host, session: session)
        }
        return identity
    }

    private static func parameter(_ key: String, host: String, session: URLSession) async -> String? {
        guard let url = DeviceAddress.url(for: host, path: "/api/params/get/\(key)"),
              let answer: Parameter = await get(url, session: session),
              let value = answer.value?.trimmingCharacters(in: .whitespacesAndNewlines), !value.isEmpty
        else { return nil }
        return value
    }

    private static func get<T: Decodable>(_ url: URL, session: URLSession) async -> T? {
        guard let (data, response) = try? await session.data(from: url),
              (response as? HTTPURLResponse)?.statusCode == 200
        else { return nil }
        return try? JSONDecoder().decode(T.self, from: data)
    }

    private struct Info: Decodable {
        let git_commit: String?
        let git_branch: String?
        let git_remote: String?
        let wifi_ssid: String?
    }

    private struct Parameter: Decodable {
        let value: String?
    }
}
