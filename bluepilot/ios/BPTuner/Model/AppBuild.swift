import Foundation

/// When this copy of the app was built, so two installs with the same name and version can
/// be told apart at a glance.
enum AppBuild {
    static let date: Date? = {
        guard let path = Bundle.main.executablePath,
              let attributes = try? FileManager.default.attributesOfItem(atPath: path)
        else { return nil }
        return attributes[.modificationDate] as? Date
    }()

    /// "App built Dec 7, 2026 at 3:12 PM", or nil if the date can't be read.
    static let label: String? = date.map { "App built \($0.formatted(date: .abbreviated, time: .shortened))" }
}
