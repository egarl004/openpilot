import SwiftUI

/// The "Mark Event" button, pinned above the tab bar on every tab so it is one tap away
/// whatever is on screen.
struct EventBar: View {
    let events: EventStore
    let stream: SensorStream
    let tuning: TuningStore

    private var canRecord: Bool { stream.phase == .live }

    var body: some View {
        VStack(spacing: 4) {
            if let capture = events.capture {
                RecordingProgress(capture: capture)
            } else {
                Button {
                    events.mark(stream: stream, tuning: tuning)
                } label: {
                    Label("Mark Event", systemImage: "record.circle")
                        .font(.headline)
                        .frame(maxWidth: .infinity, minHeight: 32)
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.large)
                .tint(.red)
                .disabled(!canRecord)
                .accessibilityHint("Saves the 5 seconds before and after now.")
            }

            if let error = events.lastError {
                Text(error)
                    .font(.footnote)
                    .foregroundStyle(.red)
            } else if !canRecord && events.capture == nil {
                Text("Connect with the car on to record events.")
                    .font(.footnote)
                    .foregroundStyle(.secondary)
            }
        }
        .padding(.horizontal, 16)
        .padding(.top, 8)
        .padding(.bottom, 6)
        .frame(maxWidth: .infinity)
        .background(.bar)
        .sensoryFeedback(.impact(weight: .heavy), trigger: events.capture?.started)
        .sensoryFeedback(.success, trigger: events.events.first?.id)
    }
}

private struct RecordingProgress: View {
    let capture: EventStore.Capture

    var body: some View {
        TimelineView(.periodic(from: capture.started, by: 0.1)) { context in
            let elapsed = context.date.timeIntervalSince(capture.started)
            let remaining = EventStore.postSeconds - elapsed
            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Image(systemName: "record.circle.fill")
                        .foregroundStyle(.red)
                        .symbolEffect(.pulse)
                    Text(remaining > 0 ? "Recording, \(Int(remaining.rounded(.up))) s left" : "Saving…")
                        .font(.headline)
                        .monospacedDigit()
                    Spacer()
                }
                ProgressView(value: min(max(elapsed, 0), EventStore.postSeconds), total: EventStore.postSeconds)
                    .tint(.red)
            }
            .frame(minHeight: 50)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel("Recording event")
            .accessibilityValue(remaining > 0 ? "\(Int(remaining.rounded(.up))) seconds left" : "saving")
        }
    }
}
