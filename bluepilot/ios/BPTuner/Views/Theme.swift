import SwiftUI
import UIKit

extension Color {
    fileprivate init(light: UInt32, dark: UInt32) {
        self.init(uiColor: UIColor { traits in
            let hex = traits.userInterfaceStyle == .dark ? dark : light
            return UIColor(red: CGFloat((hex >> 16) & 0xFF) / 255,
                           green: CGFloat((hex >> 8) & 0xFF) / 255,
                           blue: CGFloat(hex & 0xFF) / 255,
                           alpha: 1)
        })
    }

    /// Surface the graph is drawn on. The trace colors below were chosen against these two values.
    static let chartSurface = Color(light: 0xFCFCFB, dark: 0x1A1A19)
    static let chartGrid = Color(light: 0xE4E3DF, dark: 0x33332F)
    static let chartZeroLine = Color(light: 0xB9B8B1, dark: 0x5C5B55)
    /// The bump detector's signal. Only ever drawn alone, so it needs no separation from X/Y/Z.
    static let joltSeries = Color(light: 0x6250D6, dark: 0x9085E9)
}

extension Axis {
    /// Fixed per axis, so a trace keeps its color no matter which others are hidden.
    /// Blue / orange / aqua stay distinguishable under the common color-vision deficiencies.
    var color: Color {
        switch self {
        case .x: Color(light: 0x2A78D6, dark: 0x3987E5)
        case .y: Color(light: 0xEB6834, dark: 0xD95926)
        case .z: Color(light: 0x1BAF7A, dark: 0x199E70)
        }
    }
}
