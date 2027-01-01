import Foundation
import Observation

/// A comma 3X the app has connected to. The same address on two networks is two entries: routers
/// hand out the same few addresses, so 192.168.1.50 at home and at the shop are different places.
struct KnownDevice: Codable, Identifiable, Equatable, Sendable {
    var id = UUID()
    var address: String
    /// The Wi-Fi network the comma 3X said it was on. Older device software doesn't say.
    var ssid: String?
    var isFavorite = false
    var lastConnected: Date
}

/// Remembers where the app has connected before, newest first, with favorites kept for good.
@MainActor
@Observable
final class DeviceHistory {
    static let defaultsKey = "knownDevices"
    /// Entries that aren't favorites beyond this many are forgotten, oldest first.
    static let recentLimit = 12

    private(set) var devices: [KnownDevice] = []

    @ObservationIgnored private let defaults: UserDefaults

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        if let data = defaults.data(forKey: Self.defaultsKey),
           let saved = try? JSONDecoder().decode([KnownDevice].self, from: data) {
            devices = saved
        }
    }

    var favorites: [KnownDevice] { devices.filter(\.isFavorite) }
    var recents: [KnownDevice] { devices.filter { !$0.isFavorite } }

    /// The entry for the connection in use: the newest one at that address.
    func current(for address: String) -> KnownDevice? {
        let address = DeviceAddress.display(address)
        return devices.first { $0.address == address }
    }

    /// Note a connection that worked.
    func record(address: String, ssid: String?, at date: Date = .now) {
        let address = DeviceAddress.display(address)
        guard !address.isEmpty else { return }

        let index: Int?
        if let ssid {
            // An entry saved before its network name was known is this same one, now with a name.
            index = devices.firstIndex { $0.address == address && $0.ssid == ssid }
                ?? devices.firstIndex { $0.address == address && $0.ssid == nil }
        } else {
            index = devices.firstIndex { $0.address == address }
        }

        var device = index.map { devices.remove(at: $0) } ?? KnownDevice(address: address, lastConnected: date)
        device.ssid = ssid ?? device.ssid
        device.lastConnected = date
        devices.insert(device, at: 0)

        let forgotten = Set(recents.dropFirst(Self.recentLimit).map(\.id))
        devices.removeAll { forgotten.contains($0.id) }
        save()
    }

    func toggleFavorite(_ id: KnownDevice.ID) {
        guard let index = devices.firstIndex(where: { $0.id == id }) else { return }
        devices[index].isFavorite.toggle()
        save()
    }

    func remove(_ id: KnownDevice.ID) {
        devices.removeAll { $0.id == id }
        save()
    }

    private func save() {
        defaults.set(try? JSONEncoder().encode(devices), forKey: Self.defaultsKey)
    }
}
