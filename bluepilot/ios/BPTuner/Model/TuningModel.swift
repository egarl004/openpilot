import Foundation

/// A tuning control's value as the portal sends it: JSON `true`/`false` or a number.
enum TuningValue: Equatable, Sendable, Codable {
    case bool(Bool)
    case number(Double)

    init(from decoder: Decoder) throws {
        let container = try decoder.singleValueContainer()
        if let flag = try? container.decode(Bool.self) {
            self = .bool(flag)
        } else {
            self = .number(try container.decode(Double.self))
        }
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        switch self {
        case .bool(let flag): try container.encode(flag)
        case .number(let number): try container.encode(number)
        }
    }

    var boolValue: Bool {
        if case .bool(let flag) = self { return flag }
        return false
    }

    var doubleValue: Double {
        if case .number(let number) = self { return number }
        return 0
    }
}

/// One control from `GET /api/tuning` (see bluepilot/backend/params/tuning.py).
struct TuningItem: Decodable, Identifiable, Equatable, Sendable {
    enum Kind: String, Decodable, Sendable {
        case bool, int, float, choice
    }

    let key: String
    let title: String
    let detail: String
    let type: Kind
    let min: Double?
    let max: Double?
    let step: Double?
    let unit: String?
    let options: [String]?
    let enabledWhen: [String: TuningValue]
    var value: TuningValue

    var id: String { key }

    /// Digits after the decimal point worth showing for this control's step size.
    var decimals: Int {
        guard type == .float, let step else { return 0 }
        return step < 0.1 ? 2 : 1
    }

    func formatted(_ number: Double) -> String {
        let text = number.formatted(.number.precision(.fractionLength(decimals)))
        guard let unit, !unit.isEmpty else { return text }
        return "\(text) \(unit)"
    }
}

struct TuningSection: Decodable, Identifiable, Equatable, Sendable {
    let id: String
    let title: String
    let footer: String?
    let enabledWhen: [String: TuningValue]
    var items: [TuningItem]
}

struct TuningResponse: Decodable {
    static let supportedVersion = 1

    let version: Int
    let sections: [TuningSection]
}

struct TuningSetResponse: Decodable {
    let success: Bool
    let value: TuningValue?
    let error: String?
}
