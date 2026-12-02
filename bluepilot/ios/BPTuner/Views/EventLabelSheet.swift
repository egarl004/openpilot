import SwiftUI

/// Asks what a recorded event was: one of the presets, or the driver's own words.
struct EventLabelSheet: View {
    let event: EventSummary
    /// "Name This Event" right after recording, "Rename Event" later.
    var title = "Name This Event"
    var dismissTitle = "Not Now"
    let save: (EventClip.Kind, String) -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var writingOther = false
    @State private var custom = ""
    @FocusState private var customFocused: Bool

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(spacing: 12) {
                    Text("Saved \(event.durationText) around \(event.createdAt.formatted(date: .omitted, time: .standard)).")
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                        .frame(maxWidth: .infinity, alignment: .leading)

                    preset(.pingPonging)
                    preset(.lateralRolling)

                    if writingOther {
                        VStack(spacing: 10) {
                            TextField("What happened?", text: $custom, axis: .vertical)
                                .lineLimit(1...3)
                                .textFieldStyle(.roundedBorder)
                                .focused($customFocused)
                                .submitLabel(.done)
                            Button {
                                save(.other, custom)
                                dismiss()
                            } label: {
                                Text("Save").frame(maxWidth: .infinity)
                            }
                            .buttonStyle(.borderedProminent)
                            .controlSize(.large)
                            .disabled(custom.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                        }
                    } else {
                        Button {
                            writingOther = true
                            customFocused = true
                        } label: {
                            choiceLabel("Other…", selected: event.kind == .other)
                        }
                        .buttonStyle(.bordered)
                        .controlSize(.large)
                    }
                }
                .padding(16)
            }
            .navigationTitle(title)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button(dismissTitle) { dismiss() }
                }
            }
            .onAppear {
                if event.kind == .other {
                    custom = event.label
                }
            }
        }
        .presentationDetents([.medium, .large])
    }

    private func preset(_ kind: EventClip.Kind) -> some View {
        Button {
            save(kind, "")
            dismiss()
        } label: {
            choiceLabel(kind.presetLabel ?? "", selected: event.kind == kind)
        }
        .buttonStyle(.bordered)
        .controlSize(.large)
    }

    private func choiceLabel(_ text: String, selected: Bool) -> some View {
        HStack {
            Text(text).font(.headline)
            Spacer()
            if selected {
                Image(systemName: "checkmark")
                    .accessibilityLabel("Current name")
            }
        }
        .frame(maxWidth: .infinity, minHeight: 32)
    }
}
