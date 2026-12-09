// Settings (5.6): GENERAL, WIRELESS, TIMELAPSE and KEYS tabs (APPEARANCE is
// SettingsWindow.swift). Window-side choices are kept in Prefs; the engine's
// own (session folder, names, ratings, timing...) go through settings_get /
// settings_set and come back as a "settings" event.

import AppKit

enum SnapEvents {
    static let engine = Notification.Name(rawValue: "SnapEngineEvent")
    static let forSettings: Set<String> = ["settings", "wl_state", "tl_prefs"]
}

// MARK: - keys

enum KeyMap {
    struct Action {
        let id: String
        let title: String
        let code: UInt16       // Snap's own key
    }
    static let actions: [Action] = [
        Action(id: "shoot", title: "Shoot", code: 49),
        Action(id: "prev", title: "Previous shot", code: 123),
        Action(id: "next", title: "Next shot", code: 124),
        Action(id: "star1", title: "1 star", code: 18),
        Action(id: "star2", title: "2 stars", code: 19),
        Action(id: "star3", title: "3 stars", code: 20),
        Action(id: "star4", title: "4 stars", code: 21),
        Action(id: "star0", title: "Clear stars", code: 29),
        Action(id: "focus", title: "Focus check", code: 8),
        Action(id: "raw", title: "RAW view", code: 15),
        Action(id: "overlay", title: "Overlay", code: 31),
        Action(id: "liveview", title: "Live view", code: 37),
        Action(id: "bracket", title: "Bracket on / off", code: 11),
        Action(id: "reference", title: "Pin as reference", code: 35),
        Action(id: "timelapse", title: "TimeLapse Mode", code: 17),
        Action(id: "wireless", title: "Wireless Mode", code: 13),
        Action(id: "fullscreen", title: "Full screen", code: 3),
        Action(id: "lvaf", title: "Live view: autofocus", code: 0),
        Action(id: "lvgrid", title: "Live view: grid", code: 5),
        Action(id: "lvzoom", title: "Live view: zoom (shift = out)", code: 6),
    ]

    static var custom: [String: Int] {
        get { return (UserDefaults.standard.dictionary(forKey: "prefs.keys") as? [String: Int]) ?? [:] }
        set { UserDefaults.standard.set(newValue, forKey: "prefs.keys") }
    }

    static func code(for a: Action) -> UInt16 {
        if let c = custom[a.id] { return UInt16(c) }
        return a.code
    }

    /// The key pressed -> the key Snap's own code knows; nil = this key does nothing now.
    static func translate(_ pressed: UInt16) -> UInt16? {
        let c = custom
        if c.isEmpty { return pressed }
        for a in actions where c[a.id].map({ UInt16($0) }) == pressed { return a.code }
        if let a = actions.first(where: { $0.code == pressed }), let moved = c[a.id], UInt16(moved) != pressed {
            return nil
        }
        return pressed
    }

    /// Which action uses this key now (to refuse doubles).
    static func action(using key: UInt16) -> Action? {
        return actions.first { code(for: $0) == key }
    }

    static let names: [UInt16: String] = [
        0: "A", 1: "S", 2: "D", 3: "F", 4: "H", 5: "G", 6: "Z", 7: "X", 8: "C", 9: "V", 11: "B", 12: "Q", 13: "W",
        14: "E", 15: "R", 16: "Y", 17: "T", 18: "1", 19: "2", 20: "3", 21: "4", 22: "6", 23: "5", 24: "=", 25: "9",
        26: "7", 27: "-", 28: "8", 29: "0", 30: "]", 31: "O", 32: "U", 33: "[", 34: "I", 35: "P", 37: "L", 38: "J",
        39: "'", 40: "K", 41: ";", 42: "\\", 43: ",", 44: "/", 45: "N", 46: "M", 47: ".", 48: "Tab", 49: "Space",
        50: "`", 123: "←", 124: "→", 125: "↓", 126: "↑",
    ]
    static func name(_ code: UInt16) -> String { return names[code] ?? "key \(code)" }
}

// MARK: - a simple form

final class SettingsForm: FlippedView {
    enum Row {
        case section(NSTextField)
        case field(NSTextField, [NSView], NSTextField?)
        case note(NSTextField)
        case wide(NSView, CGFloat)          // view, fixed height (0 = its own)
        case space(CGFloat)
    }
    private(set) var rows: [Row] = []
    var labelW: CGFloat = 230
    /// The width each control was made with (layout never stretches or keeps a squeezed size).
    private var wanted: [ObjectIdentifier: CGFloat] = [:]

    /// Keep this view at a fixed width in its row (e.g. a column of key names).
    func fixWidth(_ v: NSView, _ w: CGFloat) { wanted[ObjectIdentifier(v)] = w }

    @discardableResult
    func section(_ title: String) -> NSTextField {
        let l = NSTextField.themedLabel(title.uppercased(), dim: true, delta: -1.5, bold: true)
        addSubview(l)
        rows.append(.section(l))
        return l
    }

    @discardableResult
    func field(_ title: String, _ controls: [NSView], note: String? = nil) -> NSTextField? {
        let l = NSTextField.themedLabel(title, dim: false, delta: -0.5)
        addSubview(l)
        for c in controls {
            addSubview(c)
            let editableText = (c as? NSTextField)?.isEditable ?? false
            if (editableText || c is NSPopUpButton) && wanted[ObjectIdentifier(c)] == nil && c.frame.width > 0 {
                wanted[ObjectIdentifier(c)] = c.frame.width
            }
        }
        var n: NSTextField?
        if let note = note {
            n = TL.wrapping(note, dim: true, delta: -2)
            addSubview(n!)
        }
        rows.append(.field(l, controls, n))
        return n
    }

    @discardableResult
    func note(_ text: String) -> NSTextField {
        let n = TL.wrapping(text, dim: true, delta: -2)
        addSubview(n)
        rows.append(.note(n))
        return n
    }

    func wide(_ v: NSView, height: CGFloat = 0) {
        addSubview(v)
        rows.append(.wide(v, height))
    }

    func space(_ h: CGFloat) { rows.append(.space(h)) }

    /// Lays the rows out at this width; returns the height used.
    @discardableResult
    func layoutRows(width W: CGFloat) -> CGFloat {
        let t = Theme.shared
        let rowH = max(24, textSize("Ag", t.font(-0.5)).height + 8)
        var y: CGFloat = 16
        let x0: CGFloat = 24
        let cx = x0 + labelW
        for r in rows {
            switch r {
            case .section(let l):
                y += 8
                l.font = t.font(-1.5, bold: true)
                l.textColor = t.dim
                l.sizeToFit()
                l.frame = NSRect(x: x0, y: y, width: W - 2 * x0, height: l.frame.height)
                y += l.frame.height + 8
            case .field(let l, let cs, let n):
                l.font = t.font(-0.5)
                l.textColor = t.text
                l.sizeToFit()
                l.frame = NSRect(x: x0 + 8, y: y + (rowH - l.frame.height) / 2, width: labelW - 14, height: l.frame.height)
                var x = cx
                var h = rowH
                for c in cs {
                    if let tf = c as? NSTextField, !tf.isEditable {
                        tf.sizeToFit()
                        if tf.lineBreakMode == .byTruncatingMiddle {
                            tf.setFrameSize(NSSize(width: min(tf.frame.width, 230), height: tf.frame.height))
                        }
                    } else if !(c is NSTextField) && !(c is NSPopUpButton) {
                        c.setFrameSize(c.fittingSize.width > 0 && c.frame.width == 0 ? c.fittingSize : c.frame.size)
                    }
                    let ch = min(max(c.frame.height, 20), rowH + 2)
                    let want = wanted[ObjectIdentifier(c)] ?? (c.frame.width > 0 ? c.frame.width : 120)
                    let cw = max(20, min(want, W - x - x0))
                    c.frame = NSRect(x: x, y: y + (rowH - ch) / 2, width: cw, height: ch)
                    x += cw + 8
                    h = max(h, ch)
                }
                y += h + 4
                if let n = n {
                    let nh = TL.height(n, W - cx - x0)
                    n.frame = NSRect(x: cx, y: y - 2, width: W - cx - x0, height: nh)
                    y += nh + 4
                }
            case .note(let n):
                let nh = TL.height(n, W - 2 * x0 - 8)
                n.frame = NSRect(x: x0 + 8, y: y, width: W - 2 * x0 - 8, height: nh)
                y += nh + 6
            case .wide(let v, let fixed):
                let h = fixed > 0 ? fixed : v.frame.height
                v.frame = NSRect(x: x0 + 8, y: y, width: W - 2 * x0 - 8, height: h)
                y += h + 8
            case .space(let s):
                y += s
            }
        }
        return y + 16
    }
}

/// Little builders for form controls.
enum SF {
    static func popup(_ items: [(String, String)], width: CGFloat = 240, target: AnyObject?, action: Selector) -> NSPopUpButton {
        let p = NSPopUpButton(frame: NSRect(x: 0, y: 0, width: width, height: 24), pullsDown: false)
        for (k, title) in items {
            p.addItem(withTitle: title)
            p.lastItem?.representedObject = k
        }
        p.target = target
        p.action = action
        p.font = Theme.shared.font(-0.5)
        return p
    }

    static func select(_ p: NSPopUpButton, _ key: String) {
        if let i = p.itemArray.index(where: { ($0.representedObject as? String) == key }) { p.selectItem(at: i) }
    }

    static func key(_ p: NSPopUpButton) -> String { return (p.selectedItem?.representedObject as? String) ?? "" }

    static func text(_ value: String = "", placeholder: String = "", width: CGFloat, target: AnyObject?, action: Selector) -> NSTextField {
        let f = TL.field(value, placeholder: placeholder, width: width)
        f.target = target
        f.action = action
        return f
    }

    static func number(_ s: String) -> Double? {
        return Double(s.replacingOccurrences(of: ",", with: ".").trimmingCharacters(in: .whitespaces))
    }
}

/// A plain-text report to share: no file or folder names.
enum SnapReport {
    static func scrub(_ text: String) -> String {
        var t = text
        let rules: [(String, String)] = [
            ("(?m)(/Users|/Volumes|/private|/var|/tmp)(/[^/\\n'\"]+)*/[^/\\n'\"(),;\\]]*?"
                + "(?=\\s*[(),;'\"\\]]|\\s*$|\\s(?:and|in|to|from|for|->|=>|failed|ok)\\b)", "[path]"),
            ("~/[^\\s'\",)\\]]*", "[path]"),
            ("Snap (Session|TimeLapse) [0-9-]+ [0-9]{6}[^\\s'\",)\\]]*( - [^\\s'\",)\\]]+)?", "[folder name]"),
            ("[^\\s/\\\\'\"\\[\\]()]+\\.(?i:jpe?g|nef|nrw|cr2|cr3|arw|dng|tiff?|png|heic|mov|mp4|xmp)\\b", "[file name]"),
        ]
        for (pat, rep) in rules {
            if let re = try? NSRegularExpression(pattern: pat, options: []) {
                t = re.stringByReplacingMatches(in: t, options: [], range: NSRange(location: 0, length: (t as NSString).length),
                                                withTemplate: rep)
            }
        }
        return t
    }

    static func build(wireless: JSONDict?) -> String {
        let app = (Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String) ?? "?"
        var lines = ["SNAP REPORT " + DateFormatter.localizedString(from: Date(), dateStyle: .short, timeStyle: .medium),
                     "Snap \(app)", "macOS " + ProcessInfo.processInfo.operatingSystemVersionString]
        if let s = (NSApp.delegate as? AppDelegate)?.shooting {
            lines.append("Engine \(s.engineVersion)")
            lines.append("Camera: " + s.statusText.stringValue)
            lines.append("Modes: " + (s.tlOn ? "TimeLapse " : "") + (s.wlOn ? "Wireless" : "") + (s.tlOn || s.wlOn ? "" : "none"))
        }
        if let w = wireless {
            lines.append("Wireless: \(J.str(w["state"]) ?? "?"), \(J.str(w["kind"]) ?? "") via \(J.str(w["transport"]) ?? "?"), "
                + "received \(J.int(w["received"]) ?? 0), failed \(J.int(w["failed"]) ?? 0), on device \(J.int(w["onDevice"]) ?? 0)")
            lines.append("Wireless message: " + (J.str(w["message"]) ?? ""))
            for l in J.strings(w["log"]) { lines.append("  device: " + l) }
        }
        lines.append("--- log (last part) ---")
        if let svc = (NSApp.delegate as? AppDelegate)?.service {
            for l in svc.readLogTail(9000).components(separatedBy: "\n").suffix(80) { lines.append(l) }
        }
        return scrub(lines.joined(separator: "\n"))
    }
}

// MARK: - GENERAL

final class GeneralSettingsTab: FlippedView {
    private let form = SettingsForm()
    private var engine: JSONDict = [:]
    private var defaults: JSONDict = [:]
    private var example = ""

    private let baseLabel = NSTextField.themedLabel("", dim: false, delta: -0.5)
    private let chooseBtn = ThemedButton("Choose…", style: .mini)
    private let desktopBtn = ThemedButton("Desktop", style: .mini)
    private lazy var patternField = SF.text(placeholder: "Snap Session {date} {time}", width: 260, target: self, action: #selector(engineField(_:)))
    private lazy var jobField = SF.text(placeholder: "(none)", width: 200, target: self, action: #selector(engineField(_:)))
    private lazy var memField = SF.text(placeholder: "CT", width: 70, target: self, action: #selector(engineField(_:)))
    private lazy var prefixField = SF.text(placeholder: "(nothing)", width: 140, target: self, action: #selector(engineField(_:)))
    private lazy var saveToPop = SF.popup([("last", "As last time"), ("card", "CARD"), ("computer", "COMPUTER"), ("both", "BOTH")],
                                          width: 180, target: self, action: #selector(prefPopup(_:)))
    private lazy var rawViewPop = SF.popup([("last", "As last time"), ("off", "Off")], width: 180, target: self, action: #selector(prefPopup(_:)))
    private let autoShowCheck = ThemedCheck("Show each new shot as it arrives", on: true)
    private lazy var stripPop = SF.popup([("bottom", "Along the bottom"), ("right", "On the right")], width: 180,
                                         target: self, action: #selector(prefPopup(_:)))
    private lazy var lcdPop = SF.popup([("on", "On"), ("off", "Off")], width: 120, target: self, action: #selector(prefPopup(_:)))
    private lazy var holdField = SF.text(placeholder: "8", width: 60, target: self, action: #selector(engineField(_:)))
    private lazy var battField = SF.text(placeholder: "20", width: 60, target: self, action: #selector(prefField(_:)))
    private lazy var shotsField = SF.text(placeholder: "50", width: 60, target: self, action: #selector(prefField(_:)))
    private lazy var pctField = SF.text(placeholder: "5", width: 60, target: self, action: #selector(prefField(_:)))
    private lazy var ratingsPop = SF.popup([("both", "XMP sidecar + inside the file"), ("sidecar", "XMP sidecar only"),
                                            ("embedded", "Inside the file only")], width: 260, target: self, action: #selector(enginePopup(_:)))
    private let askQuitCheck = ThemedCheck("Ask before quitting", on: true)
    private let rawsOnQuitCheck = ThemedCheck("Copy the rated RAWs from the card when quitting", on: true)
    private let reopenCheck = ThemedCheck("Reopen TimeLapse / Wireless Mode if it was on", on: false)
    private lazy var logPop = SF.popup([("INFO", "Normal"), ("DEBUG", "Detailed (troubleshooting)"), ("WARNING", "Problems only")],
                                       width: 240, target: self, action: #selector(enginePopup(_:)))
    private let openLogBtn = ThemedButton("Open Log", style: .mini)
    private let reportBtn = ThemedButton("Copy Report", style: .mini, tip: "Plain text, no file or folder names")
    private let resetBtn = ThemedButton("Reset General to Defaults", icon: .refresh, style: .mini)
    private var exampleNote: NSTextField?
    private let unitPct = NSTextField.themedLabel("%", dim: true, delta: -0.5)
    private let unitSec = NSTextField.themedLabel("seconds", dim: true, delta: -0.5)
    private let unitShots = NSTextField.themedLabel("shots left, or", dim: true, delta: -0.5)
    private let unitPct2 = NSTextField.themedLabel("% free", dim: true, delta: -0.5)
    private let underscore = NSTextField.themedLabel("_0001.JPG", dim: true, delta: -0.5)

    override init(frame: NSRect) {
        super.init(frame: frame)
        addSubview(form)
        form.section("Saving")
        form.field("New sessions go in", [baseLabel, chooseBtn, desktopBtn])
        exampleNote = form.field("Session folder name", [patternField],
                                 note: "{date} {time} {job} are filled in. Next one: …")
        form.field("Job name ({job})", [jobField])
        form.field("Shots straight to the computer", [memField, underscore],
                   note: "SAVE TO COMPUTER names them PREFIX_0001.JPG; CARD / BOTH keep the camera's own names.")
        form.field("Put before every file name", [prefixField], note: "e.g. a job code: JOB makes JOB_DSC_0001.NEF. Not on timelapse frames.")
        form.field("SAVE TO when Snap opens", [saveToPop])
        form.field("RAW VIEW when Snap opens", [rawViewPop])
        form.section("Shooting & review")
        form.field("New shots", [autoShowCheck])
        form.field("Filmstrip", [stripPop])
        form.field("Review on the camera's screen", [lcdPop])
        form.field("Keep the camera's review for", [holdField, unitSec], note: "How long the camera may show a shot before Snap takes the link back.")
        form.field("Battery warning at", [battField, unitPct])
        form.field("Card warning at", [shotsField, unitShots, pctField, unitPct2])
        form.field("Stars are written", [ratingsPop], note: "Into the RAW (or the JPEG when there's no RAW here). Most photo apps read both.")
        form.section("Quitting & opening")
        form.field("", [askQuitCheck])
        form.field("", [rawsOnQuitCheck])
        form.field("", [reopenCheck])
        form.section("Log & report")
        form.field("Log detail", [logPop])
        form.field("", [openLogBtn, reportBtn], note: "Copy Report puts a plain-text summary and the end of the log on the clipboard, "
                   + "with file and folder names replaced by [file name] / [folder name].")
        form.space(10)
        form.field("", [resetBtn])
        baseLabel.lineBreakMode = .byTruncatingMiddle
        chooseBtn.onClick = { [weak self] in self?.chooseBase() }
        desktopBtn.onClick = { [weak self] in
            self?.sendEngine(["sessionBase": NSHomeDirectory() + "/Desktop"])
        }
        autoShowCheck.onChange = { on in
            Prefs.set("start.autoShow", on)
            if let s = (NSApp.delegate as? AppDelegate)?.shooting { s.autoShow = on; s.autoShowCheck.isOn = on }
        }
        askQuitCheck.onChange = { on in Prefs.set("quit.ask", on) }
        reopenCheck.onChange = { on in Prefs.set("start.reopenMode", on) }
        rawsOnQuitCheck.onChange = { [weak self] on in self?.sendEngine(["copyRawsOnQuit": on]) }
        openLogBtn.onClick = { (NSApp.delegate as? AppDelegate)?.service.showLog() }
        reportBtn.onClick = { [weak self] in self?.copyReport() }
        resetBtn.onClick = { [weak self] in self?.resetAll() }
        NotificationCenter.default.addObserver(self, selector: #selector(engineEvent(_:)), name: SnapEvents.engine, object: nil)
    }
    required init?(coder: NSCoder) { fatalError("not used") }

    private var ctl: ShootingController? { return (NSApp.delegate as? AppDelegate)?.shooting }

    func appear() {
        ctl?.send(["type": "settings_get"])
        refresh()
    }

    @objc private func engineEvent(_ n: Notification) {
        guard let e = n.userInfo?["event"] as? JSONDict, J.str(e["type"]) == "settings" else { return }
        engine = J.dict(e["settings"]) ?? [:]
        defaults = J.dict(e["defaults"]) ?? [:]
        example = J.str(e["sessionExample"]) ?? ""
        refresh()
    }

    private func sendEngine(_ change: JSONDict) {
        guard let c = ctl, c.conn.send(["type": "settings_set", "settings": change]) else {
            exampleNote?.stringValue = "Snap's engine isn't running, so this can't be changed right now."
            return
        }
    }

    private func refresh() {
        let editing = window?.firstResponder as? NSText
        func set(_ f: NSTextField, _ v: String) { if editing == nil || f.currentEditor() !== editing { f.stringValue = v } }
        baseLabel.stringValue = J.str(engine["sessionBase"]) ?? "Desktop"
        baseLabel.toolTip = baseLabel.stringValue
        set(patternField, J.str(engine["sessionPattern"]) ?? "")
        set(jobField, J.str(engine["jobName"]) ?? "")
        set(memField, J.str(engine["memoryPrefix"]) ?? "CT")
        set(prefixField, J.str(engine["filePrefix"]) ?? "")
        underscore.stringValue = "_0001.JPG"
        exampleNote?.stringValue = "{date} {time} {job} are filled in. Next one: " + (example.isEmpty ? "…" : example)
        SF.select(saveToPop, Prefs.str("start.saveTo") ?? "last")
        SF.select(rawViewPop, Prefs.str("start.rawView") ?? "last")
        autoShowCheck.isOn = Prefs.bool("start.autoShow", true)
        SF.select(stripPop, Prefs.str("stripSide") == "right" ? "right" : "bottom")
        SF.select(lcdPop, Prefs.bool("lcdReview", true) ? "on" : "off")
        set(holdField, TL.number(J.num(engine["lcdHoldSec"]) ?? 8))
        set(battField, "\(Prefs.int("warn.battery", 20))")
        set(shotsField, "\(Prefs.int("warn.cardShots", 50))")
        set(pctField, "\(Prefs.int("warn.cardPercent", 5))")
        SF.select(ratingsPop, J.str(engine["ratingsWrite"]) ?? "both")
        askQuitCheck.isOn = Prefs.bool("quit.ask", true)
        rawsOnQuitCheck.isOn = engine["copyRawsOnQuit"] == nil ? true : J.bool(engine["copyRawsOnQuit"])
        reopenCheck.isOn = Prefs.bool("start.reopenMode", false)
        SF.select(logPop, J.str(engine["logLevel"]) ?? "INFO")
        relayout()
    }

    func relayout() {
        let h = form.layoutRows(width: bounds.width)
        form.frame = NSRect(x: 0, y: 0, width: bounds.width, height: h)
        setFrameSize(NSSize(width: bounds.width, height: h))
    }

    func applyTheme() {
        let t = Theme.shared
        for f in [patternField, jobField, memField, prefixField, holdField, battField, shotsField, pctField] {
            f.font = t.font(-0.5)
            f.appearance = t.appearance
        }
        for p in [saveToPop, rawViewPop, stripPop, lcdPop, ratingsPop, logPop] { p.font = t.font(-0.5); p.appearance = t.appearance }
        for l in [unitPct, unitSec, unitShots, unitPct2, underscore] { l.font = t.font(-0.5); l.textColor = t.dim }
        baseLabel.font = t.font(-0.5)
        baseLabel.textColor = t.text
        baseLabel.setFrameSize(NSSize(width: 200, height: baseLabel.frame.height))
        for b in [chooseBtn, desktopBtn, openLogBtn, reportBtn, resetBtn] { b.sizeToFit() }
        for c in [autoShowCheck, askQuitCheck, rawsOnQuitCheck, reopenCheck] { c.sizeToFit() }
        refresh()
    }

    // MARK: actions

    @objc private func engineField(_ f: NSTextField) {
        let v = f.stringValue.trimmingCharacters(in: .whitespaces)
        switch f {
        case patternField: sendEngine(["sessionPattern": v])
        case jobField: sendEngine(["jobName": v])
        case memField: sendEngine(["memoryPrefix": v])
        case prefixField: sendEngine(["filePrefix": v])
        case holdField:
            if let n = SF.number(v) { sendEngine(["lcdHoldSec": n]) } else { refresh() }
        default: break
        }
    }

    @objc private func enginePopup(_ p: NSPopUpButton) {
        if p === ratingsPop { sendEngine(["ratingsWrite": SF.key(p)]) }
        if p === logPop { sendEngine(["logLevel": SF.key(p)]) }
    }

    @objc private func prefPopup(_ p: NSPopUpButton) {
        let k = SF.key(p)
        switch p {
        case saveToPop: Prefs.set("start.saveTo", k)
        case rawViewPop: Prefs.set("start.rawView", k)
        case stripPop: ctl?.setStripSide(k, save: true)
        case lcdPop:
            Prefs.set("lcdReview", k == "on")
            ctl?.send(["type": "set_lcd_review", "enabled": k == "on"])
        default: break
        }
    }

    @objc private func prefField(_ f: NSTextField) {
        guard let n = SF.number(f.stringValue) else { refresh(); return }
        switch f {
        case battField: Prefs.set("warn.battery", Int(min(100, max(0, n))))
        case shotsField: Prefs.set("warn.cardShots", Int(min(100_000, max(0, n))))
        case pctField: Prefs.set("warn.cardPercent", Int(min(100, max(0, n))))
        default: break
        }
        ctl?.updateWarnings()
        refresh()
    }

    private func chooseBase() {
        guard let w = window else { return }
        let p = NSOpenPanel()
        p.canChooseDirectories = true
        p.canChooseFiles = false
        p.canCreateDirectories = true
        p.prompt = "Use for Sessions"
        p.message = "New Snap sessions are made inside this folder."
        p.beginSheetModal(for: w) { [weak self] r in
            guard r == NSApplication.ModalResponse.OK, let u = p.url else { return }
            self?.sendEngine(["sessionBase": u.path])
        }
    }

    private func copyReport() {
        let text = SnapReport.build(wireless: (NSApp.delegate as? AppDelegate)?.shooting?.wlPane.st)
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
        reportBtn.title = "Copied"
        DispatchQueue.main.asyncAfter(deadline: .now() + 2) { [weak self] in self?.reportBtn.title = "Copy Report" }
    }

    private func resetAll() {
        for k in ["start.saveTo", "start.rawView", "start.autoShow", "lcdReview", "warn.battery", "warn.cardShots",
                  "warn.cardPercent", "quit.ask", "start.reopenMode"] {
            Prefs.set(k, nil)
        }
        ctl?.send(["type": "set_lcd_review", "enabled": true])
        ctl?.send(["type": "settings_set", "settings": ["sessionBase": J.str(defaults["sessionBase"]) ?? "",
                                                         "sessionPattern": "", "jobName": "", "memoryPrefix": "CT",
                                                         "filePrefix": "", "lcdHoldSec": 8.0, "ratingsWrite": "both",
                                                         "copyRawsOnQuit": true, "logLevel": "INFO"]])
        ctl?.updateWarnings()
        refresh()
    }
}

// MARK: - WIRELESS

final class WirelessSettingsTab: FlippedView {
    private let form = SettingsForm()
    private var st: JSONDict = [:]
    private var engine: JSONDict = [:]
    private lazy var addrField = SF.text(placeholder: "e.g. 192.168.8.1:8000", width: 220, target: self, action: #selector(addrDone(_:)))
    private let connectBtn = ThemedButton("Connect", style: .mini)
    private let disconnectBtn = ThemedButton("Disconnect", style: .mini)
    private lazy var recentPop = SF.popup([("", "Recent devices…")], width: 220, target: self, action: #selector(recentChosen(_:)))
    private let clearRecentBtn = ThemedButton("Forget", style: .mini, tip: "Forget the recent devices")
    private let autoCheck = ThemedCheck("Connect to the last device when Wireless Mode turns on", on: true)
    private lazy var earlierPop = SF.popup([("offer", "Offer them (BRING IN button)"), ("all", "Bring them all in"),
                                            ("none", "Leave them on the device")], width: 260, target: self, action: #selector(earlierChosen(_:)))
    private lazy var pollField = SF.text(placeholder: "0.25", width: 60, target: self, action: #selector(timingDone(_:)))
    private lazy var retryField = SF.text(placeholder: "3", width: 60, target: self, action: #selector(timingDone(_:)))
    private let unit1 = NSTextField.themedLabel("seconds (TetherGallery)", dim: true, delta: -0.5)
    private let unit2 = NSTextField.themedLabel("seconds (up to 15)", dim: true, delta: -0.5)
    private let statusText = TL.wrapping("", dim: false, delta: -1)
    private let logScroll = NSScrollView()
    private let logText = TL.wrapping("", dim: false, delta: -2)
    private let logDoc = FlippedView()
    private let reportBtn = ThemedButton("Copy Report", style: .mini, tip: "Plain text, no file or folder names")

    override init(frame: NSRect) {
        super.init(frame: frame)
        addSubview(form)
        form.section("Device")
        form.field("Address", [addrField, connectBtn, disconnectBtn])
        form.field("", [recentPop, clearRecentBtn])
        form.field("", [autoCheck])
        form.field("Shots already on the device", [earlierPop], note: "When Snap connects to a device that already has shots.")
        form.section("Timing")
        form.field("Check for new shots every", [pollField, unit1])
        form.field("Device gone: try again every", [retryField, unit2])
        form.section("Status")
        form.wide(statusText)
        form.section("Device messages")
        logDoc.addSubview(logText)
        logScroll.documentView = logDoc
        logScroll.hasVerticalScroller = true
        logScroll.drawsBackground = false
        logScroll.borderType = .noBorder
        form.wide(logScroll, height: 170)
        form.field("", [reportBtn], note: "File and folder names are replaced by [file name] / [folder name].")
        connectBtn.onClick = { [weak self] in self?.connect() }
        disconnectBtn.onClick = { (NSApp.delegate as? AppDelegate)?.shooting?.send(["type": "wl_disconnect"]) }
        clearRecentBtn.onClick = { [weak self] in self?.sendPrefs(["clearRecent": true]) }
        autoCheck.onChange = { [weak self] on in self?.sendPrefs(["autoConnect": on]) }
        reportBtn.onClick = { [weak self] in
            let text = SnapReport.build(wireless: self?.st)
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(text, forType: .string)
            self?.reportBtn.title = "Copied"
            DispatchQueue.main.asyncAfter(deadline: .now() + 2) { self?.reportBtn.title = "Copy Report" }
        }
        NotificationCenter.default.addObserver(self, selector: #selector(engineEvent(_:)), name: SnapEvents.engine, object: nil)
    }
    required init?(coder: NSCoder) { fatalError("not used") }

    private var ctl: ShootingController? { return (NSApp.delegate as? AppDelegate)?.shooting }

    func appear() {
        if let s = ctl {
            st = s.wlPane.st
            if !s.wlOn { s.send(["type": "wl_status_any"]) }
        }
        ctl?.send(["type": "settings_get"])
        refresh()
    }

    @objc private func engineEvent(_ n: Notification) {
        guard let e = n.userInfo?["event"] as? JSONDict else { return }
        switch J.str(e["type"]) ?? "" {
        case "wl_state": st = e; refresh()
        case "settings": engine = J.dict(e["settings"]) ?? [:]; refresh()
        default: break
        }
    }

    private func connect() {
        guard let s = ctl else { return }
        let a = addrField.stringValue.trimmingCharacters(in: .whitespaces)
        if a.isEmpty { return }
        if !s.wlOn { s.setWirelessMode(true) }
        s.wlPane.connect(a)
    }

    @objc private func addrDone(_ f: NSTextField) { if TL.returnPressed() { connect() } }

    @objc private func recentChosen(_ p: NSPopUpButton) {
        let k = SF.key(p)
        if !k.isEmpty { addrField.stringValue = k; connect() }
        p.selectItem(at: 0)
    }

    @objc private func earlierChosen(_ p: NSPopUpButton) { sendPrefs(["earlier": SF.key(p)]) }

    @objc private func timingDone(_ f: NSTextField) {
        guard let n = SF.number(f.stringValue) else { refresh(); return }
        ctl?.send(["type": "settings_set", "settings": [f === pollField ? "wlPollSec" : "wlRetrySec": n]])
    }

    private func sendPrefs(_ p: JSONDict) { ctl?.send(["type": "wl_set_prefs", "prefs": p]) }

    private func refresh() {
        let p = J.dict(st["prefs"]) ?? [:]
        let editing = window?.firstResponder as? NSText
        if addrField.currentEditor() == nil || addrField.currentEditor() !== editing, addrField.stringValue.isEmpty,
           let h = J.str(p["host"]), !h.isEmpty {
            addrField.stringValue = "\(h):\(J.int(p["port"]) ?? 8000)"
        }
        let recent = J.strings(p["recent"])
        recentPop.removeAllItems()
        recentPop.addItem(withTitle: recent.isEmpty ? "No recent devices" : "Recent devices…")
        recentPop.lastItem?.representedObject = ""
        for r in recent { recentPop.addItem(withTitle: r); recentPop.lastItem?.representedObject = r }
        autoCheck.isOn = p["autoConnect"] == nil ? true : J.bool(p["autoConnect"])
        SF.select(earlierPop, J.str(p["earlier"]) ?? "offer")
        if pollField.currentEditor() == nil { pollField.stringValue = TL.number(J.num(engine["wlPollSec"]) ?? 0.25) }
        if retryField.currentEditor() == nil { retryField.stringValue = TL.number(J.num(engine["wlRetrySec"]) ?? 3) }
        let state = J.str(st["state"]) ?? "off"
        let connected = state == "connected"
        connectBtn.isHidden = connected || state == "connecting" || state == "waiting"
        disconnectBtn.isHidden = !connectBtn.isHidden
        // status, in plain lines
        var lines: [String] = []
        lines.append("State: " + (["off": "not connected", "connecting": "connecting", "connected": "connected",
                                    "waiting": "trying again", "error": "can't connect"][state] ?? state)
                     + ((ctl?.wlOn ?? false) ? "" : " (Wireless Mode is off)"))
        if let m = J.str(st["message"]), !m.isEmpty { lines.append("Message: " + m) }
        if let h = J.str(st["host"]), !h.isEmpty { lines.append("Address: \(h):\(J.int(st["port"]) ?? 8000)") }
        if connected {
            lines.append("Device: \(J.str(st["kind"]) ?? "?") (\(J.str(st["transport"]) ?? "?"))")
            lines.append("Camera: " + (J.str(st["camera"]) ?? "not reported"))
        }
        if let b = J.dict(st["battery"]), let pct = J.int(b["percent"]) {
            lines.append("Device battery: \(pct)%" + (J.num(b["volts"]).map { String(format: " (%.2f V)", $0) } ?? "")
                         + (J.bool(b["estimated"]) ? ", estimated from the voltage" : ""))
        } else if connected {
            lines.append("Device battery: not reported by the device")
        }
        lines.append("Shots received: \(J.int(st["received"]) ?? 0) · couldn't be fetched: \(J.int(st["failed"]) ?? 0)"
                     + " · on the device: \(J.int(st["onDevice"]) ?? 0) · not brought in: \(J.int(st["earlier"]) ?? 0)")
        if let heard = J.num(st["lastHeard"]), let now = J.num(st["now"]) {
            lines.append("Last heard from the device: \(TL.duration(max(0, now - heard))) before this update")
        }
        statusText.stringValue = lines.joined(separator: "\n")
        logText.stringValue = J.strings(st["log"]).reversed().joined(separator: "\n")
        if logText.stringValue.isEmpty { logText.stringValue = "No messages yet." }
        relayout()
    }

    func relayout() {
        let h = form.layoutRows(width: bounds.width)
        form.frame = NSRect(x: 0, y: 0, width: bounds.width, height: h)
        setFrameSize(NSSize(width: bounds.width, height: h))
        let w = max(100, logScroll.contentSize.width)
        let lh = max(TL.height(logText, w - 8), logScroll.bounds.height)
        logText.frame = NSRect(x: 4, y: 4, width: w - 8, height: lh)
        logDoc.frame = NSRect(x: 0, y: 0, width: w, height: lh + 8)
    }

    func applyTheme() {
        let t = Theme.shared
        for f in [addrField, pollField, retryField] { f.font = t.font(-0.5); f.appearance = t.appearance }
        for p in [recentPop, earlierPop] { p.font = t.font(-0.5); p.appearance = t.appearance }
        for l in [unit1, unit2] { l.font = t.font(-0.5); l.textColor = t.dim }
        statusText.font = t.monoDigits(-1)
        statusText.textColor = t.text
        logText.font = t.monoDigits(-2)
        logText.textColor = t.text
        logScroll.appearance = t.appearance
        for b in [connectBtn, disconnectBtn, clearRecentBtn, reportBtn] { b.sizeToFit() }
        autoCheck.sizeToFit()
        refresh()
    }
}

// MARK: - TIMELAPSE

final class TimeLapseSettingsTab: FlippedView {
    private let form = SettingsForm()
    private var prefs: JSONDict = [:]
    private lazy var ivField = SF.text(placeholder: "10", width: 70, target: self, action: #selector(ivDone(_:)))
    private let ivUnit = NSTextField.themedLabel("seconds", dim: true, delta: -0.5)
    private let folderLabel = NSTextField.themedLabel("", dim: false, delta: -0.5)
    private let chooseBtn = ThemedButton("Choose…", style: .mini)
    private let sameBtn = ThemedButton("Same as Snap", style: .mini)
    private lazy var formatPop = SF.popup([("prores422hq", "ProRes 422 HQ (.mov)"), ("prores422", "ProRes 422 (.mov)"),
                                           ("h265", "H.265 / HEVC (.mp4)"), ("h264", "H.264 (.mp4)"),
                                           ("jpegseq", "Numbered JPEG sequence")], width: 240, target: self, action: #selector(exPopup(_:)))
    private lazy var fpsPop = SF.popup([("24", "24"), ("25", "25"), ("30", "30"), ("50", "50"), ("60", "60")], width: 90,
                                       target: self, action: #selector(exPopup(_:)))
    private lazy var sizePop = SF.popup([("uhd", "4K (3840 wide)"), ("hd", "HD (1920 wide)"), ("full", "Full size")], width: 180,
                                        target: self, action: #selector(exPopup(_:)))
    private lazy var shapePop = SF.popup([("keep", "Keep the photo's shape"), ("crop", "Crop to 16:9")], width: 220,
                                         target: self, action: #selector(exPopup(_:)))
    private let deflickerCheck = ThemedCheck("Deflicker", on: false)

    override init(frame: NSRect) {
        super.init(frame: frame)
        addSubview(form)
        form.section("Shooting")
        form.field("Interval for a new timelapse", [ivField, ivUnit], note: "The TIMELAPSE pane can still change it each time.")
        form.field("Save timelapses in", [folderLabel, chooseBtn, sameBtn])
        form.section("Export (REVIEW & EXPORT starts with these)")
        form.field("Format", [formatPop])
        form.field("Frame rate", [fpsPop])
        form.field("Size", [sizePop])
        form.field("Shape", [shapePop])
        form.field("", [deflickerCheck])
        folderLabel.lineBreakMode = .byTruncatingMiddle
        chooseBtn.onClick = { [weak self] in self?.chooseFolder() }
        sameBtn.onClick = { [weak self] in
            guard let me = self, let d = J.str(me.defaults["destination"]) else { return }
            me.send(["destination": d])
        }
        deflickerCheck.onChange = { on in Prefs.set("tlx.deflicker", on) }
        NotificationCenter.default.addObserver(self, selector: #selector(engineEvent(_:)), name: SnapEvents.engine, object: nil)
    }
    required init?(coder: NSCoder) { fatalError("not used") }
    private var defaults: JSONDict = [:]
    private var ctl: ShootingController? { return (NSApp.delegate as? AppDelegate)?.shooting }

    func appear() {
        ctl?.send(["type": "tl_hello"])
        refresh()
    }

    @objc private func engineEvent(_ n: Notification) {
        guard let e = n.userInfo?["event"] as? JSONDict, J.str(e["type"]) == "tl_prefs" else { return }
        prefs = J.dict(e["prefs"]) ?? [:]
        defaults = J.dict(e["defaults"]) ?? defaults
        refresh()
    }

    private func send(_ p: JSONDict) { ctl?.send(["type": "tl_set_prefs", "prefs": p]) }

    @objc private func ivDone(_ f: NSTextField) {
        guard let n = SF.number(f.stringValue), n > 0 else { refresh(); return }
        var sched = J.dict(prefs["schedule"]) ?? [:]
        sched["interval"] = n
        send(["schedule": sched])
    }

    @objc private func exPopup(_ p: NSPopUpButton) {
        let k = SF.key(p)
        switch p {
        case formatPop: Prefs.set("tlx.format", k)
        case fpsPop: Prefs.set("tlx.fps", k)
        case sizePop: Prefs.set("tlx.size", k)
        case shapePop: Prefs.set("tlx.frame", k)
        default: break
        }
    }

    private func chooseFolder() {
        guard let w = window else { return }
        let p = NSOpenPanel()
        p.canChooseDirectories = true
        p.canChooseFiles = false
        p.canCreateDirectories = true
        p.prompt = "Save Timelapses Here"
        p.beginSheetModal(for: w) { [weak self] r in
            guard r == NSApplication.ModalResponse.OK, let u = p.url else { return }
            self?.send(["destination": u.path])
        }
    }

    private func refresh() {
        if ivField.currentEditor() == nil, let iv = J.num(J.dict(prefs["schedule"])?["interval"]) { ivField.stringValue = TL.number(iv) }
        folderLabel.stringValue = J.str(prefs["destination"]) ?? ""
        folderLabel.toolTip = folderLabel.stringValue
        SF.select(formatPop, Prefs.str("tlx.format") ?? "prores422hq")
        SF.select(fpsPop, Prefs.str("tlx.fps") ?? "24")
        SF.select(sizePop, Prefs.str("tlx.size") ?? "uhd")
        SF.select(shapePop, Prefs.str("tlx.frame") ?? "keep")
        deflickerCheck.isOn = Prefs.bool("tlx.deflicker", false)
        relayout()
    }

    func relayout() {
        let h = form.layoutRows(width: bounds.width)
        form.frame = NSRect(x: 0, y: 0, width: bounds.width, height: h)
        setFrameSize(NSSize(width: bounds.width, height: h))
    }

    func applyTheme() {
        let t = Theme.shared
        ivField.font = t.font(-0.5)
        ivField.appearance = t.appearance
        ivUnit.font = t.font(-0.5)
        ivUnit.textColor = t.dim
        folderLabel.font = t.font(-0.5)
        folderLabel.textColor = t.text
        folderLabel.setFrameSize(NSSize(width: 200, height: folderLabel.frame.height))
        for p in [formatPop, fpsPop, sizePop, shapePop] { p.font = t.font(-0.5); p.appearance = t.appearance }
        for b in [chooseBtn, sameBtn] { b.sizeToFit() }
        deflickerCheck.sizeToFit()
        refresh()
    }
}

// MARK: - KEYS

final class KeysSettingsTab: FlippedView {
    private let form = SettingsForm()
    private var keyLabels: [String: NSTextField] = [:]
    private var changeBtns: [String: ThemedButton] = [:]
    private let message = TL.wrapping("", dim: false, delta: -1)
    private let resetBtn = ThemedButton("Back to Snap's Keys", icon: .refresh, style: .mini)
    private var capturing: String?
    private var monitor: Any?

    override init(frame: NSRect) {
        super.init(frame: frame)
        addSubview(form)
        form.section("Keys")
        form.note("Click Change, then press the new key (Esc cancels). Shift-Z still zooms out in live view. "
                  + "Menu shortcuts (with Cmd) stay as they are.")
        for a in KeyMap.actions {
            let l = NSTextField.themedLabel(KeyMap.name(KeyMap.code(for: a)), dim: false, delta: -0.5, bold: true)
            let b = ThemedButton("Change", style: .mini)
            b.onClick = { [weak self] in self?.startCapture(a.id) }
            keyLabels[a.id] = l
            changeBtns[a.id] = b
            form.fixWidth(l, 190)
            form.field(a.title, [l, b])
        }
        form.wide(message)
        form.field("", [resetBtn])
        resetBtn.onClick = { [weak self] in
            KeyMap.custom = [:]
            self?.message.stringValue = "Snap's own keys are back."
            self?.refresh()
        }
    }
    required init?(coder: NSCoder) { fatalError("not used") }

    func appear() { refresh() }

    func disappear() { stopCapture() }

    private func startCapture(_ id: String) {
        stopCapture()
        capturing = id
        changeBtns[id]?.title = "Press a key…"
        changeBtns[id]?.isOn = true
        message.stringValue = ""
        monitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] e in
            guard let me = self, let id = me.capturing else { return e }
            me.took(e, for: id)
            return nil
        }
        relayout()
    }

    private func took(_ e: NSEvent, for id: String) {
        defer { stopCapture(); refresh() }
        if e.keyCode == 53 { return }                                       // Esc: cancel
        guard let a = KeyMap.actions.first(where: { $0.id == id }) else { return }
        if [36, 76, 53].contains(e.keyCode) || !e.modifierFlags.intersection([.command, .control, .option]).isEmpty {
            message.stringValue = "That key can't be used (Return, Esc and keys with Cmd / Ctrl / Option are taken)."
            return
        }
        if let other = KeyMap.action(using: e.keyCode), other.id != id {
            message.stringValue = "\(KeyMap.name(e.keyCode)) is already \(other.title). Change that one first."
            return
        }
        var c = KeyMap.custom
        if e.keyCode == a.code { c.removeValue(forKey: id) } else { c[id] = Int(e.keyCode) }
        KeyMap.custom = c
        message.stringValue = "\(a.title): \(KeyMap.name(e.keyCode))"
    }

    private func stopCapture() {
        if let m = monitor { NSEvent.removeMonitor(m) }
        monitor = nil
        if let id = capturing { changeBtns[id]?.title = "Change"; changeBtns[id]?.isOn = false }
        capturing = nil
    }

    private func refresh() {
        for a in KeyMap.actions {
            let moved = KeyMap.code(for: a) != a.code
            keyLabels[a.id]?.stringValue = KeyMap.name(KeyMap.code(for: a)) + (moved ? "   (Snap's: \(KeyMap.name(a.code)))" : "")
        }
        relayout()
    }

    func relayout() {
        let h = form.layoutRows(width: bounds.width)
        form.frame = NSRect(x: 0, y: 0, width: bounds.width, height: h)
        setFrameSize(NSSize(width: bounds.width, height: h))
    }

    func applyTheme() {
        let t = Theme.shared
        for (_, l) in keyLabels { l.font = t.font(-0.5, bold: true); l.textColor = t.text }
        for (_, b) in changeBtns { b.sizeToFit() }
        resetBtn.sizeToFit()
        message.font = t.font(-1)
        message.textColor = t.warn
        refresh()
    }
}
