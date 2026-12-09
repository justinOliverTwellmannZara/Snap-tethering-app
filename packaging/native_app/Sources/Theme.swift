// Look of the app: palette, accent, font and type size, chosen in Settings
// (Cmd-,) and remembered. Default: dark grey, white text, dull blue accents.

import AppKit

extension NSColor {
    convenience init(hex: String) {
        var s = hex.trimmingCharacters(in: .whitespacesAndNewlines)
        if s.hasPrefix("#") { s.removeFirst() }
        var v: UInt64 = 0
        _ = Scanner(string: s).scanHexInt64(&v)
        let r = CGFloat((v >> 16) & 0xFF) / 255
        let g = CGFloat((v >> 8) & 0xFF) / 255
        let b = CGFloat(v & 0xFF) / 255
        self.init(srgbRed: r, green: g, blue: b, alpha: 1)
    }

    var hexString: String {
        guard let c = usingColorSpace(NSColorSpace.sRGB) else { return "#808080" }
        let r = Int((c.redComponent * 255).rounded())
        let g = Int((c.greenComponent * 255).rounded())
        let b = Int((c.blueComponent * 255).rounded())
        return String(format: "#%02X%02X%02X", clamp(r, 0, 255), clamp(g, 0, 255), clamp(b, 0, 255))
    }

    var luminance: CGFloat {
        guard let c = usingColorSpace(NSColorSpace.sRGB) else { return 0.5 }
        return 0.2126 * c.redComponent + 0.7152 * c.greenComponent + 0.0722 * c.blueComponent
    }
}

struct Palette {
    var name: String
    var background: String   // window / panel background
    var panel: String        // bars and panels over the photo
    var text: String
    var dimText: String
    var accent: String
    var border: String
    var stage: String        // behind the photo

    static let graphite = Palette(name: "Graphite (default)", background: "#2B2C2F", panel: "#313236",
                                  text: "#F4F4F5", dimText: "#A3A5AB", accent: "#7F9CBD",
                                  border: "#4A4C52", stage: "#1C1D1F")
    static let charcoal = Palette(name: "Charcoal", background: "#1E1E1F", panel: "#242426",
                                  text: "#FFFFFF", dimText: "#9A9A9E", accent: "#6E8FB3",
                                  border: "#3C3C40", stage: "#000000")
    static let slate = Palette(name: "Slate", background: "#2A3038", panel: "#303741",
                               text: "#EEF2F6", dimText: "#9AA6B4", accent: "#86A6C6",
                               border: "#46505D", stage: "#171B20")
    static let studioGrey = Palette(name: "Studio Grey (18%)", background: "#6B6B6B", panel: "#747474",
                                    text: "#FFFFFF", dimText: "#E0E0E0", accent: "#B9CFE6",
                                    border: "#8C8C8C", stage: "#767676")
    static let light = Palette(name: "Light", background: "#ECECEE", panel: "#F4F4F6",
                               text: "#1D1D1F", dimText: "#62656B", accent: "#4F6F94",
                               border: "#C4C6CC", stage: "#D8D8DA")
    static let presets: [Palette] = [graphite, charcoal, slate, studioGrey, light]
}

final class Theme {
    static let shared = Theme()
    static let changed = Notification.Name(rawValue: "CameraTetherThemeChanged")

    static let defaultFontSize: CGFloat = 12
    static let minFontSize: CGFloat = 10
    static let maxFontSize: CGFloat = 18

    private(set) var palette = Palette.graphite
    private(set) var presetName = Palette.graphite.name
    private(set) var fontFamily = ""          // "" = the Mac's system font
    private(set) var fontSize: CGFloat = Theme.defaultFontSize
    private(set) var toolbarLabels = true

    // fixed meanings, not themed
    let ready = NSColor(hex: "#3FCF6A")
    let error = NSColor(hex: "#FF5A55")
    let live = NSColor(hex: "#FF4D4D")
    let star = NSColor(hex: "#E0B400")
    let warn = NSColor(hex: "#E0B400")
    let afBox = NSColor(srgbRed: 1, green: 0.25, blue: 0.25, alpha: 0.95)

    var bg: NSColor { return NSColor(hex: palette.background) }
    var panel: NSColor { return NSColor(hex: palette.panel) }
    var text: NSColor { return NSColor(hex: palette.text) }
    var dim: NSColor { return NSColor(hex: palette.dimText) }
    var accent: NSColor { return NSColor(hex: palette.accent) }
    var border: NSColor { return NSColor(hex: palette.border) }
    var stage: NSColor { return NSColor(hex: palette.stage) }
    var isDark: Bool { return bg.luminance < 0.5 }

    /// Dark Aqua where the running macOS has it (10.14+); Vibrant Dark on 10.13.
    var appearance: NSAppearance? {
        if !isDark { return NSAppearance(named: NSAppearance.Name.aqua) }
        if let a = NSAppearance(named: NSAppearance.Name(rawValue: "NSAppearanceNameDarkAqua")) { return a }
        return NSAppearance(named: NSAppearance.Name.vibrantDark)
    }

    private init() { load() }

    func font(_ delta: CGFloat = 0, bold: Bool = false) -> NSFont {
        let size = max(8, fontSize + delta)
        if !fontFamily.isEmpty, let f = NSFont(name: fontFamily, size: size) {
            return bold ? NSFontManager.shared.convert(f, toHaveTrait: .boldFontMask) : f
        }
        if !fontFamily.isEmpty,
           let f = NSFontManager.shared.font(withFamily: fontFamily, traits: bold ? .boldFontMask : [],
                                             weight: bold ? 9 : 5, size: size) {
            return f
        }
        return NSFont.systemFont(ofSize: size, weight: bold ? NSFont.Weight.semibold : NSFont.Weight.regular)
    }

    func monoDigits(_ delta: CGFloat = 0) -> NSFont {
        if fontFamily.isEmpty { return NSFont.monospacedDigitSystemFont(ofSize: max(8, fontSize + delta), weight: NSFont.Weight.regular) }
        return font(delta)
    }

    // MARK: changes (from the Settings window)

    func apply(preset p: Palette) {
        palette = p
        presetName = p.name
        commit()
    }

    func setColor(_ key: String, _ c: NSColor) {
        let h = c.hexString
        switch key {
        case "background": palette.background = h
        case "panel": palette.panel = h
        case "text": palette.text = h
        case "dimText": palette.dimText = h
        case "accent": palette.accent = h
        case "border": palette.border = h
        case "stage": palette.stage = h
        default: return
        }
        presetName = "Custom"
        palette.name = "Custom"
        commit()
    }

    func color(_ key: String) -> NSColor {
        switch key {
        case "background": return bg
        case "panel": return panel
        case "text": return text
        case "dimText": return dim
        case "accent": return accent
        case "border": return border
        case "stage": return stage
        default: return text
        }
    }

    func setFontFamily(_ f: String) { fontFamily = f; commit() }
    func setFontSize(_ s: CGFloat) { fontSize = clamp(s.rounded(), Theme.minFontSize, Theme.maxFontSize); commit() }
    func setToolbarLabels(_ on: Bool) { toolbarLabels = on; commit() }

    func resetToDefaults() {
        palette = Palette.graphite
        presetName = Palette.graphite.name
        fontFamily = ""
        fontSize = Theme.defaultFontSize
        toolbarLabels = true
        commit()
    }

    private func commit() {
        save()
        NotificationCenter.default.post(name: Theme.changed, object: self)
    }

    // MARK: persistence

    private let key = "theme.v1"

    private func save() {
        let d: [String: Any] = [
            "preset": presetName, "background": palette.background, "panel": palette.panel,
            "text": palette.text, "dimText": palette.dimText, "accent": palette.accent,
            "border": palette.border, "stage": palette.stage, "fontFamily": fontFamily,
            "fontSize": Double(fontSize), "toolbarLabels": toolbarLabels,
        ]
        UserDefaults.standard.set(d, forKey: key)
    }

    private func load() {
        guard let d = UserDefaults.standard.dictionary(forKey: key) else { return }
        func h(_ k: String, _ def: String) -> String {
            if let s = d[k] as? String, s.hasPrefix("#"), s.count == 7 { return s }
            return def
        }
        let g = Palette.graphite
        presetName = (d["preset"] as? String) ?? g.name
        palette = Palette(name: presetName, background: h("background", g.background), panel: h("panel", g.panel),
                          text: h("text", g.text), dimText: h("dimText", g.dimText), accent: h("accent", g.accent),
                          border: h("border", g.border), stage: h("stage", g.stage))
        fontFamily = (d["fontFamily"] as? String) ?? ""
        if let s = J.num(d["fontSize"]) { fontSize = clamp(CGFloat(s), Theme.minFontSize, Theme.maxFontSize) }
        if d["toolbarLabels"] != nil { toolbarLabels = J.bool(d["toolbarLabels"]) }
    }
}

/// Every themed view adopts this; `applyTheme()` is called on change.
protocol Themed: class {
    func applyTheme()
}

extension NSTextField {
    /// A plain one-line label in the theme's colours.
    static func themedLabel(_ text: String = "", dim: Bool = true, delta: CGFloat = 0, bold: Bool = false) -> NSTextField {
        let f = NSTextField(labelWithString: text)
        f.isBezeled = false
        f.drawsBackground = false
        f.isEditable = false
        f.isSelectable = false
        f.lineBreakMode = .byTruncatingTail
        f.cell?.truncatesLastVisibleLine = true
        f.usesSingleLineMode = true
        f.textColor = dim ? Theme.shared.dim : Theme.shared.text
        f.font = Theme.shared.font(delta, bold: bold)
        return f
    }
}
