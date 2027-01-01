import SwiftUI

struct ConnectionSheet: View {
    let stream: SensorStream
    let history: DeviceHistory
    let software: SoftwareCheck
    @Environment(\.dismiss) private var dismiss
    @State private var address = ""
    @FocusState private var addressFocused: Bool

    private var isValid: Bool {
        DeviceAddress.isValid(address)
    }

    /// The entry in use, while it is actually answering.
    private var connectedID: KnownDevice.ID? {
        stream.isConnected ? history.current(for: stream.host)?.id : nil
    }

    var body: some View {
        NavigationStack {
            Form {
                Section("comma 3X address") {
                    TextField("192.168.1.50", text: $address)
                        .keyboardType(.numbersAndPunctuation)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .submitLabel(.go)
                        .focused($addressFocused)
                        .onSubmit { connect(to: address) }
                }

                SoftwareSection(software: software)

                deviceSection("Favorites", history.favorites)
                deviceSection("Recent", history.recents)

                Section {
                } footer: {
                    VStack(alignment: .leading, spacing: 12) {
                        Text("""
                        On the comma 3X, turn on Enable Web Routes Server. The screen then shows the address \
                        to use. Your phone and the comma 3X must be on the same Wi-Fi network or hotspot. \
                        Port \(String(DeviceAddress.defaultPort)) is assumed unless you add one.
                        """)
                        if let build = AppBuild.label {
                            Text(build)
                        }
                    }
                }
            }
            .navigationTitle("Connection")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Connect") { connect(to: address) }
                        .disabled(!isValid)
                }
            }
            .onAppear {
                address = stream.host
                // With places to pick from, the keyboard would only cover them.
                addressFocused = stream.host.isEmpty && history.devices.isEmpty
            }
        }
        .presentationDetents([.medium, .large])
    }

    @ViewBuilder
    private func deviceSection(_ title: String, _ devices: [KnownDevice]) -> some View {
        if !devices.isEmpty {
            Section(title) {
                ForEach(devices) { device in
                    DeviceRow(device: device, isConnected: device.id == connectedID) {
                        connect(to: device.address)
                    } toggleFavorite: {
                        withAnimation { history.toggleFavorite(device.id) }
                    }
                    .swipeActions(edge: .trailing) {
                        Button("Remove", systemImage: "trash", role: .destructive) {
                            history.remove(device.id)
                        }
                    }
                }
            }
        }
    }

    private func connect(to address: String) {
        guard DeviceAddress.isValid(address) else { return }
        stream.host = address.trimmingCharacters(in: .whitespacesAndNewlines)
        stream.start()
        dismiss()
    }
}

/// Network name, then address. Tap to connect; the star keeps it under Favorites.
private struct DeviceRow: View {
    let device: KnownDevice
    let isConnected: Bool
    let connect: () -> Void
    let toggleFavorite: () -> Void

    var body: some View {
        HStack(spacing: 12) {
            Button(action: connect) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(device.ssid ?? "Unknown network")
                        .foregroundStyle(device.ssid == nil ? .secondary : .primary)
                        .lineLimit(1)
                    HStack(spacing: 6) {
                        Text(device.address)
                            .monospacedDigit()
                        Text("·")
                        if isConnected {
                            Text("Connected").foregroundStyle(.green)
                        } else {
                            Text(device.lastConnected, format: .relative(presentation: .named))
                        }
                    }
                    .font(.footnote)
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityHint("Connects to this comma 3X.")

            Button(action: toggleFavorite) {
                Image(systemName: device.isFavorite ? "star.fill" : "star")
                    .foregroundStyle(device.isFavorite ? Color.yellow : Color.secondary)
                    .frame(width: 32, height: 32)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.borderless)
            .accessibilityLabel(device.isFavorite ? "Remove from Favorites" : "Add to Favorites")
        }
    }
}
