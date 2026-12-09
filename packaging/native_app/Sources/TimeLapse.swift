// TimeLapse Mode (5.3): the TIMELAPSE pane on the right of the photo, in
// Snap's look. Everything else in the window stays Snap: the frames arrive
// in the photo view and filmstrip like any shot. The timelapse logic itself
// runs in the engine (timelapse.py); this pane shows it and sends commands.

import AppKit

// MARK: - small shared pieces

enum TL {
    /// "0:07", "12:30", "1:02:03", "2 d 3 h"
    static func clock(_ sec: Double) -> String {
        let s = max(0, Int(ceil(sec)))
        if s >= 172800 { return "\(s / 86400) d \((s % 86400) / 3600) h" }
        if s >= 3600 { return String(format: "%d:%02d:%02d", s / 3600, (s % 3600) / 60, s % 60) }
        return String(format: "%d:%02d", s / 60, s % 60)
    }

    /// "10 s", "2.5 s", "4 min 30 s", "3 h 10 min", "2 d 4 h"
    static func duration(_ sec: Double) -> String {
        if sec < 1 { return String(format: "%.2f s", sec) }
        if sec < 60 {
            return abs(sec - sec.rounded()) < 0.05 ? "\(Int(sec.rounded())) s" : String(format: "%.1f s", sec)
        }
        let total = Int(sec.rounded())
        let m = total / 60, s = total % 60
        if m < 60 { return s > 0 ? "\(m) min \(s) s" : "\(m) min" }
        let h = m / 60, mm = m % 60
        if h < 48 { return mm > 0 ? "\(h) h \(mm) min" : "\(h) h" }
        return (h % 24) > 0 ? "\(h / 24) d \(h % 24) h" : "\(h / 24) d"
    }

    static func number(_ v: Double) -> String {
        if abs(v - v.rounded()) < 1e-9 { return "\(Int(v.rounded()))" }
        var t = String(format: "%.2f", v)
        while t.hasSuffix("0") { t.removeLast() }
        if t.hasSuffix(".") { t.removeLast() }
        return t
    }

    static func int(_ n: Int) -> String {
        let f = NumberFormatter()
        f.numberStyle = .decimal
        return f.string(from: NSNumber(value: n)) ?? "\(n)"
    }

    /// A small editable field in the theme's font.
    static func field(_ text: String = "", placeholder: String = "", width: CGFloat) -> NSTextField {
        let f = NSTextField(string: text)
        f.placeholderString = placeholder
        f.font = Theme.shared.font(-0.5)
        f.cell?.sendsActionOnEndEditing = true
        f.usesSingleLineMode = true
        f.lineBreakMode = .byTruncatingTail
        f.appearance = Theme.shared.appearance
        f.sizeToFit()
        f.setFrameSize(NSSize(width: width, height: max(22, f.frame.height)))
        return f
    }

    /// A label that wraps onto several lines.
    static func wrapping(_ text: String = "", dim: Bool = true, delta: CGFloat = -1) -> NSTextField {
        let l = NSTextField.themedLabel(text, dim: dim, delta: delta)
        l.lineBreakMode = .byWordWrapping
        l.usesSingleLineMode = false
        l.cell?.truncatesLastVisibleLine = false
        l.maximumNumberOfLines = 0
        return l
    }

    /// Height a wrapping label needs at this width.
    static func height(_ l: NSTextField, _ width: CGFloat) -> CGFloat {
        if l.stringValue.isEmpty { return 0 }
        let r = (l.stringValue as NSString).boundingRect(with: NSSize(width: width - 4, height: 2000),
                                                          options: [.usesLineFragmentOrigin],
                                                          attributes: [NSAttributedStringKey.font: l.font ?? Theme.shared.font()])
        return ceil(r.height) + 4
    }

    /// "2026-12-08 06:00" / "06:00" (next time it comes round) -> "2026-12-08T06:00"; nil = not a time.
    static func parseWhen(_ text: String) -> String? {
        let t = text.trimmingCharacters(in: .whitespaces).replacingOccurrences(of: "T", with: " ")
        let df = DateFormatter()
        df.locale = Locale(identifier: "en_US_POSIX")
        df.dateFormat = "yyyy-MM-dd HH:mm"
        let out = DateFormatter()
        out.locale = Locale(identifier: "en_US_POSIX")
        out.dateFormat = "yyyy-MM-dd'T'HH:mm"
        if let d = df.date(from: t) { return out.string(from: d) }
        let parts = t.split(separator: ":")
        if parts.count == 2, let h = Int(parts[0]), let m = Int(parts[1]), h >= 0, h < 24, m >= 0, m < 60 {
            let cal = Calendar.current
            var c = cal.dateComponents([.year, .month, .day], from: Date())
            c.hour = h
            c.minute = m
            if var d = cal.date(from: c) {
                if d <= Date() { d = d.addingTimeInterval(86400) }
                return out.string(from: d)
            }
        }
        return nil
    }

    /// "2026-12-08T06:00" -> "2026-12-08 06:00"
    static func showWhen(_ iso: String?) -> String {
        return (iso ?? "").replacingOccurrences(of: "T", with: " ")
    }

    /// The field was committed with Return / Enter (not Tab or a click elsewhere).
    static func returnPressed() -> Bool {
        guard let e = NSApp.currentEvent, e.type == .keyDown else { return false }
        return e.keyCode == 36 || e.keyCode == 76
    }

    static func hhmm(_ text: String) -> String? {
        let parts = text.trimmingCharacters(in: .whitespaces).split(separator: ":")
        guard parts.count == 2, let h = Int(parts[0]), let m = Int(parts[1]), h >= 0, h <= 24, m >= 0, m < 60,
              !(h == 24 && m > 0) else { return nil }
        return String(format: "%02d:%02d", h, m)
    }
}

/// A clickable section title with an open / closed arrow.
final class TLHeader: FlippedView {
    var title: String { didSet { needsDisplay = true } }
    var open: Bool { didSet { needsDisplay = true } }
    var onToggle: ((Bool) -> Void)?
    init(_ title: String, open: Bool) {
        self.title = title
        self.open = open
        super.init(frame: .zero)
    }
    required init?(coder: NSCoder) { fatalError("not used") }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { return true }
    override func mouseDown(with event: NSEvent) {
        open = !open
        onToggle?(open)
    }
    var preferredHeight: CGFloat { return textSize("Ag", Theme.shared.font(-1, bold: true)).height + 8 }
    override func draw(_ dirtyRect: NSRect) {
        let t = Theme.shared
        let f = t.font(-1, bold: true)
        let h = bounds.height
        let a = NSBezierPath()
        let cx: CGFloat = 6, cy = h / 2
        if open {
            a.move(to: NSPoint(x: cx - 4, y: cy - 2)); a.line(to: NSPoint(x: cx + 4, y: cy - 2)); a.line(to: NSPoint(x: cx, y: cy + 3))
        } else {
            a.move(to: NSPoint(x: cx - 2, y: cy - 4)); a.line(to: NSPoint(x: cx + 3, y: cy)); a.line(to: NSPoint(x: cx - 2, y: cy + 4))
        }
        a.close()
        t.dim.setFill()
        a.fill()
        drawText(title, in: NSRect(x: 16, y: 0, width: bounds.width - 16, height: h), font: f, color: t.dim, align: .left)
    }
}

/// The countdown ring: how far along to the next frame.
final class CountdownRing: FlippedView {
    var fraction: CGFloat = 0 { didSet { needsDisplay = true } }
    var main = "—" { didSet { if main != oldValue { needsDisplay = true } } }
    var sub = "" { didSet { if sub != oldValue { needsDisplay = true } } }
    var color: NSColor? { didSet { needsDisplay = true } }
    override func draw(_ dirtyRect: NSRect) {
        let t = Theme.shared
        let side = min(bounds.width, bounds.height)
        let r = side / 2 - 6
        let c = NSPoint(x: bounds.midX, y: bounds.midY)
        let bg = NSBezierPath()
        bg.appendArc(withCenter: c, radius: r, startAngle: 0, endAngle: 360, clockwise: false)
        bg.lineWidth = 6
        t.border.setStroke()
        bg.stroke()
        let f = clamp(fraction, 0, 1)
        if f > 0.001 {
            let fg = NSBezierPath()
            // flipped view: start at the top, run clockwise on screen
            fg.appendArc(withCenter: c, radius: r, startAngle: -90, endAngle: -90 + 360 * f, clockwise: false)
            fg.lineWidth = 6
            fg.lineCapStyle = .roundLineCapStyle
            (color ?? t.accent).setStroke()
            fg.stroke()
        }
        let mf = t.monoDigits(5)
        let sf = t.font(-1.5)
        let mh = textSize(main, mf).height, sh = textSize(sub, sf).height
        let top = c.y - (mh + sh) / 2
        drawText(main, in: NSRect(x: 0, y: top, width: bounds.width, height: mh), font: mf, color: t.text)
        drawText(sub, in: NSRect(x: 0, y: top + mh, width: bounds.width, height: sh), font: sf, color: t.dim)
    }
}

// MARK: - the pane

final class TimeLapsePane: FlippedView, Themed {
    weak var ctl: ShootingController?

    // what the engine last said
    private(set) var st: JSONDict = [:]
    private var skew: Double = 0                  // engine clock - this Mac's clock
    private var sched: JSONDict = [:]
    private var dest = ""
    private var defaultDest = ""
    private var label = ""
    private var prefsLoaded = false
    private var setq: [JSONDict] = []
    private var activity: [String] = []
    private var calcReq = 0
    private var lastCalc: JSONDict?
    private var winRows: [(NSTextField, NSTextField, ThemedButton)] = []
    private var openPlan = Prefs.bool("tl.openPlan", true)
    private var openSchedule = Prefs.bool("tl.openSchedule", true)
    private var openFolder = Prefs.bool("tl.openFolder", true)
    private let saveDelay = Delay()
    private let noticeDelay = Delay()
    private var timer: Timer?

    let scroll = NSScrollView()
    let content = FlippedView()
    private let box = ColorView()

    // header + status
    let title = NSTextField.themedLabel("TIMELAPSE", dim: true, bold: true)
    let closeBtn = ThemedButton("", icon: .close, style: .mini, tip: "Leave TimeLapse Mode (T)")
    let stateLabel = NSTextField.themedLabel("Idle", dim: false, delta: 4, bold: true)
    let reasonLabel = TL.wrapping()
    let ring = CountdownRing()
    let startBtn = ThemedButton("START TIMELAPSE", icon: .timelapse, style: .primary, tip: "Start the timelapse with these settings")
    let resumeBtn = ThemedButton("RESUME", icon: .timelapse, style: .primary, tip: "Carry on taking frames")
    let pauseBtn = ThemedButton("PAUSE", style: .mini, tip: "Stop taking frames for now (Snap's own shutter works while paused)")
    let stopBtn = ThemedButton("STOP", style: .mini, tip: "End this timelapse")
    let testBtn = ThemedButton("TEST SHOT", icon: .shoot, style: .mini, tip: "One shot to check framing and exposure; it also times the camera so Snap knows the shortest interval")
    let noticeLabel = TL.wrapping("", dim: false, delta: -1)
    private var statKeys: [NSTextField] = []
    private var statVals: [NSTextField] = []
    let sessionLabel = TL.wrapping()
    let revealBtn = ThemedButton("SHOW IN FINDER", icon: .folder, style: .mini, tip: "Open the timelapse folder")
    let reviewBtn = ThemedButton("REVIEW & EXPORT…", icon: .timelapse, style: .mini, tip: "Play a timelapse, thin it out, make the video")
    let queueLabel = TL.wrapping("", dim: false)

    // interval
    let ivTitle = NSTextField.themedLabel("INTERVAL", dim: true, bold: true)
    let ivField = TL.field(placeholder: "10", width: 70)
    let ivUnit = ThemedSegmented(label: nil, items: [
        ThemedSegmented.Item(key: "1", title: "SEC", tip: "seconds"),
        ThemedSegmented.Item(key: "60", title: "MIN", tip: "minutes"),
        ThemedSegmented.Item(key: "3600", title: "HR", tip: "hours"),
    ])
    let ivApply = ThemedButton("APPLY", style: .mini, tip: "Use the new interval from the next frame on")
    let ivMin = TL.wrapping()
    let ivEst = TL.wrapping()

    // plan it for me
    let planHeader = TLHeader("WORK IT OUT FOR ME", open: true)
    let planNote = TL.wrapping("Say how long the video should be and how long you'll shoot: Snap sets the interval and the stop time.")
    let planVideo = TL.field(placeholder: "30", width: 70)
    let planVideoUnit = ThemedSegmented(label: "VIDEO", items: [
        ThemedSegmented.Item(key: "1", title: "SEC", tip: "seconds of video"),
        ThemedSegmented.Item(key: "60", title: "MIN", tip: "minutes of video"),
    ])
    let planFps = ThemedSegmented(label: "FPS", items: [
        ThemedSegmented.Item(key: "24", title: "24", tip: "24 frames per second"),
        ThemedSegmented.Item(key: "25", title: "25", tip: "25 frames per second"),
        ThemedSegmented.Item(key: "30", title: "30", tip: "30 frames per second"),
        ThemedSegmented.Item(key: "60", title: "60", tip: "60 frames per second"),
    ])
    let planShoot = TL.field(placeholder: "2", width: 70)
    let planShootUnit = ThemedSegmented(label: "SHOOT FOR", items: [
        ThemedSegmented.Item(key: "60", title: "MIN", tip: "minutes"),
        ThemedSegmented.Item(key: "3600", title: "HOURS", tip: "hours"),
        ThemedSegmented.Item(key: "86400", title: "DAYS", tip: "days"),
    ])
    let planResult = TL.wrapping("Fill in the video length and how long you'll shoot.")
    let planUse = ThemedButton("USE THESE SETTINGS", style: .mini, tip: "Set the interval and the stop time from this")

    // schedule
    let schedHeader = TLHeader("SCHEDULE", open: true)
    let startSeg = ThemedSegmented(label: "START", items: [
        ThemedSegmented.Item(key: "now", title: "RIGHT AWAY", tip: "Start as soon as you press START"),
        ThemedSegmented.Item(key: "at", title: "AT A SET TIME", tip: "Arm now, start at a set time"),
    ])
    let startAt = TL.field(placeholder: "YYYY-MM-DD HH:MM", width: 150)
    let stopSeg = ThemedSegmented(label: "STOP", items: [
        ThemedSegmented.Item(key: "manual", title: "WHEN I SAY", tip: "Runs until you press STOP"),
        ThemedSegmented.Item(key: "frames", title: "FRAMES", tip: "After a number of frames"),
        ThemedSegmented.Item(key: "duration", title: "HOURS", tip: "After a length of time"),
        ThemedSegmented.Item(key: "at", title: "AT TIME", tip: "At a set date and time"),
    ])
    let stopFrames = TL.field(placeholder: "900", width: 80)
    let stopFramesUnit = NSTextField.themedLabel("frames")
    let stopHours = TL.field(placeholder: "2", width: 80)
    let stopHoursUnit = NSTextField.themedLabel("hours")
    let stopAt = TL.field(placeholder: "YYYY-MM-DD HH:MM", width: 150)
    let winCheck = ThemedCheck("Only shoot during set hours", on: false,
                               tip: "Outside these hours the camera stays connected but idle. An end earlier than the start runs past midnight.")
    let addWin = ThemedButton("+ ADD HOURS", style: .mini, tip: "Another shooting window (up to 4)")
    private var dayBtns: [ThemedButton] = []
    let schedSummary = TL.wrapping()
    let schedLock = TL.wrapping("The schedule can't change while a timelapse is on. The interval can (APPLY).")

    // folder + name
    let folderHeader = TLHeader("SAVE TIMELAPSES IN", open: true)
    let destLabel = NSTextField.themedLabel("", dim: false, delta: -1)
    let chooseBtn = ThemedButton("CHOOSE…", icon: .folder, style: .mini, tip: "Choose the folder timelapses are saved in")
    let sameBtn = ThemedButton("SAME AS SNAP", style: .mini, tip: "Back to where Snap saves its sessions")
    let nameField = TL.field(placeholder: "Name (added to the folder name)", width: 240)
    let folderPreview = TL.wrapping()
    let diskLabel = TL.wrapping()

    // activity
    let actTitle = NSTextField.themedLabel("ACTIVITY", dim: true, bold: true)
    let actLabel = TL.wrapping()

    override init(frame: NSRect) {
        super.init(frame: frame)
        box.borderEdges = [.minX]
        addSubview(box)
        scroll.drawsBackground = false
        scroll.hasVerticalScroller = true
        scroll.autohidesScrollers = true
        scroll.scrollerStyle = .overlay
        scroll.borderType = .noBorder
        scroll.documentView = content
        addSubview(scroll)
        for (k, _) in [("Frames", 0), ("Running for", 1), ("Last frame took", 2), ("Missed", 3)] {
            statKeys.append(NSTextField.themedLabel(k, dim: true, delta: -1.5))
            statVals.append(NSTextField.themedLabel("—", dim: false, delta: 1, bold: true))
        }
        for (i, d) in ["M", "T", "W", "T", "F", "S", "S"].enumerated() {
            let names = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
            let b = ThemedButton(d, style: .mini, tip: names[i])
            b.widthTemplate = "WW"
            b.onClick = { [weak self, weak b] in
                guard let b = b else { return }
                b.isOn = !b.isOn
                self?.daysChanged()
            }
            dayBtns.append(b)
        }
        var views: [NSView] = [title, closeBtn, stateLabel, reasonLabel, ring, startBtn, resumeBtn, pauseBtn, stopBtn, testBtn,
                               noticeLabel, sessionLabel, revealBtn, reviewBtn, queueLabel,
                               ivTitle, ivField, ivUnit, ivApply, ivMin, ivEst,
                               planHeader, planNote, planVideo, planVideoUnit, planFps, planShoot, planShootUnit, planResult, planUse,
                               schedHeader, startSeg, startAt, stopSeg, stopFrames, stopFramesUnit, stopHours, stopHoursUnit, stopAt,
                               winCheck, addWin, schedSummary, schedLock,
                               folderHeader, destLabel, chooseBtn, sameBtn, nameField, folderPreview, diskLabel,
                               actTitle, actLabel]
        views += statKeys as [NSView]
        views += statVals as [NSView]
        views += dayBtns as [NSView]
        for v in views { content.addSubview(v) }
        destLabel.lineBreakMode = .byTruncatingMiddle
        planHeader.open = openPlan
        schedHeader.open = openSchedule
        folderHeader.open = openFolder
        ivUnit.selected = "1"
        planVideoUnit.selected = "1"
        planFps.selected = "24"
        planShootUnit.selected = "3600"
        startSeg.selected = "now"
        stopSeg.selected = "manual"
        wire()
    }
    required init?(coder: NSCoder) { fatalError("not used") }

    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { return true }

    // MARK: actions

    private func wire() {
        closeBtn.onClick = { [weak self] in self?.ctl?.setTimeLapseMode(false) }
        startBtn.onClick = { [weak self] in self?.start() }
        resumeBtn.onClick = { [weak self] in self?.ctl?.send(["type": "tl_resume"]) }
        pauseBtn.onClick = { [weak self] in self?.ctl?.send(["type": "tl_pause"]) }
        stopBtn.onClick = { [weak self] in self?.askStop() }
        testBtn.onClick = { [weak self] in self?.ctl?.send(["type": "tl_test_shot"]) }
        revealBtn.onClick = { [weak self] in
            guard let me = self, let s = J.dict(me.st["session"]), let f = J.str(s["folder"]) else { return }
            me.ctl?.send(["type": "tl_reveal", "path": f])
        }
        reviewBtn.onClick = { [weak self] in self?.ctl?.openTimeLapseReview() }
        for f in [ivField, planVideo, planShoot, startAt, stopFrames, stopHours, stopAt, nameField] {
            f.target = self
            f.action = #selector(fieldDone(_:))
        }
        ivUnit.onSelect = { [weak self] k in self?.ivUnit.selected = k; self?.intervalEdited() }
        ivApply.onClick = { [weak self] in self?.applyIntervalLive() }
        planHeader.onToggle = { [weak self] open in Prefs.set("tl.openPlan", open); self?.openPlan = open; self?.relayout() }
        schedHeader.onToggle = { [weak self] open in Prefs.set("tl.openSchedule", open); self?.openSchedule = open; self?.relayout() }
        folderHeader.onToggle = { [weak self] open in Prefs.set("tl.openFolder", open); self?.openFolder = open; self?.relayout() }
        planVideoUnit.onSelect = { [weak self] k in self?.planVideoUnit.selected = k; self?.calculate() }
        planFps.onSelect = { [weak self] k in self?.planFps.selected = k; self?.refreshTexts(); self?.calculate() }
        planShootUnit.onSelect = { [weak self] k in self?.planShootUnit.selected = k; self?.calculate() }
        planUse.onClick = { [weak self] in self?.usePlan() }
        startSeg.onSelect = { [weak self] k in
            guard let me = self, !me.locked() else { return }
            var s = J.dict(me.sched["start"]) ?? [:]
            s["mode"] = k
            if k == "at" && J.str(s["at"]) == nil, let w = TL.parseWhen(me.startAt.stringValue) { s["at"] = w }
            me.sched["start"] = s
            me.scheduleChanged()
        }
        stopSeg.onSelect = { [weak self] k in
            guard let me = self, !me.locked() else { return }
            var s = J.dict(me.sched["stop"]) ?? [:]
            s["mode"] = k
            me.sched["stop"] = s
            me.scheduleChanged()
        }
        winCheck.onChange = { [weak self] on in
            guard let me = self else { return }
            if me.locked() { me.winCheck.isOn = !on; return }
            var w = J.dict(me.sched["windows"]) ?? [:]
            w["enabled"] = on
            me.sched["windows"] = w
            me.scheduleChanged()
        }
        addWin.onClick = { [weak self] in
            guard let me = self else { return }
            var w = J.dict(me.sched["windows"]) ?? [:]
            var ranges = (J.arr(w["ranges"]) ?? []).compactMap { J.dict($0) }
            if ranges.count >= 4 { return }
            ranges.append(["start": "06:00", "end": "20:00"])
            w["ranges"] = ranges
            me.sched["windows"] = w
            me.scheduleChanged()
        }
        chooseBtn.onClick = { [weak self] in self?.chooseFolder() }
        sameBtn.onClick = { [weak self] in
            guard let me = self, !me.defaultDest.isEmpty else { return }
            me.dest = me.defaultDest
            me.savePrefs(now: true)
            me.refreshFields()
        }
    }

    @objc private func fieldDone(_ sender: NSTextField) {
        if TL.returnPressed(), let c = ctl {
            // Return: back to the photo, so Snap's keys work again
            DispatchQueue.main.async { c.window.makeFirstResponder(c.photo) }
        }
        switch sender {
        case ivField: intervalEdited()
        case planVideo, planShoot: calculate()
        case startAt:
            var s = J.dict(sched["start"]) ?? [:]
            if let w = TL.parseWhen(startAt.stringValue) {
                s["at"] = w
                s["mode"] = "at"
                sched["start"] = s
                scheduleChanged()
            } else if !startAt.stringValue.isEmpty {
                note("warn", "Start time: type a date and time like 2026-12-08 06:00, or just 06:00.")
            }
        case stopAt:
            var s = J.dict(sched["stop"]) ?? [:]
            if let w = TL.parseWhen(stopAt.stringValue) {
                s["at"] = w
                s["mode"] = "at"
                sched["stop"] = s
                scheduleChanged()
            } else if !stopAt.stringValue.isEmpty {
                note("warn", "Stop time: type a date and time like 2026-12-08 20:00, or just 20:00.")
            }
        case stopFrames:
            var s = J.dict(sched["stop"]) ?? [:]
            if let n = Int(stopFrames.stringValue.trimmingCharacters(in: .whitespaces)), n >= 1 {
                s["frames"] = n
                s["mode"] = "frames"
                sched["stop"] = s
                scheduleChanged()
            }
        case stopHours:
            var s = J.dict(sched["stop"]) ?? [:]
            if let h = Double(stopHours.stringValue.replacingOccurrences(of: ",", with: ".").trimmingCharacters(in: .whitespaces)), h > 0 {
                s["hours"] = h
                s["mode"] = "duration"
                sched["stop"] = s
                scheduleChanged()
            }
        case nameField:
            label = nameField.stringValue
            savePrefs(now: false)
            updatePreview()
        default:
            for (i, row) in winRows.enumerated() where sender === row.0 || sender === row.1 {
                windowEdited(i)
            }
        }
    }

    /// The schedule can't change while a timelapse is on (says so).
    private func locked() -> Bool {
        if active { note("info", "The schedule can't change while a timelapse is on. The interval can (APPLY)."); return true }
        return false
    }

    private var active: Bool {
        let s = J.str(st["state"]) ?? "idle"
        return s == "armed" || s == "shooting" || s == "waiting" || s == "paused"
    }
    var running: Bool {
        let s = J.str(st["state"]) ?? "idle"
        return s == "armed" || s == "shooting" || s == "waiting"
    }
    var isActive: Bool { return active }

    private func intervalValue() -> Double? {
        let v = Double(ivField.stringValue.replacingOccurrences(of: ",", with: ".").trimmingCharacters(in: .whitespaces))
        let unit = Double(ivUnit.selected ?? "1") ?? 1
        guard let x = v, x > 0 else { return nil }
        return x * unit
    }

    private func intervalEdited() {
        guard let iv = intervalValue() else { refreshTexts(); return }
        if active {
            relayout()          // shows APPLY
            return
        }
        sched["interval"] = iv
        scheduleChanged()
    }

    private func applyIntervalLive() {
        guard let iv = intervalValue() else { return }
        ctl?.send(["type": "tl_set_interval", "interval": iv])
    }

    private func showInterval(_ iv: Double) {
        let unit: Double = iv >= 3600 && abs(iv / 3600 - (iv / 3600).rounded()) < 1e-6 ? 3600
            : (iv >= 60 && abs(iv / 60 - (iv / 60).rounded()) < 1e-6 ? 60 : 1)
        ivUnit.selected = unit == 3600 ? "3600" : (unit == 60 ? "60" : "1")
        ivField.stringValue = TL.number(iv / unit)
    }

    private func daysChanged() {
        var w = J.dict(sched["windows"]) ?? [:]
        var days: [Int] = []
        for (i, b) in dayBtns.enumerated() where b.isOn { days.append(i) }
        w["days"] = days
        sched["windows"] = w
        scheduleChanged()
    }

    private func windowEdited(_ i: Int) {
        var w = J.dict(sched["windows"]) ?? [:]
        var ranges = (J.arr(w["ranges"]) ?? []).compactMap { J.dict($0) }
        guard i < ranges.count, i < winRows.count else { return }
        let a = TL.hhmm(winRows[i].0.stringValue), b = TL.hhmm(winRows[i].1.stringValue)
        if a == nil || b == nil {
            note("warn", "Shooting hours: type times like 06:00 and 20:00.")
            refreshFields()
            return
        }
        ranges[i] = ["start": a ?? "06:00", "end": b ?? "20:00"]
        w["ranges"] = ranges
        sched["windows"] = w
        scheduleChanged()
    }

    private func removeWindow(_ i: Int) {
        var w = J.dict(sched["windows"]) ?? [:]
        var ranges = (J.arr(w["ranges"]) ?? []).compactMap { J.dict($0) }
        guard i < ranges.count, ranges.count > 1 else { return }
        ranges.remove(at: i)
        w["ranges"] = ranges
        sched["windows"] = w
        scheduleChanged()
    }

    private func scheduleChanged() {
        savePrefs(now: false)
        refreshFields()
        calculate()
    }

    private func savePrefs(now: Bool) {
        let send = { [weak self] in
            guard let me = self, me.prefsLoaded else { return }
            me.ctl?.send(["type": "tl_set_prefs", "prefs": ["schedule": me.sched, "destination": me.dest,
                                                             "sessionLabel": me.label] as JSONDict])
        }
        if now { saveDelay.cancel(); send() } else { saveDelay.schedule(0.4, send) }
    }

    private func start() {
        window?.makeFirstResponder(nil)      // commit a field being typed in
        if let iv = intervalValue(), !active { sched["interval"] = iv }
        saveDelay.cancel()
        ctl?.send(["type": "tl_start", "prefs": ["schedule": sched, "destination": dest, "sessionLabel": label] as JSONDict])
    }

    private func askStop() {
        guard let c = ctl else { return }
        let n = J.int(J.dict(st["session"])?["frames"]) ?? 0
        c.confirm.ask(title: "Stop the timelapse?", text: "\(TL.int(n)) frames so far. The frames stay where they are; you can review and export them afterwards.",
                      ok: "STOP") { [weak self] yes in
            if yes { self?.ctl?.send(["type": "tl_stop"]) }
        }
    }

    private func chooseFolder() {
        guard let w = window else { return }
        let p = NSOpenPanel()
        p.canChooseDirectories = true
        p.canChooseFiles = false
        p.canCreateDirectories = true
        p.allowsMultipleSelection = false
        p.prompt = "Save Timelapses Here"
        p.message = "Choose the folder timelapses are saved in (each one gets its own folder inside)."
        if !dest.isEmpty { p.directoryURL = URL(fileURLWithPath: dest) }
        p.beginSheetModal(for: w) { [weak self] r in
            guard r == NSApplication.ModalResponse.OK, let u = p.url, let me = self else { return }
            me.dest = u.path
            me.savePrefs(now: true)
            me.refreshFields()
        }
    }

    // MARK: planner

    private func calculate() {
        let video = Double(planVideo.stringValue.replacingOccurrences(of: ",", with: ".")) ?? 0
        let shoot = Double(planShoot.stringValue.replacingOccurrences(of: ",", with: ".")) ?? 0
        guard video > 0, shoot > 0 else {
            lastCalc = nil
            planResult.stringValue = "Fill in the video length and how long you'll shoot."
            planResult.textColor = Theme.shared.dim
            relayout()
            return
        }
        calcReq += 1
        let vu = Double(planVideoUnit.selected ?? "1") ?? 1
        let su = Double(planShootUnit.selected ?? "3600") ?? 3600
        let fps = Double(planFps.selected ?? "24") ?? 24
        ctl?.send(["type": "tl_calculate", "reqId": calcReq, "videoSec": video * vu, "fps": fps,
                   "shootSec": shoot * su, "schedule": sched])
    }

    func calcResult(_ e: JSONDict) {
        guard J.int(e["reqId"]) == calcReq else { return }
        let t = Theme.shared
        lastCalc = e
        let fps = Double(planFps.selected ?? "24") ?? 24
        if J.bool(e["ok"]) {
            let iv = J.num(e["interval"]) ?? 0
            let frames = J.int(e["frames"]) ?? 0
            let active = J.num(e["activeSec"]) ?? 0
            planResult.stringValue = "A frame every \(TL.duration(iv)) → \(TL.int(frames)) frames = \(TL.number(Double(frames) / fps)) s of video at \(Int(fps)) fps"
                + (J.bool(e["windows"]) ? " (\(TL.duration(active)) of shooting hours)." : ".")
            planResult.textColor = t.text
        } else if let err = J.str(e["error"]) {
            planResult.stringValue = err
            planResult.textColor = J.bool(e["tooFast"]) ? t.warn : t.dim
        }
        relayout()
    }

    private func usePlan() {
        guard let e = lastCalc, let iv = J.num(e["interval"]), iv > 0 else {
            note("warn", "Fill in the video length and how long you'll shoot first.")
            return
        }
        if active {
            showInterval(iv)
            relayout()
            note("info", "Interval filled in — press APPLY to use it now. The stop time can't change while a timelapse is on.")
            return
        }
        sched["interval"] = iv
        let shoot = (Double(planShoot.stringValue.replacingOccurrences(of: ",", with: ".")) ?? 0) * (Double(planShootUnit.selected ?? "3600") ?? 3600)
        var stop = J.dict(sched["stop"]) ?? [:]
        if J.bool(e["windows"]) {
            stop["mode"] = "frames"
            stop["frames"] = J.int(e["frames"]) ?? 0
        } else {
            stop["mode"] = "duration"
            stop["hours"] = (shoot / 3600 * 1000).rounded() / 1000
        }
        sched["stop"] = stop
        showInterval(iv)
        scheduleChanged()
        note("ok", "Interval and stop set from the plan.")
    }

    // MARK: events from the engine

    func handle(_ e: JSONDict) {
        let type = J.str(e["type"]) ?? ""
        switch type {
        case "tl_state":
            st = e
            if let now = J.num(e["now"]) { skew = now - Date().timeIntervalSince1970 }
            if !prefsLoaded, let s = J.dict(e["schedule"]), !active {
                sched = s
            }
            refreshFields()
        case "tl_prefs":
            if let p = J.dict(e["prefs"]) {
                if let s = J.dict(p["schedule"]) { sched = s }
                dest = J.str(p["destination"]) ?? dest
                if !(window?.firstResponder === nameField.currentEditor()) { label = J.str(p["sessionLabel"]) ?? label }
            }
            if let d = J.dict(e["defaults"]), let dd = J.str(d["destination"]) { defaultDest = dd }
            prefsLoaded = true
            refreshFields()
        case "tl_settings_queue":
            setq = (J.arr(e["items"]) ?? []).compactMap { J.dict($0) }
            refreshTexts()
            relayout()
        case "tl_notice":
            note(J.str(e["level"]) ?? "info", J.str(e["text"]) ?? "")
        case "tl_start_refused":
            let errs = J.strings(e["errors"])
            note("error", "Can't start yet:\n• " + errs.joined(separator: "\n• "))
        case "tl_calc":
            calcResult(e)
        default:
            break
        }
    }

    /// A message in the pane (and the activity list).
    func note(_ level: String, _ text: String) {
        guard !text.isEmpty else { return }
        let t = Theme.shared
        noticeLabel.stringValue = text
        noticeLabel.textColor = level == "error" ? t.error : (level == "warn" ? t.warn : (level == "ok" ? t.ready : t.text))
        noticeDelay.schedule(level == "error" ? 30 : 12) { [weak self] in
            self?.noticeLabel.stringValue = ""
            self?.relayout()
        }
        let df = DateFormatter()
        df.dateFormat = "HH:mm:ss"
        activity.insert(df.string(from: Date()) + "  " + text.replacingOccurrences(of: "\n", with: " "), at: 0)
        if activity.count > 12 { activity.removeLast(activity.count - 12) }
        actLabel.stringValue = activity.joined(separator: "\n")
        relayout()
    }

    // MARK: showing it

    /// Puts the remembered values into the fields (not into one being typed in).
    func refreshFields() {
        let editing = window?.firstResponder as? NSText
        func set(_ f: NSTextField, _ v: String) {
            if editing == nil || f.currentEditor() !== editing { f.stringValue = v }
        }
        let s = (active ? J.dict(st["schedule"]) : nil) ?? sched
        if let iv = J.num(s["interval"]), ivField.currentEditor() == nil, !(active && !ivApply.isHidden) { showInterval(iv) }
        let startD = J.dict(s["start"]) ?? [:]
        startSeg.selected = J.str(startD["mode"]) ?? "now"
        set(startAt, TL.showWhen(J.str(startD["at"])))
        let stopD = J.dict(s["stop"]) ?? [:]
        stopSeg.selected = J.str(stopD["mode"]) ?? "manual"
        set(stopFrames, J.int(stopD["frames"]).map { "\($0)" } ?? "")
        set(stopHours, J.num(stopD["hours"]).map { TL.number($0) } ?? "")
        set(stopAt, TL.showWhen(J.str(stopD["at"])))
        let w = J.dict(s["windows"]) ?? [:]
        winCheck.isOn = J.bool(w["enabled"])
        let days = (J.arr(w["days"]) ?? []).compactMap { J.int($0) }
        for (i, b) in dayBtns.enumerated() { b.isOn = days.contains(i) }
        let ranges = (J.arr(w["ranges"]) ?? []).compactMap { J.dict($0) }
        if winRows.count != ranges.count {
            for r in winRows { r.0.removeFromSuperview(); r.1.removeFromSuperview(); r.2.removeFromSuperview() }
            winRows = []
            for i in 0..<ranges.count {
                let a = TL.field(placeholder: "06:00", width: 64), b = TL.field(placeholder: "20:00", width: 64)
                let x = ThemedButton("", icon: .close, style: .mini, tip: "Remove these hours")
                for f in [a, b] { f.target = self; f.action = #selector(fieldDone(_:)) }
                x.onClick = { [weak self] in self?.removeWindow(i) }
                x.sizeToFit()
                x.setFrameSize(NSSize(width: x.frame.height, height: x.frame.height))
                content.addSubview(a); content.addSubview(b); content.addSubview(x)
                winRows.append((a, b, x))
            }
        }
        for (i, r) in ranges.enumerated() where i < winRows.count {
            set(winRows[i].0, J.str(r["start"]) ?? "")
            set(winRows[i].1, J.str(r["end"]) ?? "")
        }
        if nameField.currentEditor() == nil { nameField.stringValue = label }
        destLabel.stringValue = dest
        destLabel.toolTip = dest
        let lock = active
        for c in [startSeg, stopSeg] as [ThemedSegmented] { c.alphaValue = lock ? 0.45 : 1 }
        for f in [startAt, stopFrames, stopHours, stopAt, nameField] { f.isEnabled = !lock }
        for r in winRows { r.0.isEnabled = !lock; r.1.isEnabled = !lock; r.2.isEnabled = !lock }
        for b in dayBtns { b.isEnabled = !lock }
        addWin.isEnabled = !lock
        chooseBtn.isEnabled = !lock
        sameBtn.isEnabled = !lock
        winCheck.alphaValue = lock ? 0.45 : 1
        updatePreview()
        refreshTexts()
        relayout()
    }

    private func updatePreview() {
        let df = DateFormatter()
        df.dateFormat = "yyyy-MM-dd HHmmss"
        let lbl = nameField.stringValue.trimmingCharacters(in: .whitespaces)
        folderPreview.stringValue = "Each timelapse gets its own folder: Snap TimeLapse \(df.string(from: Date()))" + (lbl.isEmpty ? "" : " - " + lbl)
    }

    /// Texts that change with time or state (also run by the 4 Hz timer).
    func refreshTexts() {
        let t = Theme.shared
        let state = J.str(st["state"]) ?? "idle"
        let now = Date().timeIntervalSince1970 + skew
        let names = ["idle": "Idle", "armed": "Armed", "shooting": "Shooting", "waiting": "Waiting", "paused": "Paused"]
        stateLabel.stringValue = names[state] ?? state.capitalized
        stateLabel.textColor = state == "shooting" ? t.ready : (state == "paused" ? t.warn : (state == "idle" ? t.text : t.accent))
        let sess = J.dict(st["session"])
        var reason = J.str(st["reason"]) ?? ""
        if state == "waiting", let at = J.num(st["windowChangeAt"]) {
            let df = DateFormatter()
            df.dateFormat = "EEE HH:mm"
            reason = "Outside the shooting hours — next frame \(df.string(from: Date(timeIntervalSince1970: at - skew)))."
        } else if state == "armed", let at = J.num(st["startAt"]) {
            let df = DateFormatter()
            df.dateFormat = "EEE d MMM HH:mm"
            reason = "Starts \(df.string(from: Date(timeIntervalSince1970: at - skew)))."
        } else if state == "idle" && !(J.bool(st["connected"])) {
            reason = reason.isEmpty ? "Waiting for the camera." : reason
        }
        reasonLabel.stringValue = reason
        if let w = J.str(st["scheduleText"]) { schedSummary.stringValue = w.prefix(1).uppercased() + w.dropFirst() }

        // the ring
        let iv = J.num(st["interval"]) ?? 10
        ring.color = nil
        switch state {
        case "shooting":
            if J.bool(st["inFlight"]) {
                ring.main = "●"
                ring.sub = "taking a frame"
                ring.fraction = 1
            } else if let next = J.num(st["nextFireAt"]) {
                let left = next - now
                ring.main = TL.clock(left)
                ring.sub = "next frame"
                ring.fraction = CGFloat(clamp(1 - left / max(0.5, iv), 0, 1))
            } else {
                ring.main = "…"
                ring.sub = J.bool(st["connected"]) ? "next frame" : "camera not connected"
                ring.fraction = 0
            }
        case "armed":
            let left = (J.num(st["startAt"]) ?? now) - now
            ring.main = TL.clock(left)
            ring.sub = "until the start"
            ring.fraction = 0
        case "waiting":
            let left = (J.num(st["windowChangeAt"]) ?? now) - now
            ring.main = TL.clock(left)
            ring.sub = "until the shooting hours"
            ring.fraction = 0
        case "paused":
            ring.main = "II"
            ring.sub = "paused"
            ring.color = t.warn
            ring.fraction = 1
        default:
            ring.main = "—"
            ring.sub = "not running"
            ring.fraction = 0
        }

        // stats
        let frames = J.int(sess?["frames"]) ?? 0
        statVals[0].stringValue = sess == nil ? "—" : TL.int(frames)
        if let started = J.num(sess?["startedAt"]) {
            let end = (active ? nil : J.num(sess?["endedAt"])) ?? now
            statVals[1].stringValue = TL.duration(max(0, end - started))
        } else {
            statVals[1].stringValue = "—"
        }
        statVals[2].stringValue = J.num(st["lastCycle"]).map { String(format: "%.1f s", $0) } ?? "—"
        let missed = (J.int(sess?["missed"]) ?? 0) + (J.int(sess?["failed"]) ?? 0)
        statVals[3].stringValue = sess == nil ? "—" : "\(missed)"
        statVals[3].textColor = missed > 0 ? t.warn : t.text
        if let s = sess, let name = J.str(s["name"]) {
            let stopFr = J.int(s["stopFrames"]).map { " of \(TL.int($0))" } ?? ""
            sessionLabel.stringValue = name + " · \(TL.int(frames))\(stopFr) frames"
        } else {
            sessionLabel.stringValue = "No timelapse yet. Take a TEST SHOT to check framing and exposure, then START."
        }

        // interval hints
        let mi = J.num(st["minInterval"]) ?? 0
        if mi > 0 {
            ivMin.stringValue = "Shortest for this camera: \(TL.duration(mi))" + (J.bool(st["cycleMeasured"]) ? " (measured)." : " — take a TEST SHOT to measure it.")
            if let v = intervalValue(), v + 1e-6 < mi {
                ivMin.textColor = t.warn
                ivMin.stringValue = "Too short: this camera needs at least \(TL.duration(mi)) per frame."
            } else {
                ivMin.textColor = t.dim
            }
        }
        let fps = Double(planFps.selected ?? "24") ?? 24
        if let est = J.int(st["estimatedFrames"]) {
            ivEst.stringValue = "About \(TL.int(est)) frames → \(TL.number((Double(est) / fps * 10).rounded() / 10)) s of video at \(Int(fps)) fps."
        } else {
            ivEst.stringValue = "Runs until you press STOP."
        }
        if let d = J.dict(st["disk"]), let free = J.num(d["free"]) {
            let left = J.int(d["framesLeft"]) ?? 0
            let secs = J.num(d["secondsLeft"]) ?? 0
            let gb = Int((free / 1e9).rounded())
            diskLabel.stringValue = "\(TL.int(gb)) GB free on that disk — room for about \(TL.int(left)) frames (\(TL.duration(secs)) at this interval)."
            diskLabel.textColor = free / 1e9 < 20 ? t.warn : t.dim
        }
        // settings waiting for the frame in progress
        if setq.isEmpty {
            queueLabel.stringValue = ""
        } else {
            let parts = setq.map { (J.str($0["label"]) ?? J.str($0["name"]) ?? "") + " → " + (J.str($0["value"]) ?? "")
                + (J.str($0["state"]) == "applying" ? " (being set)" : " (waiting for the frame in progress)") }
            queueLabel.stringValue = "Camera settings: " + parts.joined(separator: ", ")
            queueLabel.textColor = t.warn
        }
        // buttons
        let showStart = !active, showResume = state == "paused"
        let changedIv: Bool = {
            guard active, let v = intervalValue(), let cur = J.num(st["interval"]) else { return false }
            return abs(v - cur) > 1e-6
        }()
        startBtn.isHidden = !showStart
        resumeBtn.isHidden = !showResume
        pauseBtn.isHidden = !(active && !showResume)
        stopBtn.isHidden = !active
        testBtn.isHidden = active
        testBtn.isEnabled = J.bool(st["connected"])
        revealBtn.isHidden = sess == nil
        if ivApply.isHidden == changedIv { ivApply.isHidden = !changedIv; relayout() }
    }

    // MARK: layout

    func relayout() {
        if bounds.width < 20 { return }
        box.frame = bounds
        scroll.frame = NSRect(x: 1, y: 0, width: bounds.width - 1, height: bounds.height)
        let w = max(100, scroll.contentSize.width)
        let pad: CGFloat = 16
        let inner = w - pad * 2 - 4
        var y: CGFloat = 12
        func put(_ v: NSView, x: CGFloat = pad) { v.setFrameOrigin(NSPoint(x: x, y: y)) }
        func wrap(_ l: NSTextField, gap: CGFloat = 6) {
            let h = TL.height(l, inner)
            l.isHidden = h == 0
            l.frame = NSRect(x: pad, y: y, width: inner, height: h)
            if h > 0 { y += h + gap }
        }
        for b in [closeBtn, startBtn, resumeBtn, pauseBtn, stopBtn, testBtn, revealBtn, reviewBtn, ivApply, planUse, addWin, chooseBtn, sameBtn] {
            b.sizeToFit()
        }
        closeBtn.setFrameSize(NSSize(width: closeBtn.frame.height, height: closeBtn.frame.height))
        title.sizeToFit()
        put(title)
        title.setFrameOrigin(NSPoint(x: pad, y: y + (closeBtn.frame.height - title.frame.height) / 2))
        closeBtn.setFrameOrigin(NSPoint(x: w - pad - closeBtn.frame.width, y: y))
        y += closeBtn.frame.height + 8

        stateLabel.sizeToFit()
        stateLabel.frame = NSRect(x: pad, y: y, width: inner, height: stateLabel.frame.height)
        y += stateLabel.frame.height + 2
        wrap(reasonLabel)
        let rs: CGFloat = 132
        ring.frame = NSRect(x: (w - rs) / 2, y: y, width: rs, height: rs)
        y += rs + 10
        // big button, then the small ones in a row
        let big = !startBtn.isHidden ? startBtn : resumeBtn
        big.frame = NSRect(x: pad, y: y, width: inner, height: big.frame.height)
        let other = big === startBtn ? resumeBtn : startBtn
        other.frame = big.frame
        if !startBtn.isHidden || !resumeBtn.isHidden { y += big.frame.height + 8 }
        var x = pad
        for b in [pauseBtn, stopBtn, testBtn] where !b.isHidden {
            b.setFrameOrigin(NSPoint(x: x, y: y))
            x += b.frame.width + 8
        }
        if x > pad { y += pauseBtn.frame.height + 10 }
        wrap(noticeLabel, gap: 10)
        wrap(queueLabel, gap: 10)

        // stats, two by two
        let colW = inner / 2
        for i in 0..<4 {
            let cx = pad + CGFloat(i % 2) * colW
            let ry = y + CGFloat(i / 2) * (statKeys[0].frame.height + statVals[0].frame.height + 8)
            statKeys[i].sizeToFit(); statVals[i].sizeToFit()
            statKeys[i].frame = NSRect(x: cx, y: ry, width: colW - 6, height: statKeys[i].frame.height)
            statVals[i].frame = NSRect(x: cx, y: ry + statKeys[i].frame.height, width: colW - 6, height: statVals[i].frame.height)
        }
        y += 2 * (statKeys[0].frame.height + statVals[0].frame.height + 8) + 2
        wrap(sessionLabel)
        x = pad
        for b in [revealBtn, reviewBtn] where !b.isHidden {
            b.setFrameOrigin(NSPoint(x: x, y: y))
            x += b.frame.width + 8
        }
        y += reviewBtn.frame.height + 16

        // interval
        ivTitle.sizeToFit()
        put(ivTitle)
        y += ivTitle.frame.height + 6
        put(ivField)
        ivUnit.sizeToFit()
        ivUnit.setFrameOrigin(NSPoint(x: pad + ivField.frame.width + 8, y: y + (ivField.frame.height - ivUnit.frame.height) / 2))
        ivApply.setFrameOrigin(NSPoint(x: ivUnit.frame.maxX + 8, y: y + (ivField.frame.height - ivApply.frame.height) / 2))
        y += max(ivField.frame.height, ivUnit.frame.height) + 6
        wrap(ivMin, gap: 2)
        wrap(ivEst, gap: 14)

        // work it out for me
        planHeader.frame = NSRect(x: pad - 2, y: y, width: inner, height: planHeader.preferredHeight)
        y += planHeader.frame.height + 6
        let planViews: [NSView] = [planNote, planVideo, planVideoUnit, planFps, planShoot, planShootUnit, planResult, planUse]
        for v in planViews { v.isHidden = !openPlan }
        if openPlan {
            wrap(planNote)
            planVideoUnit.sizeToFit()
            put(planVideoUnit)
            planVideo.setFrameOrigin(NSPoint(x: planVideoUnit.frame.maxX + 8, y: y + (planVideoUnit.frame.height - planVideo.frame.height) / 2))
            y += max(planVideoUnit.frame.height, planVideo.frame.height) + 6
            planFps.sizeToFit()
            put(planFps)
            y += planFps.frame.height + 6
            planShootUnit.sizeToFit()
            put(planShootUnit)
            planShoot.setFrameOrigin(NSPoint(x: planShootUnit.frame.maxX + 8, y: y + (planShootUnit.frame.height - planShoot.frame.height) / 2))
            y += max(planShootUnit.frame.height, planShoot.frame.height) + 6
            wrap(planResult)
            put(planUse)
            y += planUse.frame.height + 14
        }

        // schedule
        schedHeader.frame = NSRect(x: pad - 2, y: y, width: inner, height: schedHeader.preferredHeight)
        y += schedHeader.frame.height + 6
        let stopMode = stopSeg.selected ?? "manual"
        var schedViews: [NSView] = [startSeg, startAt, stopSeg, stopFrames, stopFramesUnit, stopHours, stopHoursUnit, stopAt,
                                    winCheck, addWin, schedSummary, schedLock]
        schedViews += dayBtns as [NSView]
        for r in winRows { schedViews += [r.0, r.1, r.2] as [NSView] }
        for v in schedViews { v.isHidden = !openSchedule }
        if openSchedule {
            if active { wrap(schedLock) } else { schedLock.isHidden = true }
            startSeg.sizeToFit()
            put(startSeg)
            y += startSeg.frame.height + 6
            startAt.isHidden = startSeg.selected != "at"
            if !startAt.isHidden { put(startAt, x: pad + 12); y += startAt.frame.height + 6 }
            stopSeg.sizeToFit()
            put(stopSeg)
            y += stopSeg.frame.height + 6
            stopFrames.isHidden = stopMode != "frames"
            stopFramesUnit.isHidden = stopFrames.isHidden
            stopHours.isHidden = stopMode != "duration"
            stopHoursUnit.isHidden = stopHours.isHidden
            stopAt.isHidden = stopMode != "at"
            for (f, u) in [(stopFrames, stopFramesUnit), (stopHours, stopHoursUnit)] where !f.isHidden {
                put(f, x: pad + 12)
                u.sizeToFit()
                u.setFrameOrigin(NSPoint(x: f.frame.maxX + 6, y: y + (f.frame.height - u.frame.height) / 2))
                y += f.frame.height + 6
            }
            if !stopAt.isHidden { put(stopAt, x: pad + 12); y += stopAt.frame.height + 6 }
            winCheck.sizeToFit()
            put(winCheck)
            y += winCheck.frame.height + 6
            let winOn = winCheck.isOn
            for r in winRows { r.0.isHidden = !winOn; r.1.isHidden = !winOn; r.2.isHidden = !winOn }
            for b in dayBtns { b.isHidden = !winOn }
            addWin.isHidden = !winOn
            if winOn {
                for r in winRows {
                    put(r.0, x: pad + 12)
                    r.1.setFrameOrigin(NSPoint(x: r.0.frame.maxX + 16, y: y))
                    r.2.setFrameOrigin(NSPoint(x: r.1.frame.maxX + 8, y: y + (r.0.frame.height - r.2.frame.height) / 2))
                    r.2.isHidden = winRows.count < 2 || !winOn
                    y += r.0.frame.height + 4
                }
                put(addWin, x: pad + 12)
                y += addWin.frame.height + 6
                x = pad + 12
                for b in dayBtns {
                    b.sizeToFit()
                    b.setFrameOrigin(NSPoint(x: x, y: y))
                    x += b.frame.width + 4
                }
                y += (dayBtns.first?.frame.height ?? 20) + 6
            }
            wrap(schedSummary, gap: 14)
        }

        // folder
        folderHeader.frame = NSRect(x: pad - 2, y: y, width: inner, height: folderHeader.preferredHeight)
        y += folderHeader.frame.height + 6
        for v in [destLabel, chooseBtn, sameBtn, nameField, folderPreview, diskLabel] as [NSView] { v.isHidden = !openFolder }
        if openFolder {
            destLabel.sizeToFit()
            destLabel.frame = NSRect(x: pad, y: y, width: inner, height: destLabel.frame.height)
            y += destLabel.frame.height + 4
            put(chooseBtn)
            sameBtn.setFrameOrigin(NSPoint(x: chooseBtn.frame.maxX + 8, y: y))
            y += chooseBtn.frame.height + 8
            nameField.setFrameSize(NSSize(width: inner, height: nameField.frame.height))
            put(nameField)
            y += nameField.frame.height + 4
            wrap(folderPreview, gap: 4)
            wrap(diskLabel, gap: 14)
        }

        // activity
        actTitle.sizeToFit()
        put(actTitle)
        actTitle.isHidden = activity.isEmpty
        if !activity.isEmpty {
            y += actTitle.frame.height + 4
            wrap(actLabel, gap: 12)
        } else {
            actLabel.isHidden = true
        }
        content.frame = NSRect(x: 0, y: 0, width: w, height: max(y + 8, bounds.height))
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
        for l in [ivTitle, actTitle] { l.font = t.font(-1, bold: true); l.textColor = t.dim }
        stateLabel.font = t.font(4, bold: true)
        for l in [reasonLabel, ivMin, ivEst, planNote, planResult, schedSummary, schedLock, folderPreview, diskLabel, actLabel, sessionLabel] {
            l.font = t.font(-1)
            l.textColor = t.dim
        }
        sessionLabel.textColor = t.text
        for l in [noticeLabel, queueLabel] { l.font = t.font(-1) }
        destLabel.font = t.font(-1)
        destLabel.textColor = t.text
        for l in [stopFramesUnit, stopHoursUnit] { l.font = t.font(-1); l.textColor = t.dim }
        for k in statKeys { k.font = t.font(-1.5); k.textColor = t.dim }
        for v in statVals { v.font = t.monoDigits(1) }
        var fields: [NSTextField] = [ivField, planVideo, planShoot, startAt, stopFrames, stopHours, stopAt, nameField]
        for r in winRows { fields += [r.0, r.1] }
        for f in fields {
            f.font = t.font(-0.5)
            f.appearance = t.appearance
            f.sizeToFit()
        }
        ivField.setFrameSize(NSSize(width: 70, height: ivField.frame.height))
        for f in [planVideo, planShoot] { f.setFrameSize(NSSize(width: 70, height: f.frame.height)) }
        for f in [startAt, stopAt] { f.setFrameSize(NSSize(width: 150, height: f.frame.height)) }
        for f in [stopFrames, stopHours] { f.setFrameSize(NSSize(width: 80, height: f.frame.height)) }
        for r in winRows { for f in [r.0, r.1] { f.setFrameSize(NSSize(width: 64, height: f.frame.height)) } }
        for s in [ivUnit, planVideoUnit, planFps, planShootUnit, startSeg, stopSeg] { s.sizeToFit(); s.needsDisplay = true }
        winCheck.sizeToFit()
        for v in [planHeader, schedHeader, folderHeader, ring] as [NSView] { v.needsDisplay = true }
        scroll.appearance = t.appearance
        refreshTexts()
        relayout()
    }

    /// The 4 Hz clock for the countdown, only while the pane is shown.
    func setTicking(_ on: Bool) {
        timer?.invalidate()
        timer = nil
        if on {
            let tm = Timer(timeInterval: 0.25, repeats: true) { [weak self] _ in self?.refreshTexts() }
            RunLoop.main.add(tm, forMode: .commonModes)
            timer = tm
        }
    }
}

// MARK: - the window's side of TimeLapse Mode

extension ShootingController {
    /// While a timelapse is taking frames, Snap's own shutter (and the things
    /// that would get in its way) wait. Returns true if the action must wait.
    func tlBlocks(_ message: String) -> Bool {
        if tlPane.running {
            setCaptureState(message)
            return true
        }
        return false
    }

    func setTimeLapseMode(_ on: Bool) {
        if on == tlOn { return }
        if on && wlOn { setWirelessMode(false) }   // one mode at a time
        if !on && tlPane.isActive {
            setCaptureState("Stop the timelapse before leaving TimeLapse Mode.")
            tlPane.note("warn", "Stop the timelapse before leaving TimeLapse Mode.")
            return
        }
        tlOn = on
        tlBtn.isOn = on
        Prefs.set("lastMode", on ? "timelapse" : "none")
        send(["type": "tl_mode", "on": on])
        if on { send(["type": "tl_hello"]) }
        tlPane.setTicking(on)
        if on { tlPane.applyTheme() }
        layoutAll(animated: false)
        setCaptureState(on ? "TimeLapse Mode: set the interval, take a TEST SHOT, then START TIMELAPSE" : "TimeLapse Mode off")
    }

    func openTimeLapseReview() {
        if tlReview == nil { tlReview = TimeLapseReviewController(ctl: self) }
        tlReview?.show()
    }

    func timeLapseEvent(_ type: String, _ e: JSONDict) {
        switch type {
        case "tl_state":
            let state = J.str(e["state"]) ?? "idle"
            let active = state == "armed" || state == "shooting" || state == "waiting" || state == "paused"
            if active && !tlOn { setTimeLapseMode(true) }      // e.g. carried on by itself after a crash
            if let offer = J.dict(e["resumeOffer"]) {
                askResume(offer)
            } else if tlResumeAsked {
                tlResumeAsked = false
                if confirm.isOpen && confirm.titleLabel.stringValue == TimeLapsePane.resumeTitle { confirm.finish(false) }
            }
            tlPane.handle(e)
            tlBtn.stateColor = state == "shooting" ? Theme.shared.ready : (state == "paused" ? Theme.shared.warn : nil)
            tlReview?.handle(e)
        case "tl_sessions", "tl_review", "tl_import_progress", "tl_export_started", "tl_export_progress",
             "tl_export_done", "tl_frame", "tl_frames":
            tlReview?.handle(e)
        case "tl_notice":
            tlPane.handle(e)
            tlReview?.handle(e)
            if !tlOn { setCaptureState(J.str(e["text"]) ?? "") }
        case "tl_test_frame":
            break   // the test shot shows like any Snap shot
        default:
            tlPane.handle(e)
        }
    }

    private func askResume(_ offer: JSONDict) {
        if tlResumeAsked { return }
        tlResumeAsked = true
        if !tlOn { setTimeLapseMode(true) }
        let name = J.str(offer["name"]) ?? "A timelapse"
        let frames = J.int(offer["frames"]) ?? 0
        var text = "“\(name)”: \(TL.int(frames)) frames so far, \(J.str(offer["schedule"]) ?? "")."
        text += J.bool(offer["crashed"]) ? " Snap stopped unexpectedly while it was running." : " Snap was quit while it was on."
        if J.num(offer["autoAt"]) != nil { text += " It carries on by itself in under a minute unless you choose Cancel." }
        confirm.ask(title: TimeLapsePane.resumeTitle, text: text, ok: "RESUME") { [weak self] yes in
            guard let me = self, me.tlResumeAsked else { return }
            me.tlResumeAsked = false
            me.send(["type": yes ? "tl_resume_session" : "tl_dismiss_resume"])
        }
    }
}

extension TimeLapsePane {
    static let resumeTitle = "Carry on with the timelapse?"
}
