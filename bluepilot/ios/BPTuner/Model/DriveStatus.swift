import Foundation

/// What the status tiles show, boiled down from the live stream.
///
/// Each of these uses the car software's own definition, so a tile lights for exactly the
/// condition the driving code acts on.
struct DriveStatus: Equatable, Sendable {
    enum Bump: Equatable, Sendable {
        case quiet
        /// A jolt crossed the Sensitivity line, but the car is not holding the steering inputs.
        case detected
        /// The car controller is running on the steering inputs from just before a bump.
        case holding
    }

    /// The driver-torque flag (`carState.steeringPressed`), the same one that blocks bump hold.
    /// nil when the device isn't reporting it: older software, or the car is off.
    var handsOnWheel: Bool?
    /// `carControl.latActive` and `longActive`: the system is steering / controlling speed.
    var steeringActive: Bool?
    var speedActive: Bool?
    var bump: Bump = .quiet
    /// Whether the device reports bump hold at all. Without it only `.detected` can show.
    var reportsBumpHold = false

    var selfDriving: Bool? {
        guard let steeringActive, let speedActive else { return nil }
        return steeringActive || speedActive
    }
}
