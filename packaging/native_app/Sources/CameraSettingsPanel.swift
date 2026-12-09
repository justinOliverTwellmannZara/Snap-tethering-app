// Camera settings (left panel): one row per setting the engine reports
// (name, label, current, choices | range | text, readonly). A change goes
// straight to the camera (set_camera_setting); the camera's answer
// (setting_changed) updates the row.
//
// Below them, "ALL CAMERA SETTINGS" (collapsed by default): every other
// setting the camera offers (get_all_camera_settings), grouped by the
// camera's own sections, each collapsible, with a filter box. Settings the
// app drives itself (SAVE TO, live view) are shown read-only.

import AppKit

final class CameraSettingsList: FlippedView, Themed {
    weak var ctl: ShootingController?

    private struct Row {
        let name: String
        let label: NSTextField
        let control: NSView           // NSPopUpButton or NSTextField
        let isShutter: Bool
    }
    private var rows: [Row] = []
    private let empty = NSTextField.themedLabel("Connect the camera to see its settings.")

    override init(frame: NSRect) {
        super.init(frame: frame)
        empty.lineBreakMode = .byWordWrapping
        empty.usesSingleLineMode = false
        empty.cell?.truncatesLastVisibleLine = false
        addSubview(empty)
        advOpen = Prefs.bool("advSettingsOpen", false)
        openSections = Set((UserDefaults.standard.array(forKey: "prefs.advSettingsSections") as? [String]) ?? [])
        advHeader.isOpen = advOpen
        advHeader.onToggle = { [weak self] in self?.toggleAdvanced() }
        addSubview(advHeader)
        filterField.placeholderString = "Filter settings"
        filterField.sendsSearchStringImmediately = true
        filterField.target = self
        filterField.action = #selector(filterChanged(_:))
        addSubview(filterField)
        advMessage.lineBreakMode = .byWordWrapping
        advMessage.usesSingleLineMode = false
        advMessage.cell?.truncatesLastVisibleLine = false
        addSubview(advMessage)
        rebuildAdvanced()
    }
    required init?(coder: NSCoder) { fatalError("not used") }

    func applyTheme() {
        let t = Theme.shared
        empty.font = t.font(-0.5)
        empty.textColor = t.dim
        for r in rows {
            r.label.font = t.font(-1, bold: true)
            r.label.textColor = t.dim
            if let p = r.control as? NSPopUpButton { p.font = t.font(-0.5) }
            if let f = r.control as? NSTextField { f.font = t.font(-0.5) }
            r.control.appearance = t.appearance
        }
        advHeader.needsDisplay = true
        filterField.font = t.font(-0.5)
        filterField.appearance = t.appearance
        advMessage.font = t.font(-0.5)
        advMessage.textColor = t.dim
        rebuildAdvanced()
    }

    func render(_ settings: [JSONDict]) {
        for r in rows { r.label.removeFromSuperview(); r.control.removeFromSuperview() }
        rows = []
        empty.isHidden = !settings.isEmpty
        if settings.isEmpty {
            empty.stringValue = "This camera didn't report any of the known adjustable settings."
        }
        let t = Theme.shared
        for s in settings {
            let name = J.str(s["name"]) ?? ""
            let isShutter = isShutterSetting(name)
            let label = NSTextField.themedLabel((J.str(s["label"]) ?? name).uppercased(), dim: true, delta: -1, bold: true)
            let readonly = J.bool(s["readonly"])
            let current = J.str(s["current"]) ?? ""
            let choices = J.strings(s["choices"])
            var control: NSView
            if !choices.isEmpty {
                let p = NSPopUpButton(frame: .zero, pullsDown: false)
                let titles = isShutter ? Shutter.labels(choices) : choices
                for (i, c) in choices.enumerated() {
                    p.addItem(withTitle: titles[i])
                    p.lastItem?.representedObject = c          // raw value: what goes back to the camera
                }
                if let i = choices.index(of: current) { p.selectItem(at: i) }
                p.target = self
                p.action = #selector(popupChanged(_:))
                p.font = t.font(-0.5)
                p.isEnabled = !readonly
                control = p
            } else {
                let f = NSTextField(string: isShutter ? formatShutterSpeedLabel(current) : current)
                f.font = t.font(-0.5)
                f.isEditable = !readonly
                f.isEnabled = !readonly
                f.target = self
                f.cell?.sendsActionOnEndEditing = true     // Return, Tab or clicking away commits
                f.action = #selector(fieldCommitted(_:))
                f.lineBreakMode = .byTruncatingTail
                f.usesSingleLineMode = true
                if let r = J.dict(s["range"]) {
                    let lo = J.num(r["min"]), hi = J.num(r["max"]), st = J.num(r["step"])
                    var tip = "Number"
                    if let lo = lo, let hi = hi { tip = "From \(fmtNum(lo)) to \(fmtNum(hi))" }
                    if let st = st, st > 0 { tip += ", in steps of \(fmtNum(st))" }
                    f.toolTip = tip
                    f.placeholderString = tip
                }
                shownValue[name] = f.stringValue
                control = f
            }
            control.appearance = t.appearance
            control.identifier = NSUserInterfaceItemIdentifier(rawValue: name)
            addSubview(label)
            addSubview(control)
            rows.append(Row(name: name, label: label, control: control, isShutter: isShutter))
        }
        relayout()
    }

    private func fmtNum(_ d: Double) -> String {
        return d == d.rounded() ? String(Int(d)) : String(d)
    }

    func update(name: String, value: Any?) {
        guard let v = J.str(value) else { return }    // camera didn't confirm: keep what's shown
        guard let r = rows.first(where: { $0.name == name }) else {
            updateAdvanced(name: name, value: value)
            return
        }
        if let p = r.control as? NSPopUpButton {
            if let i = p.itemArray.index(where: { ($0.representedObject as? String) == v }) {
                p.selectItem(at: i)
            } else {
                // a value the camera reports that isn't in the list: add it rather than blank the menu
                p.addItem(withTitle: r.isShutter ? formatShutterSpeedLabel(v) : v)
                p.lastItem?.representedObject = v
                p.select(p.lastItem)
            }
        } else if let f = r.control as? NSTextField, f.currentEditor() == nil {
            f.stringValue = r.isShutter ? formatShutterSpeedLabel(v) : v
            shownValue[name] = f.stringValue
        }
    }

    func setWidth(_ w: CGFloat) {
        setFrameSize(NSSize(width: w, height: frame.height))
        relayout()
    }

    func relayout() {
        let w = bounds.width
        var y: CGFloat = 8
        if !empty.isHidden {
            let h = (empty.stringValue as NSString).boundingRect(with: NSSize(width: w - 32, height: 400),
                                                                  options: [.usesLineFragmentOrigin],
                                                                  attributes: [NSAttributedStringKey.font: empty.font ?? Theme.shared.font()]).height
            empty.frame = NSRect(x: 16, y: y + 4, width: w - 32, height: ceil(h) + 4)
            y += h + 16
        }
        for r in rows {
            r.label.sizeToFit()
            r.label.frame = NSRect(x: 16, y: y, width: w - 32, height: r.label.frame.height)
            y += r.label.frame.height + 3
            let ch: CGFloat
            if let p = r.control as? NSPopUpButton {
                p.sizeToFit()
                ch = max(22, p.frame.height)
            } else {
                ch = max(22, textSize("Ag", Theme.shared.font(-0.5)).height + 8)
            }
            r.control.frame = NSRect(x: 13, y: y, width: w - 26, height: ch)
            y += ch + 10
        }
        y = layoutAdvanced(from: y + 4, width: w)
        let total = max(y + 8, enclosingScrollView?.contentSize.height ?? 0)
        if abs(frame.height - total) > 0.5 { setFrameSize(NSSize(width: w, height: total)) }
    }

    // MARK: actions

    @objc private func popupChanged(_ sender: NSPopUpButton) {
        guard let name = sender.identifier?.rawValue,
              let v = sender.selectedItem?.representedObject as? String else { return }
        ctl?.setCameraSetting(name, v)
        ctl?.focusPhoto()           // Space / arrows work again right away
    }

    @objc private func fieldCommitted(_ sender: NSTextField) {
        commit(sender)
    }

    /// What each text row showed last, so only a real change is sent (like the browser's "change").
    private var shownValue: [String: String] = [:]

    private func commit(_ f: NSTextField) {
        guard let name = f.identifier?.rawValue else { return }
        if shownValue[name] == f.stringValue { return }
        shownValue[name] = f.stringValue
        ctl?.setCameraSetting(name, f.stringValue)
        ctl?.focusPhoto()
    }

    // MARK: - ALL CAMERA SETTINGS

    private let advHeader = DisclosureRow(title: "ALL CAMERA SETTINGS", big: true)
    private let filterField = NSSearchField(frame: .zero)
    private let advMessage = NSTextField.themedLabel("")
    private(set) var advOpen = false
    private var openSections = Set<String>()
    private var filter = ""

    private struct AdvSection {
        let name: String
        let label: String
        var settings: [JSONDict]
    }
    private var advData: [AdvSection] = []
    private(set) var advLoaded = false
    private var advLoading = false
    var cameraConnected = false { didSet { if cameraConnected != oldValue { rebuildAdvanced() } } }

    /// Everything placed in the advanced list, in order (rebuilt on change).
    private enum AdvItem {
        case section(DisclosureRow)
        case row(NSTextField, NSView)
    }
    private var advItems: [AdvItem] = []
    private var advControls: [String: NSView] = [:]

    private func toggleAdvanced() {
        advOpen = !advOpen
        advHeader.isOpen = advOpen
        Prefs.set("advSettingsOpen", advOpen)
        if advOpen && !advLoaded { requestAll() }
        rebuildAdvanced()
    }

    /// Ask the camera for everything (also from REFRESH while the list is open).
    func requestAll() {
        guard cameraConnected else { rebuildAdvanced(); return }
        advLoading = true
        ctl?.requestAllSettings()
        rebuildAdvanced()
    }

    func renderAll(_ sections: [JSONDict]) {
        advData = sections.map { sec in
            AdvSection(name: J.str(sec["name"]) ?? "", label: J.str(sec["label"]) ?? "Settings",
                       settings: (J.arr(sec["settings"]) ?? []).compactMap { $0 as? JSONDict })
        }
        advLoaded = true
        advLoading = false
        rebuildAdvanced()
    }

    /// The camera went away: what's listed is no longer current.
    func cameraLost() {
        advLoaded = false
        advLoading = false
        advData = []
        rebuildAdvanced()
    }

    @objc private func filterChanged(_ sender: NSSearchField) {
        let f = sender.stringValue.trimmingCharacters(in: .whitespaces).lowercased()
        if f == filter { return }
        filter = f
        rebuildAdvanced()
    }

    private func toggleSection(_ name: String) {
        if openSections.contains(name) { openSections.remove(name) } else { openSections.insert(name) }
        UserDefaults.standard.set(Array(openSections), forKey: "prefs.advSettingsSections")
        rebuildAdvanced()
    }

    private func matches(_ s: JSONDict) -> Bool {
        if filter.isEmpty { return true }
        let label = (J.str(s["label"]) ?? "").lowercased(), name = (J.str(s["name"]) ?? "").lowercased()
        return label.contains(filter) || name.contains(filter)
    }

    private func isOn(_ v: Any?) -> Bool {
        if let s = v as? String { return ["1", "true", "on", "yes"].contains(s.lowercased()) }
        return J.bool(v)
    }

    private func valueText(_ s: JSONDict) -> String {
        let kind = J.str(s["kind"]) ?? "text"
        let name = J.str(s["name"]) ?? ""
        let cur = s["current"]
        if kind == "toggle" { return isOn(cur) ? "On" : "Off" }
        if kind == "date", let t = J.num(cur), t > 0 {
            let f = DateFormatter()
            f.dateStyle = .medium
            f.timeStyle = .medium
            return f.string(from: Date(timeIntervalSince1970: t))
        }
        let v = J.str(cur) ?? ""
        return isShutterSetting(name) ? formatShutterSpeedLabel(v) : v
    }

    func rebuildAdvanced() {
        for item in advItems {
            switch item {
            case .section(let d): d.removeFromSuperview()
            case .row(let l, let c): l.removeFromSuperview(); c.removeFromSuperview()
            }
        }
        advItems = []
        advControls = [:]
        let t = Theme.shared
        var total = 0
        for sec in advData { total += sec.settings.count }
        advHeader.count = advLoaded ? "\(total)" : ""
        filterField.isHidden = !(advOpen && advLoaded && total > 0)
        var msg = ""
        if advOpen {
            if !cameraConnected && !advLoaded { msg = "Connect the camera to see all its settings." }
            else if advLoading && !advLoaded { msg = "Reading all settings from the camera…" }
            else if advLoaded && total == 0 { msg = "The camera didn't report any other settings." }
        }
        advMessage.stringValue = msg
        advMessage.isHidden = msg.isEmpty
        if advOpen && advLoaded {
            var anyMatch = false
            for sec in advData {
                let shown = sec.settings.filter { matches($0) }
                if shown.isEmpty { continue }
                anyMatch = true
                let header = DisclosureRow(title: sec.label, big: false)
                header.count = "\(shown.count)"
                // a filter opens every section with a match
                let open = !filter.isEmpty || openSections.contains(sec.name)
                header.isOpen = open
                let key = sec.name
                header.onToggle = { [weak self] in self?.toggleSection(key) }
                addSubview(header)
                advItems.append(.section(header))
                if !open { continue }
                for s in shown {
                    let (label, control) = makeAdvRow(s, t)
                    addSubview(label)
                    addSubview(control)
                    advItems.append(.row(label, control))
                }
            }
            if !anyMatch && !filter.isEmpty {
                advMessage.stringValue = "No setting matches “\(filterField.stringValue)”."
                advMessage.isHidden = false
            }
        }
        relayout()
    }

    private func makeAdvRow(_ s: JSONDict, _ t: Theme) -> (NSTextField, NSView) {
        let name = J.str(s["name"]) ?? ""
        let kind = J.str(s["kind"]) ?? "text"
        let managed = J.bool(s["managed"])
        let readonly = J.bool(s["readonly"]) || managed || kind == "date"
        let labelText = J.str(s["label"]) ?? name
        let label = NSTextField.themedLabel(labelText, dim: true, delta: -1.5)
        label.toolTip = "\(labelText)  (\(name))"
        var control: NSView
        if readonly {
            let v = NSTextField.themedLabel(valueText(s) + (managed ? "   · set by Snap" : ""), dim: false, delta: -0.5)
            v.textColor = managed ? t.dim : t.text
            v.toolTip = managed ? "Snap sets this itself (SAVE TO, live view, shooting) — shown for reference only."
                                : "Read-only: the camera reports this but doesn't let it be changed."
            control = v
        } else if kind == "choice" {
            let choices = J.strings(s["choices"])
            let current = J.str(s["current"]) ?? ""
            let p = NSPopUpButton(frame: .zero, pullsDown: false)
            let titles = isShutterSetting(name) ? Shutter.labels(choices) : choices
            for (i, c) in choices.enumerated() {
                p.addItem(withTitle: titles[i])
                p.lastItem?.representedObject = c
            }
            if let i = choices.index(of: current) {
                p.selectItem(at: i)
            } else if !current.isEmpty {
                p.addItem(withTitle: isShutterSetting(name) ? formatShutterSpeedLabel(current) : current)
                p.lastItem?.representedObject = current
                p.select(p.lastItem)
            }
            p.target = self
            p.action = #selector(popupChanged(_:))
            p.font = t.font(-0.5)
            control = p
        } else if kind == "toggle" {
            let c = ThemedCheck("On", on: isOn(s["current"]))
            c.onChange = { [weak self] on in
                self?.ctl?.setCameraSetting(name, on ? "1" : "0")
                self?.ctl?.focusPhoto()
            }
            control = c
        } else {
            let f = NSTextField(string: J.str(s["current"]) ?? "")
            f.font = t.font(-0.5)
            f.target = self
            f.cell?.sendsActionOnEndEditing = true
            f.action = #selector(fieldCommitted(_:))
            f.lineBreakMode = .byTruncatingTail
            f.usesSingleLineMode = true
            if kind == "range", let r = J.dict(s["range"]) {
                let lo = J.num(r["min"]), hi = J.num(r["max"]), st = J.num(r["step"])
                var tip = "Number"
                if let lo = lo, let hi = hi { tip = "From \(fmtNum(lo)) to \(fmtNum(hi))" }
                if let st = st, st > 0 { tip += ", in steps of \(fmtNum(st))" }
                f.toolTip = tip
                f.placeholderString = tip
            }
            shownValue[name] = f.stringValue
            control = f
        }
        control.appearance = t.appearance
        control.identifier = NSUserInterfaceItemIdentifier(rawValue: name)
        advControls[name] = control
        return (label, control)
    }

    private func updateAdvanced(name: String, value: Any?) {
        // keep the data current (the list is rebuilt from it)
        for si in 0..<advData.count {
            for k in 0..<advData[si].settings.count where J.str(advData[si].settings[k]["name"]) == name {
                advData[si].settings[k]["current"] = value
            }
        }
        guard let c = advControls[name] else { return }
        let v = J.str(value) ?? ""
        if let p = c as? NSPopUpButton {
            if let i = p.itemArray.index(where: { ($0.representedObject as? String) == v }) {
                p.selectItem(at: i)
            } else {
                p.addItem(withTitle: isShutterSetting(name) ? formatShutterSpeedLabel(v) : v)
                p.lastItem?.representedObject = v
                p.select(p.lastItem)
            }
        } else if let chk = c as? ThemedCheck {
            chk.isOn = isOn(value)
        } else if let f = c as? NSTextField, f.isEditable, f.currentEditor() == nil {
            f.stringValue = v
            shownValue[name] = v
        }
    }

    private func layoutAdvanced(from top: CGFloat, width w: CGFloat) -> CGFloat {
        var y = top
        advHeader.frame = NSRect(x: 8, y: y, width: w - 16, height: advHeader.preferredHeight)
        y += advHeader.frame.height + 6
        if !filterField.isHidden {
            filterField.frame = NSRect(x: 13, y: y, width: w - 26, height: max(22, textSize("Ag", Theme.shared.font(-0.5)).height + 8))
            y += filterField.frame.height + 8
        }
        if !advMessage.isHidden {
            let h = (advMessage.stringValue as NSString).boundingRect(
                with: NSSize(width: w - 32, height: 400), options: [.usesLineFragmentOrigin],
                attributes: [NSAttributedStringKey.font: advMessage.font ?? Theme.shared.font()]).height
            advMessage.frame = NSRect(x: 16, y: y, width: w - 32, height: ceil(h) + 4)
            y += ceil(h) + 12
        }
        for item in advItems {
            switch item {
            case .section(let d):
                y += 2
                d.frame = NSRect(x: 8, y: y, width: w - 16, height: d.preferredHeight)
                y += d.frame.height + 4
            case .row(let l, let c):
                l.sizeToFit()
                l.frame = NSRect(x: 24, y: y, width: w - 40, height: l.frame.height)
                y += l.frame.height + 2
                var ch = max(22, textSize("Ag", Theme.shared.font(-0.5)).height + 8)
                if let p = c as? NSPopUpButton { p.sizeToFit(); ch = max(22, p.frame.height) }
                if let chk = c as? ThemedCheck { chk.sizeToFit(); ch = chk.frame.height }
                if c is ThemedCheck {
                    c.frame = NSRect(x: 24, y: y, width: c.frame.width, height: ch)
                } else if let tf = c as? NSTextField, !tf.isEditable {
                    tf.sizeToFit()
                    c.frame = NSRect(x: 24, y: y, width: w - 40, height: tf.frame.height)
                    ch = tf.frame.height
                } else {
                    c.frame = NSRect(x: 21, y: y, width: w - 34, height: ch)
                }
                y += ch + 8
            }
        }
        return y + 8
    }
}

/// A clickable heading with a disclosure triangle (and a count).
final class DisclosureRow: FlippedView {
    var title: String { didSet { needsDisplay = true } }
    var count = "" { didSet { needsDisplay = true } }
    var isOpen = false { didSet { needsDisplay = true } }
    var onToggle: (() -> Void)?
    let big: Bool
    private var hover = false
    private var tracking: NSTrackingArea?

    init(title: String, big: Bool) {
        self.title = title
        self.big = big
        super.init(frame: .zero)
    }
    required init?(coder: NSCoder) { fatalError("not used") }

    override var acceptsFirstResponder: Bool { return false }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { return true }

    private var font: NSFont { return big ? Theme.shared.font(-1, bold: true) : Theme.shared.font(-1, bold: true) }
    var preferredHeight: CGFloat { return textSize("Ag", font).height + (big ? 14 : 10) }

    override func updateTrackingAreas() {
        if let ta = tracking { removeTrackingArea(ta) }
        let ta = NSTrackingArea(rect: .zero, options: [.mouseEnteredAndExited, .activeAlways, .inVisibleRect], owner: self, userInfo: nil)
        addTrackingArea(ta)
        tracking = ta
        super.updateTrackingAreas()
    }
    override func mouseEntered(with event: NSEvent) { hover = true; needsDisplay = true }
    override func mouseExited(with event: NSEvent) { hover = false; needsDisplay = true }
    override func mouseDown(with event: NSEvent) { }
    override func mouseUp(with event: NSEvent) {
        if bounds.contains(convert(event.locationInWindow, from: nil)) { onToggle?() }
    }

    override func draw(_ dirtyRect: NSRect) {
        let t = Theme.shared
        let r = bounds
        if hover {
            t.text.withAlphaComponent(0.06).setFill()
            NSBezierPath(roundedRect: r, xRadius: 4, yRadius: 4).fill()
        }
        if big {
            t.border.setFill()
            NSBezierPath(rect: NSRect(x: 0, y: 0, width: r.width, height: 1)).fill()
        }
        // triangle
        let side: CGFloat = 7
        let cx: CGFloat = 12, cy = r.midY
        let tri = NSBezierPath()
        if isOpen {
            tri.move(to: NSPoint(x: cx - side / 2, y: cy - side / 3))
            tri.line(to: NSPoint(x: cx + side / 2, y: cy - side / 3))
            tri.line(to: NSPoint(x: cx, y: cy + side / 2))
        } else {
            tri.move(to: NSPoint(x: cx - side / 3, y: cy - side / 2))
            tri.line(to: NSPoint(x: cx + side / 2, y: cy))
            tri.line(to: NSPoint(x: cx - side / 3, y: cy + side / 2))
        }
        tri.close()
        (isOpen ? t.accent : t.dim).setFill()
        tri.fill()
        let f = font
        let cw = count.isEmpty ? 0 : textSize(count, t.font(-2)).width + 8
        drawText(title, in: NSRect(x: 24, y: 0, width: r.width - 30 - cw, height: r.height), font: f,
                 color: big ? (isOpen || hover ? t.text : t.dim) : t.text, align: .left)
        if !count.isEmpty {
            drawText(count, in: NSRect(x: r.width - cw - 4, y: 0, width: cw, height: r.height), font: t.font(-2),
                     color: t.dim, align: .right)
        }
    }
}
