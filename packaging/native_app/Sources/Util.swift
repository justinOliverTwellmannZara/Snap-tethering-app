// CameraTether native front end -- small helpers shared by everything.
// Platform-neutral (also compiled on Linux for the protocol tests).
// Written for Swift 4.1: no Swift 4.2+ APIs (firstIndex, toggle,
// CaseIterable, removeAll(where:), allSatisfy, Result...).

import Foundation

typealias JSONDict = [String: Any]

/// Reading values out of decoded JSON without caring whether the decoder gave
/// NSNumber, Int, Double or Bool.
enum J {
    static func str(_ v: Any?) -> String? {
        if let s = v as? String { return s }
        if let n = v as? NSNumber { return n.stringValue }
        return nil
    }
    static func num(_ v: Any?) -> Double? {
        if let d = v as? Double { return d }
        if let i = v as? Int { return Double(i) }
        if let n = v as? NSNumber { return n.doubleValue }
        if let s = v as? String { return Double(s) }
        return nil
    }
    static func int(_ v: Any?) -> Int? {
        if let i = v as? Int { return i }
        if let d = v as? Double { return Int(d) }
        if let n = v as? NSNumber { return n.intValue }
        if let s = v as? String { return Int(s) }
        return nil
    }
    static func bool(_ v: Any?) -> Bool {
        if let b = v as? Bool { return b }
        if let n = v as? NSNumber { return n.boolValue }
        if let i = v as? Int { return i != 0 }
        return false
    }
    static func dict(_ v: Any?) -> JSONDict? { return v as? JSONDict }
    static func arr(_ v: Any?) -> [Any]? { return v as? [Any] }
    static func strings(_ v: Any?) -> [String] {
        guard let a = v as? [Any] else { return [] }
        var out: [String] = []
        for x in a { if let s = str(x) { out.append(s) } }
        return out
    }

    static func encode(_ obj: JSONDict) -> String? {
        guard JSONSerialization.isValidJSONObject(obj),
              let data = try? JSONSerialization.data(withJSONObject: obj, options: []) else { return nil }
        return String(data: data, encoding: .utf8)
    }
    static func decode(_ text: String) -> JSONDict? {
        guard let data = text.data(using: .utf8),
              let obj = try? JSONSerialization.jsonObject(with: data, options: []) else { return nil }
        return obj as? JSONDict
    }
}

/// A cancellable one-shot delay on the main queue (setTimeout / clearTimeout).
final class Delay {
    private var item: DispatchWorkItem?
    var isPending: Bool { return item != nil }

    func schedule(_ seconds: Double, _ block: @escaping () -> Void) {
        cancel()
        var me: DispatchWorkItem? = nil
        let w = DispatchWorkItem { [weak self] in
            if let s = self, s.item === me { s.item = nil }
            block()
        }
        me = w
        item = w
        DispatchQueue.main.asyncAfter(deadline: .now() + seconds, execute: w)
    }

    func cancel() {
        item?.cancel()
        item = nil
    }
}

func now() -> Double { return Date().timeIntervalSince1970 }

/// Monotonic-ish seconds for UI timing (frame rates, flashes).
func uptime() -> Double { return ProcessInfo.processInfo.systemUptime }

func plural(_ n: Int, _ word: String) -> String { return n == 1 ? word : word + "s" }

func fmtS(_ x: Double) -> String { return String(format: "%.2f s", x) }

func clamp<T: Comparable>(_ v: T, _ lo: T, _ hi: T) -> T { return min(hi, max(lo, v)) }

// MARK: - shutter speeds as the camera shows them

/// The camera reports shutter speeds as decimal seconds ("0.0040s",
/// "0.0125s", "2.5000s") -- these are shown the way the camera shows them
/// (1/250, 1/80, 2.5"). DISPLAY ONLY: the raw value is what goes back.
enum Shutter {
    static let extended: [Double] = [60, 90, 120, 180, 240, 300, 480, 600, 720, 900]   // Z bodies
    /// 1/3-stop series (the cameras' default), in seconds, fastest first.
    static let thirds: [Double] = ([8000, 6400, 5000, 4000, 3200, 2500, 2000, 1600, 1250, 1000, 800, 640, 500, 400,
                                    320, 250, 200, 160, 125, 100, 80, 60, 50, 40, 30, 25, 20, 15, 13, 10, 8, 6, 5, 4,
                                    3, 2.5, 2, 1.6, 1.3].map { 1 / $0 } +
                                   [1, 1.3, 1.6, 2, 2.5, 3, 4, 5, 6, 8, 10, 13, 15, 20, 25, 30] + extended).sorted()
    /// 1/2-stop series (custom setting b2 on Nikons).
    static let halves: [Double] = ([8000, 6000, 4000, 3000, 2000, 1500, 1000, 750, 500, 350, 250, 180, 125, 90, 60,
                                    45, 30, 20, 15, 10, 8, 6, 4, 3, 2, 1.5].map { 1 / $0 } +
                                   [1, 1.5, 2, 3, 4, 6, 8, 10, 15, 20, 30] + extended).sorted()

    /// "0.0040s" / "1/250" / "30" / "2.5\"" -> seconds; nil for "Bulb", "Time", "x 250"...
    static func parse(_ raw: String) -> Double? {
        var t = raw.trimmingCharacters(in: .whitespaces)
        if t.hasSuffix("s") || t.hasSuffix("\"") { t.removeLast() }
        t = t.trimmingCharacters(in: .whitespaces)
        if let slash = t.index(of: "/") {
            guard let n = Double(String(t[..<slash])), let d = Double(String(t[t.index(after: slash)...])),
                  n > 0, d > 0 else { return nil }
            return n / d
        }
        guard let v = Double(t), v > 0 else { return nil }
        return v
    }

    /// Nearest speed in a series and how far off it is (log ratio).
    static func nearest(_ v: Double, in series: [Double]) -> (Int, Double) {
        var best = 0
        var bestErr = Double.infinity
        for (i, t) in series.enumerated() {
            let err = abs(log(v / t))
            if err < bestErr { bestErr = err; best = i }
        }
        return (best, bestErr)
    }

    static func text(_ v: Double) -> String {
        func num(_ x: Double) -> String {
            let r = (x * 10).rounded() / 10
            return r == r.rounded() ? String(Int(r)) : String(format: "%.1f", r)
        }
        if v < 0.95 { return "1/" + num(1 / v) }
        return num(v) + "\""
    }

    /// One value on its own.
    static func label(_ raw: String) -> String {
        guard let v = parse(raw) else { return raw }
        let a = nearest(v, in: thirds), b = nearest(v, in: halves)
        let best = a.1 <= b.1 ? (thirds[a.0], a.1) : (halves[b.0], b.1)
        return best.1 < 0.12 ? text(best.0) : text(v)
    }

    /// A whole list of choices. The camera prints 4 decimals, so its fastest
    /// speeds are blurred (1/6400 and 1/5000 both "0.0002s"): those take their
    /// place in the series from their position in the list instead.
    static func labels(_ choices: [String]) -> [String] {
        let vals = choices.map { parse($0) }
        let reliable: (Double) -> Bool = { $0 >= 0.001 }
        // which series is this camera using?
        var errT = 0.0, errH = 0.0
        for v in vals.compactMap({ $0 }) where reliable(v) {
            errT += nearest(v, in: thirds).1
            errH += nearest(v, in: halves).1
        }
        let series = errH < errT * 0.8 ? halves : thirds
        var idx = [Int?](repeating: nil, count: vals.count)
        for (i, v) in vals.enumerated() {
            guard let v = v, reliable(v) else { continue }
            let (k, err) = nearest(v, in: series)
            if err < 0.12 { idx[i] = k }
        }
        // list direction: slow-to-fast or fast-to-slow
        let nums = vals.compactMap { $0 }
        let ascending = nums.count < 2 || nums.first! <= nums.last!
        for i in 0..<vals.count where idx[i] == nil && vals[i] != nil {
            // step from the nearest positioned neighbour along the list
            var best: (Int, Int)? = nil       // (distance, neighbour index)
            for j in 0..<vals.count where idx[j] != nil {
                let dist = abs(j - i)
                if best == nil || dist < best!.0 { best = (dist, j) }
            }
            guard let (_, j) = best, let kj = idx[j] else { continue }
            let k = kj + (i - j) * (ascending ? 1 : -1)
            if k >= 0 && k < series.count { idx[i] = k }
        }
        var out: [String] = []
        for i in 0..<choices.count {
            if let k = idx[i] { out.append(text(series[k])) }
            else if let v = vals[i] { out.append(text(v)) }
            else { out.append(choices[i]) }
        }
        return out
    }
}

func isShutterSetting(_ name: String) -> Bool {
    return name.hasPrefix("shutterspeed") || name == "exptime" || name == "exposuretime"
}

func formatShutterSpeedLabel(_ raw: String) -> String { return Shutter.label(raw) }
