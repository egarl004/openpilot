import SwiftUI
import UIKit

@main
struct BPTunerApp: App {
    var body: some Scene {
        WindowGroup {
            RootView()
        }
    }
}

struct RootView: View {
    @State private var stream = SensorStream()
    @State private var showingConnection = false
    @Environment(\.scenePhase) private var scenePhase

    var body: some View {
        NavigationStack {
            AccelerometerScreen(stream: stream) { showingConnection = true }
                .navigationTitle("Accelerometer")
                .navigationBarTitleDisplayMode(.inline)
        }
        .sheet(isPresented: $showingConnection) {
            ConnectionSheet(stream: stream)
        }
        .onAppear {
            if stream.host.isEmpty {
                showingConnection = true
            }
        }
        .onChange(of: scenePhase, initial: true) { _, phase in
            switch phase {
            case .active:
                // This is a dashboard you glance at while tuning; don't let the screen sleep.
                UIApplication.shared.isIdleTimerDisabled = true
                if !stream.isRunning, !stream.host.isEmpty {
                    stream.start()
                }
            case .background:
                UIApplication.shared.isIdleTimerDisabled = false
                stream.stop()
            default:
                break
            }
        }
    }
}
