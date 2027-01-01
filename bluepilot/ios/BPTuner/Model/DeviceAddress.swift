import Foundation

/// Turns what the user typed ("192.168.1.50", "192.168.1.50:8088", "http://…") into portal URLs.
enum DeviceAddress {
    static let defaultPort = 8088

    static func url(for input: String, path: String, query: [URLQueryItem]? = nil) -> URL? {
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
        components.path = path
        components.queryItems = query
        components.fragment = nil
        return components.url
    }

    static func isValid(_ input: String) -> Bool {
        url(for: input, path: "/") != nil
    }

    /// The address the way it is listed and compared: no scheme, no path, and a port only if it isn't the usual one.
    static func display(_ input: String) -> String {
        guard let url = url(for: input, path: "/"), let host = url.host()?.lowercased() else {
            return input.trimmingCharacters(in: .whitespacesAndNewlines)
        }
        let name = host.contains(":") && !host.hasPrefix("[") ? "[\(host)]" : host   // IPv6
        let prefix = url.scheme == "https" ? "https://" : ""
        return prefix + name + (url.port == defaultPort || url.port == nil ? "" : ":\(url.port!)")
    }

    /// One-line explanation of a failed request to the portal.
    static func describe(_ error: Error) -> String {
        guard let urlError = error as? URLError else { return error.localizedDescription }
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
    }
}
