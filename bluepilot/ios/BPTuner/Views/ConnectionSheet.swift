import SwiftUI

struct ConnectionSheet: View {
    let stream: SensorStream
    @Environment(\.dismiss) private var dismiss
    @State private var address = ""
    @FocusState private var addressFocused: Bool

    private var isValid: Bool {
        DeviceAddress.isValid(address)
    }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("192.168.1.50", text: $address)
                        .keyboardType(.numbersAndPunctuation)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .submitLabel(.go)
                        .focused($addressFocused)
                        .onSubmit(connect)
                } header: {
                    Text("comma 3X address")
                } footer: {
                    Text("""
                    On the comma 3X, turn on Enable Web Routes Server. The screen then shows the address \
                    to use. Your phone and the comma 3X must be on the same Wi-Fi network or hotspot. \
                    Port \(String(DeviceAddress.defaultPort)) is assumed unless you add one.
                    """)
                }
                if let build = AppBuild.label {
                    Section {
                    } footer: {
                        Text(build)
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
                    Button("Connect", action: connect)
                        .disabled(!isValid)
                }
            }
            .onAppear {
                address = stream.host
                addressFocused = stream.host.isEmpty
            }
        }
        .presentationDetents([.medium, .large])
    }

    private func connect() {
        guard isValid else { return }
        stream.host = address.trimmingCharacters(in: .whitespacesAndNewlines)
        stream.start()
        dismiss()
    }
}
