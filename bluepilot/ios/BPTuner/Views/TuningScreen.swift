import SwiftUI

struct TuningScreen: View {
    let store: TuningStore
    let host: String
    let editConnection: () -> Void

    var body: some View {
        Group {
            switch store.phase {
            case .idle:
                ContentUnavailableView {
                    Label("Not connected", systemImage: "wifi.slash")
                } description: {
                    Text("Enter your comma 3X's address to load its tuning controls.")
                } actions: {
                    Button("Connect", action: editConnection)
                }
            case .loading:
                ProgressView("Loading from \(host)…")
            case .failed(let message) where store.sections.isEmpty:
                ContentUnavailableView {
                    Label("Can't load tuning", systemImage: "exclamationmark.triangle")
                } description: {
                    Text(message)
                } actions: {
                    Button("Try Again") { Task { await store.load(host: host) } }
                    Button("Change Address", action: editConnection)
                }
            case .loaded, .failed:
                controls
            }
        }
        .task(id: host) {
            await store.load(host: host)
        }
    }

    private var controls: some View {
        ScrollViewReader { proxy in
            controlList
                #if DEBUG
                // `-debugTuningScrollTo <control key>` opens the list at that control, for checking
                // sections further down without touching the screen.
                .task(id: store.sections.count) {
                    guard let key = UserDefaults.standard.string(forKey: "debugTuningScrollTo"), !store.sections.isEmpty else { return }
                    try? await Task.sleep(for: .milliseconds(400))
                    proxy.scrollTo(key, anchor: .center)
                }
                #endif
        }
    }

    private var controlList: some View {
        List {
            if case .failed(let message) = store.phase {
                Section {
                    Label(message, systemImage: "exclamationmark.triangle.fill")
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                } footer: {
                    Text("Showing the values from the last successful load.")
                }
            }

            ForEach(store.sections) { section in
                Section {
                    ForEach(section.items) { item in
                        TuningRow(item: item, store: store, isEnabled: store.isEnabled(item, in: section))
                            .id(item.key)
                    }
                } header: {
                    Text(section.title)
                } footer: {
                    if let footer = section.footer, !footer.isEmpty {
                        Text(footer)
                    }
                }
            }
        }
        .listStyle(.insetGrouped)
        .refreshable {
            await store.load(host: host)
        }
    }
}

private struct TuningRow: View {
    let item: TuningItem
    let store: TuningStore
    let isEnabled: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            switch item.type {
            case .bool:
                Toggle(isOn: Binding(
                    get: { item.value.boolValue },
                    set: { store.set(item.key, to: .bool($0)) }
                )) {
                    title
                }
            case .choice:
                title
                Picker(item.title, selection: Binding(
                    get: { Int(item.value.doubleValue) },
                    set: { store.set(item.key, to: .number(Double($0))) }
                )) {
                    ForEach(Array((item.options ?? []).enumerated()), id: \.offset) { index, name in
                        Text(name).tag(index)
                    }
                }
                .pickerStyle(.segmented)
                .labelsHidden()
            case .int, .float:
                NumberControl(item: item, store: store)
            }

            Text(item.detail)
                .font(.footnote)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)

            if let error = store.errors[item.key] {
                Label("Not saved. \(error)", systemImage: "exclamationmark.triangle.fill")
                    .font(.footnote)
                    .foregroundStyle(.red)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(.vertical, 4)
        .disabled(!isEnabled)
        .opacity(isEnabled ? 1 : 0.45)
    }

    private var title: some View {
        HStack(spacing: 6) {
            Text(item.title)
            if store.saving.contains(item.key) {
                ProgressView().controlSize(.mini)
            }
        }
    }
}

/// Slider for coarse moves, minus/plus buttons for single steps. Writes when the finger lifts.
private struct NumberControl: View {
    let item: TuningItem
    let store: TuningStore

    /// Slider position while it is being dragged; nil otherwise.
    @State private var dragValue: Double?

    private var low: Double { item.min ?? 0 }
    private var high: Double { item.max ?? 1 }
    private var step: Double { item.step ?? 1 }
    private var shown: Double { dragValue ?? item.value.doubleValue }

    var body: some View {
        HStack(spacing: 6) {
            Text(item.title)
            if store.saving.contains(item.key) {
                ProgressView().controlSize(.mini)
            }
            Spacer(minLength: 8)
            Text(item.formatted(shown))
                .font(.body.monospacedDigit().weight(.medium))
                .contentTransition(.identity)
        }

        HStack(spacing: 10) {
            stepButton("minus", label: "Decrease \(item.title)", by: -step)
                .disabled(shown <= low)

            Slider(
                value: Binding(get: { shown }, set: { dragValue = snap($0) }),
                in: low...high,
                onEditingChanged: { editing in
                    if !editing, let value = dragValue {
                        store.set(item.key, to: .number(value))
                        dragValue = nil
                    }
                }
            )
            .accessibilityLabel(item.title)
            .accessibilityValue(item.formatted(shown))

            stepButton("plus", label: "Increase \(item.title)", by: step)
                .disabled(shown >= high)
        }
    }

    private func stepButton(_ symbol: String, label: String, by delta: Double) -> some View {
        Button {
            store.set(item.key, to: .number(snap(item.value.doubleValue + delta)))
        } label: {
            Image(systemName: symbol)
                .frame(width: 30, height: 30)
        }
        .buttonStyle(.bordered)
        .buttonBorderShape(.circle)
        .accessibilityLabel(label)
    }

    private func snap(_ value: Double) -> Double {
        let clamped = Swift.min(Swift.max(value, low), high)
        let snapped = low + ((clamped - low) / step).rounded() * step
        // Trim binary noise (0.30000000000000004) so the value compares equal to the device's.
        let scale = pow(10.0, Double(item.decimals + 2))
        return Swift.min(Swift.max((snapped * scale).rounded() / scale, low), high)
    }
}
