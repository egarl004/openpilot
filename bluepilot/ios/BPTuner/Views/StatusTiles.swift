import SwiftUI

/// Three at-a-glance states from the car: hands on the wheel, self-driving, and bump hold.
struct StatusTiles: View {
    let status: DriveStatus
    /// Whether bump hold is switched on in the device's settings, if known.
    let bumpHoldEnabled: Bool?
    /// The device is streaming, but its software is too old to report these.
    let needsDeviceUpdate: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 8) {
                StatusTile(title: "Hands", state: hands)
                StatusTile(title: "Self-driving", state: selfDriving)
                StatusTile(title: "Bump hold", state: bump)
            }
            if needsDeviceUpdate {
                Text("Update the comma 3X's software to see hands and self-driving here.")
                    .font(.footnote)
                    .foregroundStyle(.secondary)
                    .padding(.horizontal, 4)
            }
        }
    }

    private var hands: StatusTile.State {
        switch status.handsOnWheel {
        case nil: .unknown(symbol: "hand.raised")
        case true?: .init(text: "On wheel", symbol: "hand.raised.fill", tint: .blue, emphasis: .tinted)
        case false?: .init(text: "Off", symbol: "hand.raised", tint: .secondary, emphasis: .plain)
        }
    }

    private var selfDriving: StatusTile.State {
        guard let steering = status.steeringActive, let speed = status.speedActive else {
            return .unknown(symbol: "steeringwheel")
        }
        switch (steering, speed) {
        case (true, true): return .init(text: "Steer + speed", symbol: "steeringwheel", tint: .green, emphasis: .tinted)
        case (true, false): return .init(text: "Steering", symbol: "steeringwheel", tint: .green, emphasis: .tinted)
        case (false, true): return .init(text: "Speed", symbol: "gauge.with.needle", tint: .green, emphasis: .tinted)
        case (false, false): return .init(text: "Off", symbol: "steeringwheel", tint: .secondary, emphasis: .plain)
        }
    }

    private var bump: StatusTile.State {
        switch status.bump {
        case .holding:
            return .init(text: "Holding", symbol: "lock.fill", tint: .joltSeries, emphasis: .filled)
        case .detected:
            return .init(text: "Bump", symbol: "bolt.fill", tint: .joltSeries, emphasis: .tinted)
        case .quiet:
            switch bumpHoldEnabled {
            case true?: return .init(text: "Armed", symbol: "waveform.path", tint: .secondary, emphasis: .plain)
            case false?: return .init(text: "Off", symbol: "waveform.path", tint: .secondary, emphasis: .plain)
            case nil: return .unknown(symbol: "waveform.path")
            }
        }
    }
}

private struct StatusTile: View {
    enum Emphasis {
        case plain, tinted, filled
    }

    struct State {
        var text: String
        var symbol: String
        var tint: Color
        var emphasis: Emphasis

        static func unknown(symbol: String) -> State {
            State(text: "–", symbol: symbol, tint: .secondary, emphasis: .plain)
        }
    }

    let title: String
    let state: State

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 5) {
                Image(systemName: state.symbol)
                    .font(.footnote.weight(.semibold))
                    .foregroundStyle(state.emphasis == .filled ? AnyShapeStyle(.white) : AnyShapeStyle(state.tint))
                    .frame(width: 18)
                Text(title)
                    .font(.caption)
                    .foregroundStyle(state.emphasis == .filled ? AnyShapeStyle(.white.opacity(0.85)) : AnyShapeStyle(.secondary))
                    .lineLimit(1)
                    .minimumScaleFactor(0.8)
            }
            Text(state.text)
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(state.emphasis == .filled ? AnyShapeStyle(.white) : AnyShapeStyle(.primary))
                .lineLimit(1)
                .minimumScaleFactor(0.75)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, 10)
        .padding(.vertical, 8)
        .background(background, in: RoundedRectangle(cornerRadius: 10))
        .animation(.easeOut(duration: 0.15), value: state.text)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(title)
        .accessibilityValue(state.text == "–" ? "no data" : state.text)
    }

    private var background: Color {
        switch state.emphasis {
        case .plain: Color(.secondarySystemGroupedBackground)
        case .tinted: state.tint.opacity(0.18)
        case .filled: state.tint
        }
    }
}
