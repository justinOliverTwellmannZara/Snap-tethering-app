// Wireless Mode (5.4): shots from an InstaTether device (the small computer
// on the camera, reached over Wi-Fi). The engine (wireless.py) talks to the
// device the way its own browser page does and hands each shot to Snap's
// normal shot path, so the photo view, filmstrip, ratings and focus check all
// work as with a cable. This pane shows the connection and the device's
// stars / selects.

import AppKit

/// The hot strip at the right of the shots that brings the unpinned pane out.
final class WirelessHotZone: FlippedView {
    var onHover: ((Bool) -> Void)?
    private var tracking: NSTrackingArea?
    override func hitTest(_ point: NSPoint) -> NSView? { return nil }
    override func updateTrackingAreas() {
        if let ta = tracking { removeTrackingArea(ta) }
        let ta = NSTrackingArea(rect: .zero, options: [.mouseEnteredAndExited, .activeAlways, .inVisibleRect],
                                owner: self, userInfo: nil)
        addTrackingArea(ta)
        tracking = ta
        super.updateTrackingAreas()
    }
    override func mouseEntered(with event: NSEvent) { onHover?(true) }
    override func mouseExited(with event: NSEvent) { onHover?(false) }
    override func draw(_ dirtyRect: NSRect) {
        // the same little grab handle Snap's other hidden panels show
        Theme.shared.text.withAlphaComponent(0.28).setFill()
        let h = min(90, bounds.height * 0.3)
        let r = NSRect(x: bounds.width - 6, y: (bounds.height - h) / 2, width: 4, height: h)
        NSBezierPath(roundedRect: r, xRadius: 2, yRadius: 2).fill()
    }
}

/// Wireless Mode's pane: status, the counts, NEW SESSION. Slim; pinned it keeps
/// its place beside the photo, unpinned it tucks away and slides out when the
/// pointer reaches the right edge of the photo. Details live in Settings > Wireless.
final class WirelessPane: FlippedView, Themed {
    weak var ctl: ShootingController?
    private(set) var st: JSONDict = [:]
    var onHover: ((Bool) -> Void)?
    private var tracking: NSTrackingArea?
    private var probed = ""

    private let box = ColorView()
    let title = NSTextField.themedLabel("WIRELESS", dim: true, bold: true)
    let pinBtn = ThemedButton("", icon: .pin, style: .mini, tip: "Keep the pane beside the photo (unpinned it slides out from the right edge)")
    let closeBtn = ThemedButton("", icon: .close, style: .mini, tip: "Leave Wireless Mode (W)")
    let dot = StatusDot()
    let stateLabel = NSTextField.themedLabel("Not connected", dim: false, delta: 1, bold: true)
    let deviceLabel = NSTextField.themedLabel("", dim: true, delta: -2)
    let messageLabel = TL.wrapping("", dim: true, delta: -2)
    let addrField = TL.field(placeholder: "e.g. 192.168.8.1:8000", width: 200)
    let connectBtn = ThemedButton("CONNECT", style: .mini, tip: "Connect to the device and receive its shots")
    private var statKeys: [NSTextField] = []
    private var statVals: [NSTextField] = []
    let earlierBtn = ThemedButton("BRING IN EARLIER", style: .mini,
                                  tip: "Shots that were already on the device when Snap connected")
    let newSessionBtn = ThemedButton("NEW SESSION", icon: .newSession, style: .mini,
                                     tip: "Start a new Snap session and clear the device's gallery (asks first)")
    let moreBtn = ThemedButton("Settings…", style: .mini, tip: "Address, options, device messages: Settings > Wireless")
    let battGlyph = BatteryGlyph()
    let battLabel = NSTextField.themedLabel("", dim: false, delta: -2)
    let heardLabel = NSTextField.themedLabel("", dim: true, delta: -2.5)
    private var heardAt: Date?          // when the engine last heard the device, in this Mac's time
    private var heardTimer: Timer?

    override init(frame: NSRect) {
        super.init(frame: frame)
        box.borderEdges = [.minX]
        addSubview(box)
        for k in ["Received", "On device", "Not brought in", "Downloading"] {
            statKeys.append(NSTextField.themedLabel(k, dim: true, delta: -2.5))
            statVals.append(NSTextField.themedLabel("—", dim: false, delta: 0, bold: true))
        }
        var views: [NSView] = [title, pinBtn, closeBtn, dot, stateLabel, deviceLabel, messageLabel, addrField, connectBtn,
                               earlierBtn, newSessionBtn, moreBtn, battGlyph, battLabel, heardLabel]
        views += statKeys as [NSView]
        views += statVals as [NSView]
        for v in views { addSubview(v) }
        deviceLabel.lineBreakMode = .byTruncatingTail
        stateLabel.lineBreakMode = .byTruncatingTail
        addrField.target = self
        addrField.action = #selector(addrDone(_:))
        pinBtn.onClick = { [weak self] in self?.ctl?.setWirelessPinned(!(self?.ctl?.wlPinned ?? true)) }
        closeBtn.onClick = { [weak self] in self?.ctl?.setWirelessMode(false) }
        connectBtn.onClick = { [weak self] in self?.connect() }
        earlierBtn.onClick = { [weak self] in self?.ctl?.send(["type": "wl_import_earlier"]) }
        newSessionBtn.onClick = { [weak self] in self?.askNewSession() }
        moreBtn.onClick = { (NSApp.delegate as? AppDelegate)?.openWirelessSettings() }
    }
    required init?(coder: NSCoder) { fatalError("not used") }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { return true }
    override func mouseDown(with event: NSEvent) { }     // not through to the photo

    override func updateTrackingAreas() {
        if let ta = tracking { removeTrackingArea(ta) }
        let ta = NSTrackingArea(rect: .zero, options: [.mouseEnteredAndExited, .activeAlways, .inVisibleRect],
                                owner: self, userInfo: nil)
        addTrackingArea(ta)
        tracking = ta
        super.updateTrackingAreas()
    }
    override func mouseEntered(with event: NSEvent) { onHover?(true) }
    override func mouseExited(with event: NSEvent) { onHover?(false) }

    @objc private func addrDone(_ sender: NSTextField) {
        if TL.returnPressed() {
            connect()
            if let c = ctl { DispatchQueue.main.async { c.window.makeFirstResponder(c.photo) } }
        }
    }

    func connect(_ address: String? = nil) {
        let a = (address ?? addrField.stringValue).trimmingCharacters(in: .whitespaces)
        if a.isEmpty {
            messageLabel.stringValue = "Type the device's address first."
            relayout()
            window?.makeFirstResponder(addrField)
            return
        }
        addrField.stringValue = a
        probe(a.replacingOccurrences(of: "http://", with: "").trimmingCharacters(in: CharacterSet(charactersIn: "/")))
        ctl?.send(["type": "wl_connect", "host": a])
    }

    var connected: Bool { return J.str(st["state"]) == "connected" }

    /// A tiny request from Snap itself (not its engine) to the device: this is
    /// what makes macOS ask "Snap would like to find devices on your local
    /// network" and list Snap under Privacy & Security > Local Network.
    private func probe(_ hostPort: String) {
        if hostPort.isEmpty || hostPort == probed { return }
        probed = hostPort
        guard let u = URL(string: "http://\(hostPort)/") else { return }
        var req = URLRequest(url: u)
        req.timeoutInterval = 5
        URLSession.shared.dataTask(with: req) { _, _, _ in }.resume()
    }

    /// NEW SESSION: a new Snap session folder and the device's gallery cleared.
    private func askNewSession() {
        guard let c = ctl else { return }
        let earlier = J.int(st["earlier"]) ?? 0
        let queued = J.int(st["queued"]) ?? 0
        var text = "Snap starts a new session folder"
        text += connected ? ", and the device's gallery is cleared (as Cmd+U, Cmd+R on its page). " : ". "
        text += "Shots already in Snap stay where they are."
        if connected && earlier > 0 {
            text += "\n\n\(TL.int(earlier)) shot\(earlier == 1 ? " is" : "s are") on the device but not in Snap."
        }
        if queued > 0 { text += "\n\n\(TL.int(queued)) shot\(queued == 1 ? " is" : "s are") still coming in." }
        let clear = connected
        c.confirm.ask(title: "Start a new session?", text: text, ok: "NEW SESSION") { [weak self] yes in
            guard yes, let c = self?.ctl else { return }
            if clear { c.send(["type": "wl_erase_device"]) }
            c.send(["type": "new_session"])
        }
    }

    // MARK: events

    func handle(_ e: JSONDict) {
        guard J.str(e["type"]) == "wl_state" else { return }
        st = e
        if let p = J.dict(e["prefs"]) {
            let host = J.str(p["host"]) ?? ""
            if addrField.currentEditor() == nil && addrField.stringValue.isEmpty && !host.isEmpty {
                let port = J.int(p["port"]) ?? 8000
                addrField.stringValue = "\(host):\(port)"
            }
            let state = J.str(e["state"]) ?? "off"
            if !host.isEmpty && state != "off" { probe("\(host):\(J.int(p["port"]) ?? 8000)") }
        }
        refresh()
    }

    func refresh() {
        let t = Theme.shared
        let state = J.str(st["state"]) ?? "off"
        let names = ["off": "Not connected", "connecting": "Connecting…", "connected": "Connected",
                     "waiting": "Trying again…", "error": "Can't connect"]
        stateLabel.stringValue = J.bool(st["erasing"]) ? "Clearing the device…" : (names[state] ?? state)
        dot.color = state == "connected" ? t.ready : (state == "connecting" || state == "waiting" ? t.warn : (state == "error" ? t.error : t.border))
        let camera = J.str(st["camera"]) ?? ""
        let kind = J.str(st["kind"]) ?? ""
        deviceLabel.stringValue = state == "connected" ? ([kind, camera].filter { !$0.isEmpty }.joined(separator: " · ")) : ""
        // only what needs doing: the details are in Settings > Wireless
        messageLabel.stringValue = (state == "connected") ? "" : (J.str(st["message"]) ?? "")
        statVals[0].stringValue = TL.int(J.int(st["received"]) ?? 0)
        statVals[1].stringValue = state == "off" ? "—" : TL.int(J.int(st["onDevice"]) ?? 0)
        let earlier = J.int(st["earlier"]) ?? 0
        statVals[2].stringValue = TL.int(earlier)
        statVals[3].stringValue = TL.int(J.int(st["queued"]) ?? 0)
        statVals[2].textColor = earlier > 0 ? t.warn : t.text
        // the device's own battery (a single Li-ion cell); only some devices say
        let connected = state == "connected"
        if let b = J.dict(st["battery"]), let pct = J.int(b["percent"]) {
            battGlyph.percent = pct
            battGlyph.color = pct <= 15 ? t.error : (pct <= 30 ? t.warn : t.ready)
            battLabel.stringValue = "Device battery \(pct)%" + (J.bool(b["estimated"]) ? " (est.)" : "")
            battLabel.textColor = pct <= 15 ? t.error : t.text
            battLabel.toolTip = J.num(b["volts"]).map { String(format: "%.2f V", $0) }
        } else {
            battGlyph.percent = nil
            battGlyph.color = t.border
            battLabel.stringValue = connected ? "Battery: not reported by the device" : ""
            battLabel.textColor = t.dim
            battLabel.toolTip = "The device doesn't publish its battery level, so Snap can't show it."
        }
        battGlyph.isHidden = battLabel.stringValue.isEmpty
        if connected, let heard = J.num(st["lastHeard"]), let now = J.num(st["now"]) {
            heardAt = Date(timeIntervalSinceNow: -max(0, now - heard))
            if heardTimer == nil {
                heardTimer = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in self?.updateHeard() }
            }
        } else {
            heardAt = nil
            heardTimer?.invalidate()
            heardTimer = nil
        }
        updateHeard(layout: false)
        let eT = "BRING IN \(TL.int(earlier))"
        if earlierBtn.title != eT { earlierBtn.title = eT }
        earlierBtn.isHidden = earlier == 0
        let showConnect = state == "off" || state == "error"
        connectBtn.isHidden = !showConnect
        addrField.isHidden = !showConnect
        newSessionBtn.isEnabled = !J.bool(st["erasing"])
        if let c = ctl {
            pinBtn.isOn = c.wlPinned
            pinBtn.toolTip = c.wlPinned ? "Pinned beside the photo — click to tuck it away (it slides out from the right edge)"
                                        : "Keep the pane beside the photo"
        }
        relayout()
    }

    /// "Last heard 25 s ago" once the device has been quiet a while (it may be off or out of range).
    private func updateHeard(layout: Bool = true) {
        var text = ""
        if let h = heardAt {
            let age = -h.timeIntervalSinceNow
            if age >= 10 { text = "Last heard from it \(TL.duration(age.rounded())) ago" }
            heardLabel.textColor = age >= 30 ? Theme.shared.warn : Theme.shared.dim
        }
        if heardLabel.stringValue != text {
            heardLabel.stringValue = text
            if layout { relayout() }
        }
    }

    // MARK: layout

    func relayout() {
        let w = bounds.width
        if w < 20 { return }
        box.frame = bounds
        let pad: CGFloat = 12
        let inner = w - pad * 2
        var y: CGFloat = 10
        for b in [pinBtn, closeBtn, connectBtn, earlierBtn, newSessionBtn, moreBtn] { b.sizeToFit() }
        for b in [pinBtn, closeBtn] { b.setFrameSize(NSSize(width: b.frame.height, height: b.frame.height)) }
        title.sizeToFit()
        closeBtn.setFrameOrigin(NSPoint(x: w - pad - closeBtn.frame.width, y: y))
        pinBtn.setFrameOrigin(NSPoint(x: closeBtn.frame.minX - 4 - pinBtn.frame.width, y: y))
        title.setFrameOrigin(NSPoint(x: pad, y: y + (closeBtn.frame.height - title.frame.height) / 2))
        y += closeBtn.frame.height + 8
        stateLabel.sizeToFit()
        dot.frame = NSRect(x: pad, y: y + (stateLabel.frame.height - 9) / 2, width: 9, height: 9)
        stateLabel.frame = NSRect(x: pad + 15, y: y, width: inner - 15, height: stateLabel.frame.height)
        y += stateLabel.frame.height + 1
        deviceLabel.sizeToFit()
        deviceLabel.isHidden = deviceLabel.stringValue.isEmpty
        if !deviceLabel.isHidden {
            deviceLabel.frame = NSRect(x: pad + 15, y: y, width: inner - 15, height: deviceLabel.frame.height)
            y += deviceLabel.frame.height + 2
        }
        let mh = TL.height(messageLabel, inner)
        messageLabel.isHidden = mh == 0
        if mh > 0 {
            messageLabel.frame = NSRect(x: pad, y: y + 2, width: inner, height: mh)
            y += mh + 4
        }
        y += 6
        if !addrField.isHidden {
            addrField.setFrameSize(NSSize(width: inner, height: addrField.frame.height))
            addrField.setFrameOrigin(NSPoint(x: pad, y: y))
            y += addrField.frame.height + 4
            connectBtn.frame = NSRect(x: pad, y: y, width: inner, height: connectBtn.frame.height)
            y += connectBtn.frame.height + 10
        }
        // the counts, two by two
        let colW = inner / 2
        let rowH = (statKeys.first?.frame.height ?? 12) + (statVals.first?.frame.height ?? 16) + 6
        for i in 0..<4 {
            statKeys[i].sizeToFit(); statVals[i].sizeToFit()
            let cx = pad + CGFloat(i % 2) * colW
            let ry = y + CGFloat(i / 2) * rowH
            statKeys[i].frame = NSRect(x: cx, y: ry, width: colW - 4, height: statKeys[i].frame.height)
            statVals[i].frame = NSRect(x: cx, y: ry + statKeys[i].frame.height, width: colW - 4, height: statVals[i].frame.height)
        }
        y += 2 * ((statKeys[0].frame.height) + statVals[0].frame.height + 6) + 2
        if !battGlyph.isHidden {
            battLabel.sizeToFit()
            battGlyph.frame = NSRect(x: pad, y: y + (battLabel.frame.height - 9) / 2, width: 20, height: 9)
            battLabel.frame = NSRect(x: pad + 26, y: y, width: inner - 26, height: battLabel.frame.height)
            y += battLabel.frame.height + 2
        }
        battLabel.isHidden = battGlyph.isHidden
        heardLabel.isHidden = heardLabel.stringValue.isEmpty
        if !heardLabel.isHidden {
            heardLabel.sizeToFit()
            heardLabel.frame = NSRect(x: pad, y: y, width: inner, height: heardLabel.frame.height)
            y += heardLabel.frame.height + 2
        }
        y += 4
        if !earlierBtn.isHidden {
            earlierBtn.frame = NSRect(x: pad, y: y, width: inner, height: earlierBtn.frame.height)
            y += earlierBtn.frame.height + 6
        }
        y += 4
        newSessionBtn.frame = NSRect(x: pad, y: y, width: inner, height: newSessionBtn.frame.height)
        y += newSessionBtn.frame.height + 6
        moreBtn.setFrameOrigin(NSPoint(x: pad, y: y))
    }

    override func setFrameSize(_ newSize: NSSize) {
        super.setFrameSize(newSize)
        relayout()
    }

    func applyTheme() {
        let t = Theme.shared
        box.needsDisplay = true
        title.font = t.font(-1, bold: true)
        title.textColor = t.dim
        stateLabel.font = t.font(1, bold: true)
        stateLabel.textColor = t.text
        deviceLabel.font = t.font(-2)
        deviceLabel.textColor = t.dim
        messageLabel.font = t.font(-2)
        messageLabel.textColor = t.dim
        for k in statKeys { k.font = t.font(-2.5); k.textColor = t.dim }
        for v in statVals { v.font = t.monoDigits(0) }
        battLabel.font = t.font(-2)
        heardLabel.font = t.font(-2.5)
        battLabel.lineBreakMode = .byTruncatingTail
        heardLabel.lineBreakMode = .byTruncatingTail
        addrField.font = t.font(-1)
        addrField.appearance = t.appearance
        let w = addrField.frame.width
        addrField.sizeToFit()
        addrField.setFrameSize(NSSize(width: w, height: addrField.frame.height))
        refresh()
    }
}

// MARK: - the window's side of Wireless Mode

extension ShootingController {
    func setWirelessMode(_ on: Bool) {
        if on == wlOn { return }
        if on && tlOn {
            if tlPane.isActive {
                setCaptureState("Stop the timelapse before switching to Wireless Mode.")
                return
            }
            setTimeLapseMode(false)
        }
        wlOn = on
        wlBtn.isOn = on
        send(["type": "wl_mode", "on": on])
        if on { send(["type": "wl_status"]) } else { wlMarks = [:]; strip.needsDisplay = true }
        if on { wlPane.applyTheme() }
        wlPeek = false
        wlTimer?.invalidate()
        wlTimer = nil
        if on {   // keeps "last heard" current
            let tm = Timer(timeInterval: 1.0, repeats: true) { [weak self] _ in self?.wlPane.refresh() }
            RunLoop.main.add(tm, forMode: .commonModes)
            wlTimer = tm
        }
        Prefs.set("lastMode", on ? "wireless" : (tlOn ? "timelapse" : "none"))
        layoutAll(animated: false)
        setCaptureState(on ? "Wireless Mode" + (wlPinned ? "" : " (pane tucked away: point at the right edge of the photo)")
                           : "Wireless Mode off (disconnected from the device)")
        if on && !wlPinned && wlPane.addrField.stringValue.isEmpty { peekWireless(true) }
        if on && !wlPane.connected && wlPane.addrField.stringValue.isEmpty {
            DispatchQueue.main.async { [weak self] in
                guard let me = self else { return }
                _ = me.window.makeFirstResponder(me.wlPane.addrField)
            }
        }
    }

    func wirelessEvent(_ type: String, _ e: JSONDict) {
        if type == "wl_marks" {
            wlShots = Set(J.strings(e["shots"]))
            var m: [String: (star: Bool, check: Bool, reject: Bool)] = [:]
            for (id, v) in J.dict(e["marks"]) ?? [:] {
                let d = J.dict(v) ?? [:]
                m[id] = (star: J.bool(d["star"]), check: J.bool(d["check"]), reject: J.bool(d["reject"]))
            }
            wlMarks = m
            strip.needsDisplay = true
        }
        wlPane.handle(e)
        if type == "wl_state" {
            wlBtn.stateColor = wlPane.connected ? Theme.shared.ready
                : (J.str(e["state"]) == "off" ? nil : Theme.shared.warn)
        }
    }

    /// PIN: pinned, the pane keeps its place beside the photo; unpinned, it
    /// tucks away (the photo uses the whole width) and slides out when the
    /// pointer reaches the right edge of the photo -- like Snap's other panels.
    func setWirelessPinned(_ pinned: Bool) {
        wlPinned = pinned
        Prefs.set("wl.pinned", pinned)
        wlPeek = false
        wlHideDelay.cancel()
        layoutAll(animated: true)
        wlPane.refresh()
    }

    func peekWireless(_ show: Bool) {
        if wlPinned || !wlOn || show == wlPeek { return }
        if !show, let fr = window.firstResponder as? NSText, let tf = fr.delegate as? NSView, tf.isDescendant(of: wlPane) {
            return   // typing the address
        }
        wlPeek = show
        layoutAll(animated: true)
        if show { wlPane.refresh() }
    }
}

/// A small battery outline, filled to the level (empty outline when unknown).
final class BatteryGlyph: FlippedView {
    var percent: Int? { didSet { needsDisplay = true } }
    var color: NSColor = Theme.shared.border { didSet { needsDisplay = true } }
    override func draw(_ dirtyRect: NSRect) {
        let body = NSRect(x: 0.5, y: 0.5, width: bounds.width - 3.5, height: bounds.height - 1)
        Theme.shared.dim.setStroke()
        let outline = NSBezierPath(roundedRect: body, xRadius: 1.5, yRadius: 1.5)
        outline.lineWidth = 1
        outline.stroke()
        Theme.shared.dim.setFill()
        NSBezierPath(rect: NSRect(x: body.maxX + 0.5, y: bounds.midY - 2, width: 2, height: 4)).fill()
        if let p = percent {
            color.setFill()
            let w = max(1, (body.width - 3) * CGFloat(min(100, max(0, p))) / 100)
            NSBezierPath(rect: NSRect(x: body.minX + 1.5, y: body.minY + 1.5, width: w, height: body.height - 3)).fill()
        }
    }
}
