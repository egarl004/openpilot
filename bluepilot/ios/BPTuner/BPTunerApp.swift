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
    private enum Tab: String {
        case sensors, tuning
    }

    @State private var stream = SensorStream()
    @State private var tuning = TuningStore()
    @State private var showingConnection = false
    @AppStorage("selectedTab") private var selectedTab: Tab = .sensors
    @Environment(\.scenePhase) private var scenePhase

    /// Bump hold's Sensitivity as the device has it, for the line on the Bump graph.
    private var deviceThreshold: Double? {
        guard case .number(let value) = tuning.value(for: "FordBumpHoldThreshold") else { return nil }
        return value
    }

    var body: some View {
        TabView(selection: $selectedTab) {
            NavigationStack {
                AccelerometerScreen(stream: stream, deviceThreshold: deviceThreshold) { showingConnection = true }
                    .navigationTitle("Accelerometer")
                    .navigationBarTitleDisplayMode(.inline)
            }
            .tabItem { Label("Sensors", systemImage: "waveform.path.ecg") }
            .tag(Tab.sensors)

            NavigationStack {
                TuningScreen(store: tuning, host: stream.host) { showingConnection = true }
                    .navigationTitle("Tuning")
                    .navigationBarTitleDisplayMode(.inline)
                    .toolbar {
                        ToolbarItem(placement: .topBarTrailing) {
                            Button("Change Address", systemImage: "antenna.radiowaves.left.and.right") {
                                showingConnection = true
                            }
                        }
                    }
            }
            .tabItem { Label("Tuning", systemImage: "slider.horizontal.3") }
            .tag(Tab.tuning)
        }
        .sheet(isPresented: $showingConnection) {
            ConnectionSheet(stream: stream)
        }
        .onAppear {
            if stream.host.isEmpty {
                showingConnection = true
            }
        }
        .task(id: stream.host) {
            // Load once per address even if the Tuning tab is never opened, so the Bump graph
            // can draw the device's actual Sensitivity.
            await tuning.load(host: stream.host)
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
