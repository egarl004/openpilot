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
        case sensors, tuning, events
    }

    @State private var stream = SensorStream()
    @State private var tuning = TuningStore()
    @State private var events = EventStore()
    @State private var history = DeviceHistory()
    @State private var software = SoftwareCheck()
    @State private var showingConnection = false
    @State private var eventsPath: [EventSummary.ID] = []
    @AppStorage("selectedTab") private var selectedTab: Tab = .sensors
    @Environment(\.scenePhase) private var scenePhase

    /// Bump hold's Sensitivity as the device has it, for the line on the Bump graph.
    private var deviceThreshold: Double? {
        guard case .number(let value) = tuning.value(for: "FordBumpHoldThreshold") else { return nil }
        return value
    }

    private var bumpHoldEnabled: Bool? {
        guard case .bool(let on) = tuning.value(for: "FordBumpHoldEnabled") else { return nil }
        return on
    }

    var body: some View {
        TabView(selection: $selectedTab) {
            NavigationStack {
                AccelerometerScreen(stream: stream, deviceThreshold: deviceThreshold,
                                    bumpHoldEnabled: bumpHoldEnabled) { showingConnection = true }
                    .navigationTitle("Sensors")
                    .navigationBarTitleDisplayMode(.inline)
                    .updateFlag(software) { showingConnection = true }
                    .safeAreaInset(edge: .bottom, spacing: 0) { eventBar }
            }
            .tabItem { Label("Sensors", systemImage: "waveform.path.ecg") }
            .tag(Tab.sensors)

            NavigationStack {
                TuningScreen(store: tuning, host: stream.host) { showingConnection = true }
                    .navigationTitle("Tuning")
                    .navigationBarTitleDisplayMode(.inline)
                    .updateFlag(software) { showingConnection = true }
                    .toolbar {
                        ToolbarItem(placement: .topBarTrailing) {
                            Button("Change Address", systemImage: "antenna.radiowaves.left.and.right") {
                                showingConnection = true
                            }
                        }
                    }
                    .safeAreaInset(edge: .bottom, spacing: 0) { eventBar }
            }
            .tabItem { Label("Tuning", systemImage: "slider.horizontal.3") }
            .tag(Tab.tuning)

            NavigationStack(path: $eventsPath) {
                EventsScreen(events: events)
                    .navigationTitle("Events")
                    .navigationBarTitleDisplayMode(.inline)
                    .updateFlag(software) { showingConnection = true }
                    .safeAreaInset(edge: .bottom, spacing: 0) { eventBar }
                    .navigationDestination(for: EventSummary.ID.self) { id in
                        EventDetailScreen(events: events, id: id)
                            .safeAreaInset(edge: .bottom, spacing: 0) { eventBar }
                    }
            }
            .tabItem { Label("Events", systemImage: "record.circle") }
            .badge(events.events.count(where: { $0.kind == .unlabeled }))
            .tag(Tab.events)
        }
        .sheet(isPresented: $showingConnection) {
            ConnectionSheet(stream: stream, history: history, software: software)
        }
        .sheet(item: Binding(get: { events.needsLabel }, set: { events.needsLabel = $0 })) { event in
            EventLabelSheet(event: event) { kind, text in
                Task { await events.setLabel(event.id, kind: kind, text: text) }
            }
        }
        .onAppear {
            if stream.host.isEmpty {
                showingConnection = true
            }
        }
        .task {
            await events.load()
            #if DEBUG
            // `-debugOpenNewestEvent YES` goes straight to the newest clip, for checking that screen.
            if UserDefaults.standard.bool(forKey: "debugOpenNewestEvent"), let newest = events.events.first {
                eventsPath = [newest.id]
            }
            #endif
        }
        .task(id: stream.host) {
            // Load once per address even if the Tuning tab is never opened, so the Bump graph
            // can draw the device's actual Sensitivity.
            await tuning.load(host: stream.host)
        }
        .task(id: Connection(host: stream.host, isConnected: stream.isConnected)) {
            await followConnection()
        }
        .onChange(of: deviceThreshold, initial: true) { _, threshold in
            stream.bumpThreshold = threshold ?? BumpSignal.defaultThreshold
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
        #if DEBUG
        .task {
            // For checking the recording flow without touching the screen:
            // launch with `-debugMarkAfter 6` to press Mark Event 6 seconds after data starts.
            let delay = UserDefaults.standard.double(forKey: "debugMarkAfter")
            guard delay > 0 else { return }
            while stream.phase != .live {
                try? await Task.sleep(for: .milliseconds(100))
            }
            try? await Task.sleep(for: .seconds(delay))
            events.mark(stream: stream, tuning: tuning)
        }
        #endif
    }

    private struct Connection: Equatable {
        let host: String
        let isConnected: Bool
    }

    /// Each time a device starts answering: remember it, then compare its software with GitHub,
    /// and again every so often in case something is pushed while the app stays open.
    private func followConnection() async {
        let host = stream.host
        software.select(host: host)
        guard stream.isConnected else { return }
        let identity = await software.identify(host: host)
        guard !Task.isCancelled else { return }
        history.record(address: host, ssid: identity?.ssid)
        while !Task.isCancelled {
            await software.check()
            try? await Task.sleep(for: .seconds(15 * 60))
        }
    }

    private var eventBar: some View {
        EventBar(events: events, stream: stream, tuning: tuning)
    }
}
