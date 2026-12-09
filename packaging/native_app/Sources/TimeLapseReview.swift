// TimeLapse Mode (5.3): REVIEW & EXPORT window. Pick a timelapse (or import
// a folder of photos the camera shot on its own), play it, keep every Nth
// frame / a range / aim for a video length, then export a video or a
// numbered JPEG sequence. Frames are never changed or deleted.

import AppKit

final class TLReviewWindow: NSWindow {
    weak var owner: TimeLapseReviewController?
    override func keyDown(with event: NSEvent) {
        if let o = owner, !(firstResponder is NSText), o.key(event) { return }
        super.keyDown(with: event)
    }
}

/// The player picture (aspect fit on the stage colour).
final class TLPlayerView: FlippedView {
    var image: CGImage? { didSet { needsDisplay = true } }
    var message = "" { didSet { if message != oldValue { needsDisplay = true } } }
    var info = "" { didSet { if info != oldValue { needsDisplay = true } } }
    override func draw(_ dirtyRect: NSRect) {
        let t = Theme.shared
        t.stage.setFill()
        NSBezierPath(rect: bounds).fill()
        if let img = image, img.width > 0, img.height > 0, let cg = NSGraphicsContext.current?.cgContext {
            let iw = CGFloat(img.width), ih = CGFloat(img.height)
            let s = min(bounds.width / iw, bounds.height / ih)
            let w = iw * s, h = ih * s
            let r = NSRect(x: (bounds.width - w) / 2, y: (bounds.height - h) / 2, width: w, height: h)
            cg.saveGState()
            cg.translateBy(x: 0, y: r.maxY + r.minY)   // flipped view: draw the picture the right way up
            cg.scaleBy(x: 1, y: -1)
            cg.interpolationQuality = .high
            cg.draw(img, in: r)
            cg.restoreGState()
        }
        let f = t.font(-1)
        if !info.isEmpty {
            let ts = textSize(info, f)
            let r = NSRect(x: 12, y: bounds.height - ts.height - 18, width: ts.width + 14, height: ts.height + 6)
            NSColor.black.withAlphaComponent(0.6).setFill()
            NSBezierPath(roundedRect: r, xRadius: 5, yRadius: 5).fill()
            drawText(info, in: r, font: f, color: .white)
        }
        if !message.isEmpty {
            let mf = t.font(1)
            let ts = textSize(message, mf)
            let r = NSRect(x: (bounds.width - ts.width) / 2 - 12, y: bounds.height / 2 - ts.height / 2 - 6,
                           width: ts.width + 24, height: ts.height + 12)
            NSColor.black.withAlphaComponent(image == nil ? 0 : 0.6).setFill()
            NSBezierPath(roundedRect: r, xRadius: 6, yRadius: 6).fill()
            drawText(message, in: r, font: mf, color: image == nil ? t.dim : .white)
        }
    }
}

/// A thin progress bar.
final class TLProgress: FlippedView {
    var fraction: CGFloat = 0 { didSet { needsDisplay = true } }
    override func draw(_ dirtyRect: NSRect) {
        let t = Theme.shared
        let r = bounds.insetBy(dx: 0.5, dy: 0.5)
        t.border.setFill()
        NSBezierPath(roundedRect: r, xRadius: r.height / 2, yRadius: r.height / 2).fill()
        let w = r.width * clamp(fraction, 0, 1)
        if w > 1 {
            t.accent.setFill()
            NSBezierPath(roundedRect: NSRect(x: r.minX, y: r.minY, width: max(r.height, w), height: r.height),
                         xRadius: r.height / 2, yRadius: r.height / 2).fill()
        }
    }
}

final class TimeLapseReviewController: NSObject, NSWindowDelegate {
    weak var ctl: ShootingController?
    let window: TLReviewWindow
    private let root = ColorView()
    private let leftScroll = NSScrollView()
    private let left = FlippedView()
    private let player = TLPlayerView()
    private let bar = ColorView()

    // player bar
    private let playBtn = ThemedButton("PLAY", style: .mini, tip: "Play / pause (Space)")
    private let scrub = NSSlider(value: 0, minValue: 0, maxValue: 1, target: nil, action: nil)
    private let timeLabel = NSTextField.themedLabel("", dim: true, delta: -1)
    private let loopCheck = ThemedCheck("Loop", on: true)

    // session
    private let sTitle = NSTextField.themedLabel("TIMELAPSE", dim: true, bold: true)
    private let sessionPopup = NSPopUpButton(frame: .zero, pullsDown: false)
    private let refreshBtn = ThemedButton("REFRESH", icon: .refresh, style: .mini, tip: "Look for timelapses again")
    private let sessionInfo = TL.wrapping()
    private let importBtn = ThemedButton("IMPORT PHOTOS SHOT BY THE CAMERA…", icon: .folder, style: .mini,
                                         tip: "A timelapse the camera shot on its own: pick the folder copied off the card, or the card's DCIM folder")
    private let importNote = TL.wrapping("Sub-folders (100ND810, 101ND810…) are included and photos are put in the order they were taken. Nothing in that folder is changed.")
    private let importProgress = TL.wrapping()

    // aim for a length
    private let aTitle = NSTextField.themedLabel("AIM FOR A VIDEO LENGTH", dim: true, bold: true)
    private let targetField = TL.field(placeholder: "—", width: 70)
    private let targetUnit = ThemedSegmented(label: nil, items: [
        ThemedSegmented.Item(key: "1", title: "SEC", tip: "seconds"),
        ThemedSegmented.Item(key: "60", title: "MIN", tip: "minutes"),
    ])
    private let exactCheck = ThemedCheck("Exact length (spread the frames evenly)", on: false)
    private let targetResult = TL.wrapping("Type a length and Snap works out which frames to leave out (at the export frame rate).")

    // frames to use
    private let fTitle = NSTextField.themedLabel("FRAMES TO USE", dim: true, bold: true)
    private let everySeg = ThemedSegmented(label: "KEEP", items: [
        ThemedSegmented.Item(key: "1", title: "ALL", tip: "Every frame"),
        ThemedSegmented.Item(key: "2", title: "2ND", tip: "Every 2nd frame"),
        ThemedSegmented.Item(key: "3", title: "3RD", tip: "Every 3rd frame"),
        ThemedSegmented.Item(key: "4", title: "4TH", tip: "Every 4th frame"),
        ThemedSegmented.Item(key: "6", title: "6TH", tip: "Every 6th frame"),
        ThemedSegmented.Item(key: "10", title: "10TH", tip: "Every 10th frame"),
    ])
    private let everyField = TL.field("1", placeholder: "1", width: 60)
    private let everyLabel = NSTextField.themedLabel("or every Nth frame:", dim: true, delta: -1)
    private let firstField = TL.field(placeholder: "first", width: 70)
    private let lastField = TL.field(placeholder: "last", width: 70)
    private let rangeLabel = NSTextField.themedLabel("FROM FRAME", dim: true, delta: -1.5, bold: true)
    private let toLabel = NSTextField.themedLabel("TO", dim: true, delta: -1.5, bold: true)
    private let inBtn = ThemedButton("START HERE", style: .mini, tip: "Start at the frame on screen (I)")
    private let outBtn = ThemedButton("END HERE", style: .mini, tip: "End at the frame on screen (O)")
    private let allBtn = ThemedButton("ALL FRAMES", style: .mini, tip: "Use the whole timelapse")
    private let framesNote = TL.wrapping("Frames are never deleted — this only chooses what goes into the video, so the result plays faster.")
    private let framesResult = TL.wrapping("", dim: false)

    // export
    private let xTitle = NSTextField.themedLabel("EXPORT", dim: true, bold: true)
    private let formatPopup = NSPopUpButton(frame: .zero, pullsDown: false)
    private let fpsSeg = ThemedSegmented(label: "FPS", items: [
        ThemedSegmented.Item(key: "24", title: "24", tip: "24 frames per second"),
        ThemedSegmented.Item(key: "25", title: "25", tip: "25 frames per second"),
        ThemedSegmented.Item(key: "30", title: "30", tip: "30 frames per second"),
        ThemedSegmented.Item(key: "50", title: "50", tip: "50 frames per second"),
        ThemedSegmented.Item(key: "60", title: "60", tip: "60 frames per second"),
    ])
    private let sizeSeg = ThemedSegmented(label: "SIZE", items: [
        ThemedSegmented.Item(key: "uhd", title: "4K", tip: "3840 wide"),
        ThemedSegmented.Item(key: "hd", title: "HD", tip: "1920 wide"),
        ThemedSegmented.Item(key: "full", title: "FULL", tip: "The photos' own size"),
    ])
    private let shapeSeg = ThemedSegmented(label: "SHAPE", items: [
        ThemedSegmented.Item(key: "keep", title: "KEEP THE PHOTO'S", tip: "Keep the photo's shape"),
        ThemedSegmented.Item(key: "crop", title: "CROP 16:9", tip: "Crop to 16:9 (choose which part below)"),
    ])
    private let cropSlider = NSSlider(value: 0.5, minValue: 0, maxValue: 1, target: nil, action: nil)
    private let cropTop = NSTextField.themedLabel("TOP", dim: true, delta: -1.5, bold: true)
    private let cropBottom = NSTextField.themedLabel("BOTTOM", dim: true, delta: -1.5, bold: true)
    private let deflickerCheck = ThemedCheck("Deflicker (smooth brightness jumps)", on: false)
    private let rawCheck = ThemedCheck("Also copy the RAW files", on: false)
    private let seqNote = TL.wrapping("The kept frames are copied as 000001.jpg, 000002.jpg… — ready for Premiere, After Effects, DaVinci Resolve or LRTimelapse.")
    private let exSummary = TL.wrapping("", dim: false)
    private let exportBtn = ThemedButton("EXPORT VIDEO", icon: .timelapse, style: .primary, tip: "Make the video (or the JPEG sequence)")
    private let progress = TLProgress()
    private let progressLabel = NSTextField.themedLabel("", dim: true, delta: -1)
    private let cancelBtn = ThemedButton("CANCEL", style: .mini, tip: "Stop the export")
    private let exResult = TL.wrapping("", dim: false)
    private let exRevealBtn = ThemedButton("SHOW IN FINDER", icon: .folder, style: .mini, tip: "Show the export")
    private let exNote = TL.wrapping("Exports are saved in an “Exports” folder inside the timelapse's folder.")

    // data
    private var sessions: [JSONDict] = []
    private var sid = ""
    private var name = ""
    private var frames: [JSONDict] = []       // n, t, name, hasJpeg, hasRaw
    private var kept: [Int] = []
    private var every: Double = 1
    private var first: Int?
    private var last: Int?
    private var target: Double?
    private var picW = 0, picH = 0
    private var idx = 0
    private var playing = false
    private var timer: Timer?
    private var cache: [Int: CGImage] = [:]
    private var loading = Set<Int>()
    private var exporting = false
    private var exportPath = ""
    private var wantSession = ""             // folder to select when the list arrives
    private var openedOnce = false

    init(ctl: ShootingController) {
        self.ctl = ctl
        window = TLReviewWindow(contentRect: NSRect(x: 0, y: 0, width: 1180, height: 760),
                                styleMask: [.titled, .closable, .miniaturizable, .resizable],
                                backing: .buffered, defer: false)
        super.init()
        window.owner = self
        window.title = "Snap — TimeLapse Review & Export"
        window.isReleasedWhenClosed = false
        window.minSize = NSSize(width: 900, height: 560)
        window.delegate = self
        _ = window.setFrameAutosaveName(NSWindow.FrameAutosaveName(rawValue: "SnapTimeLapseReview"))
        root.fill = { Theme.shared.bg }
        window.contentView = root
        build()
        NotificationCenter.default.addObserver(self, selector: #selector(themeChanged(_:)), name: Theme.changed, object: nil)
        applyTheme()
    }

    @objc private func themeChanged(_ n: Notification) { applyTheme() }

    func show() {
        let first = !window.isVisible
        if first && !window.setFrameUsingName(NSWindow.FrameAutosaveName(rawValue: "SnapTimeLapseReview")) { window.center() }
        window.makeKeyAndOrderFront(nil)
        if first { DispatchQueue.main.async { [weak self] in _ = self?.window.makeFirstResponder(nil) } }   // keys go to the player
        if let s = J.dict(ctl?.tlPane.st["session"]), let f = J.str(s["folder"]), !openedOnce { wantSession = f }
        openedOnce = true
        ctl?.send(["type": "tl_list_sessions"])
    }

    func windowWillClose(_ notification: Notification) {
        pause()
    }

    // MARK: building

    private func build() {
        leftScroll.drawsBackground = false
        leftScroll.hasVerticalScroller = true
        leftScroll.autohidesScrollers = true
        leftScroll.scrollerStyle = .overlay
        leftScroll.borderType = .noBorder
        leftScroll.documentView = left
        for v in [leftScroll, player, bar] as [NSView] { root.addSubview(v) }
        bar.borderEdges = [.minY]
        for v in [playBtn, scrub, timeLabel, loopCheck] as [NSView] { bar.addSubview(v) }
        let views: [NSView] = [sTitle, sessionPopup, refreshBtn, sessionInfo, importBtn, importNote, importProgress,
                               aTitle, targetField, targetUnit, exactCheck, targetResult,
                               fTitle, everySeg, everyLabel, everyField, rangeLabel, firstField, toLabel, lastField,
                               inBtn, outBtn, allBtn, framesNote, framesResult,
                               xTitle, formatPopup, fpsSeg, sizeSeg, shapeSeg, cropTop, cropSlider, cropBottom,
                               deflickerCheck, rawCheck, seqNote, exSummary, exportBtn, progress, progressLabel, cancelBtn,
                               exResult, exRevealBtn, exNote]
        for v in views { left.addSubview(v) }
        let formats: [(String, String)] = [("prores422hq", "ProRes 422 HQ (.mov) — best for editing"),
                                           ("prores422", "ProRes 422 (.mov)"),
                                           ("h265", "H.265 / HEVC (.mp4) — small, high quality"),
                                           ("h264", "H.264 (.mp4) — plays everywhere"),
                                           ("jpegseq", "Numbered JPEG sequence (folder)")]
        for (k, title) in formats {
            formatPopup.addItem(withTitle: title)
            formatPopup.lastItem?.representedObject = k
        }
        let fmt = Prefs.str("tlx.format") ?? "prores422hq"
        if let i = formats.index(where: { $0.0 == fmt }) { formatPopup.selectItem(at: i) }
        fpsSeg.selected = Prefs.str("tlx.fps") ?? "24"
        sizeSeg.selected = Prefs.str("tlx.size") ?? "uhd"
        shapeSeg.selected = Prefs.str("tlx.frame") ?? "keep"
        deflickerCheck.isOn = Prefs.bool("tlx.deflicker", false)
        rawCheck.isOn = Prefs.bool("tlx.withRaw", false)
        targetUnit.selected = "1"
        everySeg.selected = "1"
        cropSlider.doubleValue = 0.5
        progress.isHidden = true
        progressLabel.isHidden = true
        cancelBtn.isHidden = true
        exRevealBtn.isHidden = true
        sessionPopup.target = self
        sessionPopup.action = #selector(sessionChosen(_:))
        formatPopup.target = self
        formatPopup.action = #selector(formatChosen(_:))
        scrub.target = self
        scrub.action = #selector(scrubbed(_:))
        cropSlider.target = self
        cropSlider.action = #selector(cropMoved(_:))
        for f in [targetField, everyField, firstField, lastField] {
            f.target = self
            f.action = #selector(fieldDone(_:))
        }
        playBtn.onClick = { [weak self] in self?.togglePlay() }
        refreshBtn.onClick = { [weak self] in self?.ctl?.send(["type": "tl_list_sessions"]) }
        importBtn.onClick = { [weak self] in self?.chooseImport() }
        targetUnit.onSelect = { [weak self] k in self?.targetUnit.selected = k; self?.targetEdited() }
        exactCheck.onChange = { [weak self] _ in self?.applyTarget(); self?.recompute(reset: false) }
        everySeg.onSelect = { [weak self] k in
            self?.clearTarget()
            self?.setEvery(Double(k) ?? 1)
        }
        inBtn.onClick = { [weak self] in self?.setIn() }
        outBtn.onClick = { [weak self] in self?.setOut() }
        allBtn.onClick = { [weak self] in
            guard let me = self else { return }
            me.first = nil
            me.last = nil
            me.rangeChanged(reset: true)
        }
        fpsSeg.onSelect = { [weak self] k in
            self?.fpsSeg.selected = k
            Prefs.set("tlx.fps", k)
            self?.applyTarget()
            self?.recompute(reset: false)
            if self?.playing == true { self?.startTimer() }
        }
        sizeSeg.onSelect = { [weak self] k in self?.sizeSeg.selected = k; Prefs.set("tlx.size", k); self?.updateExportUi() }
        shapeSeg.onSelect = { [weak self] k in self?.shapeSeg.selected = k; Prefs.set("tlx.frame", k); self?.updateExportUi() }
        deflickerCheck.onChange = { on in Prefs.set("tlx.deflicker", on) }
        rawCheck.onChange = { [weak self] on in Prefs.set("tlx.withRaw", on); self?.updateExportUi() }
        exportBtn.onClick = { [weak self] in self?.export() }
        cancelBtn.onClick = { [weak self] in self?.ctl?.send(["type": "tl_export_cancel"]) }
        exRevealBtn.onClick = { [weak self] in
            guard let me = self, !me.exportPath.isEmpty else { return }
            me.ctl?.send(["type": "tl_reveal", "path": me.exportPath])
        }
        loopCheck.onChange = { _ in }
    }

    // MARK: keys

    func key(_ e: NSEvent) -> Bool {
        let mods = e.modifierFlags.intersection([.command, .control, .option])
        if !mods.isEmpty { return false }
        switch e.keyCode {
        case 49: togglePlay()
        case 123: pause(); step(-1)
        case 124: pause(); step(1)
        case 34: setIn()           // I
        case 31: setOut()          // O
        default: return false
        }
        return true
    }

    // MARK: engine events

    func handle(_ e: JSONDict) {
        let type = J.str(e["type"]) ?? ""
        let t = Theme.shared
        switch type {
        case "tl_sessions":
            sessions = (J.arr(e["sessions"]) ?? []).compactMap { J.dict($0) }
            let df = DateFormatter()
            df.dateFormat = "yyyy-MM-dd HH:mm"
            sessionPopup.removeAllItems()
            if sessions.isEmpty {
                sessionPopup.addItem(withTitle: "No timelapses yet in the timelapse folder")
                sessionPopup.lastItem?.representedObject = ""
            }
            for s in sessions {
                let n = J.int(s["frames"]) ?? 0
                let st = J.str(s["state"]) ?? ""
                let title = (J.str(s["name"]) ?? "?") + "  ·  \(TL.int(n)) frames" + (st == "running" ? "  ·  running" : "")
                sessionPopup.addItem(withTitle: title)
                sessionPopup.lastItem?.representedObject = J.str(s["folder"]) ?? ""
            }
            let want = !wantSession.isEmpty ? wantSession : (sid.isEmpty ? (J.str(sessions.first?["folder"]) ?? "") : "")
            if let i = sessionPopup.itemArray.index(where: { ($0.representedObject as? String) == want }), !want.isEmpty {
                sessionPopup.selectItem(at: i)
                wantSession = ""
                ctl?.send(["type": "tl_open_session", "folder": want])
            } else if !sid.isEmpty, let cur = currentFolder,
                      let i = sessionPopup.itemArray.index(where: { ($0.representedObject as? String) == cur }) {
                sessionPopup.selectItem(at: i)
            }
            relayout()
        case "tl_review":
            pause()
            sid = J.str(e["sid"]) ?? ""
            name = J.str(e["name"]) ?? ""
            currentFolder = J.str(e["folder"])
            frames = (J.arr(e["frames"]) ?? []).compactMap { J.dict($0) }
            picW = J.int(e["width"]) ?? 0
            picH = J.int(e["height"]) ?? 0
            cache = [:]
            loading = []
            first = nil
            last = nil
            exportPath = ""
            exRevealBtn.isHidden = true
            exResult.stringValue = ""
            var info = "\(TL.int(frames.count)) frames"
            if let sch = J.str(e["schedule"]), !sch.isEmpty { info += " · " + sch }
            if J.bool(e["running"]) { info += " · still running (new frames are added as they come in)" }
            if J.bool(e["imported"]), let ii = J.dict(e["importInfo"]) {
                if let iv = J.num(ii["interval"]) { info += " · photos about one every \(TL.duration((iv * 10).rounded() / 10))" }
                if J.bool(ii["readOnly"]) { info += " · that folder can't be written to, so exports go next to your timelapses" }
            }
            sessionInfo.stringValue = info
            importProgress.stringValue = ""
            if let folder = currentFolder,
               let i = sessionPopup.itemArray.index(where: { ($0.representedObject as? String) == folder }) {
                sessionPopup.selectItem(at: i)
            } else if let folder = currentFolder {
                sessionPopup.addItem(withTitle: name + "  ·  \(TL.int(frames.count)) photos (imported)")
                sessionPopup.lastItem?.representedObject = folder
                sessionPopup.select(sessionPopup.lastItem)
            }
            if target != nil { applyTarget() }
            recompute(reset: true)
        case "tl_frame":
            guard J.str(e["sid"]) == sid, let f = J.dict(e["frame"]), let n = J.int(f["n"]) else { return }
            if let i = frames.index(where: { J.int($0["n"]) == n }) { frames[i] = f } else { frames.append(f) }
            if target != nil { applyTarget() }
            recompute(reset: false)
        case "tl_import_progress":
            if let err = J.str(e["error"]) {
                importProgress.stringValue = err == "no photos" ? "No photos (JPEG or NEF) found in that folder." : "Couldn't read that folder: \(err)"
                importProgress.textColor = t.error
            } else {
                let done = J.int(e["done"]) ?? 0, total = J.int(e["total"]) ?? 0
                importProgress.stringValue = total > 0 ? "Reading the photos' times… \(TL.int(done)) of \(TL.int(total))" : "Looking for photos…"
                importProgress.textColor = t.dim
            }
            relayout()
        case "tl_export_started":
            exporting = true
            progress.fraction = 0
            progressLabel.stringValue = "Starting…"
            exResult.stringValue = ""
            exRevealBtn.isHidden = true
            updateExportUi()
        case "tl_export_progress":
            let done = J.int(e["done"]) ?? 0, total = max(1, J.int(e["total"]) ?? 1)
            progress.fraction = CGFloat(done) / CGFloat(total)
            var text = (J.str(e["stage"]) == "copying" ? "Copying" : "Encoding") + " frame \(TL.int(done)) of \(TL.int(total))"
            if let eta = J.num(e["eta"]) { text += " — about \(TL.duration(eta)) left" }
            progressLabel.stringValue = text
        case "tl_export_done":
            exporting = false
            let ok = J.bool(e["ok"])
            var text = J.str(e["message"]) ?? ""
            let notes = J.strings(e["notes"])
            if !notes.isEmpty { text += "\n" + notes.joined(separator: "\n") }
            exResult.stringValue = (ok ? "✓ " : "") + text
            exResult.textColor = ok ? t.ready : (J.bool(e["cancelled"]) ? t.dim : t.error)
            exportPath = ok ? (J.str(e["path"]) ?? "") : ""
            exRevealBtn.isHidden = exportPath.isEmpty
            updateExportUi()
        case "tl_notice":
            if window.isVisible, J.str(e["level"]) == "error" {
                exResult.stringValue = J.str(e["text"]) ?? ""
                exResult.textColor = t.error
                relayout()
            }
        default:
            break
        }
    }

    private var currentFolder: String?

    // MARK: choosing

    @objc private func sessionChosen(_ sender: NSPopUpButton) {
        guard let f = sender.selectedItem?.representedObject as? String, !f.isEmpty else { return }
        ctl?.send(["type": "tl_open_session", "folder": f])
    }

    private func chooseImport() {
        let p = NSOpenPanel()
        p.canChooseDirectories = true
        p.canChooseFiles = false
        p.allowsMultipleSelection = false
        p.prompt = "Import"
        p.message = "Choose the folder of photos the camera shot (copied off the card, or the card's DCIM folder)."
        p.beginSheetModal(for: window) { [weak self] r in
            guard r == NSApplication.ModalResponse.OK, let u = p.url, let me = self else { return }
            me.importProgress.stringValue = "Looking for photos…"
            me.relayout()
            me.ctl?.send(["type": "tl_open_session", "folder": u.path])
        }
    }

    @objc private func formatChosen(_ sender: NSPopUpButton) {
        Prefs.set("tlx.format", format)
        updateExportUi()
        relayout()
    }

    private var format: String { return (formatPopup.selectedItem?.representedObject as? String) ?? "prores422hq" }
    private var fps: Double { return Double(fpsSeg.selected ?? "24") ?? 24 }

    @objc private func fieldDone(_ sender: NSTextField) {
        if TL.returnPressed() { DispatchQueue.main.async { [weak self] in _ = self?.window.makeFirstResponder(nil) } }
        let v = sender.stringValue.replacingOccurrences(of: ",", with: ".").trimmingCharacters(in: .whitespaces)
        switch sender {
        case targetField:
            targetEdited()
        case everyField:
            clearTarget()
            if let n = Double(v), n >= 1 { setEvery(n.rounded()) } else { everyField.stringValue = TL.number(every) }
        case firstField:
            first = Int(v)
            if let a = first, let b = last, a > b { last = nil }
            rangeChanged(reset: true)
        case lastField:
            last = Int(v)
            if let a = first, let b = last, a > b { first = nil }
            rangeChanged(reset: false)
        default:
            break
        }
    }

    // MARK: thinning (the same rules as the exporter)

    private func inRange() -> [Int] {
        return frames.compactMap { J.int($0["n"]) }.filter { n in
            (first == nil || n >= (first ?? 0)) && (last == nil || n <= (last ?? Int.max))
        }
    }

    private func recompute(reset: Bool) {
        let sel = inRange()
        kept = []
        if abs(every - every.rounded()) < 1e-9 {
            let step = max(1, Int(every.rounded()))
            var i = 0
            while i < sel.count { kept.append(sel[i]); i += step }
        } else {
            var i = 0
            while true {
                let k = Int(floor(Double(i) * every + 1e-9))
                if k >= sel.count { break }
                kept.append(sel[k])
                i += 1
            }
        }
        if reset { idx = 0 }
        idx = clamp(idx, 0, max(0, kept.count - 1))
        firstField.stringValue = first.map { "\($0)" } ?? ""
        lastField.stringValue = last.map { "\($0)" } ?? ""
        let len = Double(kept.count) / fps
        if frames.isEmpty {
            framesResult.stringValue = ""
        } else {
            framesResult.stringValue = "\(TL.int(kept.count)) of \(TL.int(frames.count)) frames → \(clip(len)) at \(Int(fps)) fps"
                + (every > 1 ? " (\(TL.number((every * 100).rounded() / 100))× faster than using every frame)." : ".")
        }
        scrub.maxValue = Double(max(1, kept.count - 1))
        scrub.isEnabled = kept.count > 1
        updateExportUi()
        showIdx()
        relayout()
    }

    private func setEvery(_ n: Double, fromTarget: Bool = false) {
        every = clamp(fromTarget ? n : max(1, n.rounded()), 1, 1000)
        let whole = abs(every - every.rounded()) < 1e-9
        everySeg.selected = whole && ["1", "2", "3", "4", "6", "10"].contains("\(Int(every.rounded()))") ? "\(Int(every.rounded()))" : nil
        if everyField.currentEditor() == nil { everyField.stringValue = TL.number((every * 100).rounded() / 100) }
        recompute(reset: false)
    }

    private func clearTarget() {
        if target == nil { return }
        target = nil
        targetField.stringValue = ""
        targetResult.stringValue = "Type a length and Snap works out which frames to leave out (at the export frame rate)."
        targetResult.textColor = Theme.shared.dim
    }

    private func targetEdited() {
        let v = Double(targetField.stringValue.replacingOccurrences(of: ",", with: ".").trimmingCharacters(in: .whitespaces)) ?? 0
        let unit = Double(targetUnit.selected ?? "1") ?? 1
        if v > 0 {
            target = v * unit
            applyTarget()
        } else {
            target = nil
            clearTarget()
            setEvery(1)
        }
        relayout()
    }

    private func applyTarget() {
        guard let tgt = target else { return }
        let t = Theme.shared
        let have = inRange().count
        let want = max(2, Int((tgt * fps).rounded()))
        if have == 0 { return }
        if have < want {
            setEvery(1, fromTarget: true)
            let lower = [24.0, 25.0, 30.0].filter { $0 < fps && Double(have) / $0 >= tgt }
            targetResult.stringValue = "Not enough frames for \(clip(tgt)) at \(Int(fps)) fps: all \(TL.int(have)) frames give \(clip(Double(have) / fps))."
                + (lower.last.map { " At \(Int($0)) fps it would be \(clip(Double(have) / $0))." } ?? "")
            targetResult.textColor = t.warn
            return
        }
        let step = Double(have) / Double(want)
        let lo = max(1, Int(floor(step))), hi = max(1, Int(ceil(step)))
        func len(_ n: Int) -> Double { return ceil(Double(have) / Double(n)) / fps }
        let whole = abs(len(lo) - tgt) <= abs(len(hi) - tgt) ? lo : hi
        setEvery(exactCheck.isOn ? step : Double(whole), fromTarget: true)
        let got = Double(kept.count) / fps
        if exactCheck.isOn {
            targetResult.stringValue = "✓ Using \(TL.int(kept.count)) of \(TL.int(have)) frames (about 1 in \(String(format: "%.2f", step)), spread evenly) → \(clip(got)) at \(Int(fps)) fps."
        } else {
            targetResult.stringValue = "✓ Keeping every \(whole == 1 ? "" : ordinal(whole) + " ")frame → \(TL.int(kept.count)) frames = \(clip(got)) at \(Int(fps)) fps."
                + (abs(got - tgt) > max(0.2, tgt * 0.03) ? " Turn on “Exact length” to hit it exactly." : "")
        }
        targetResult.textColor = t.ready
    }

    private func ordinal(_ n: Int) -> String {
        let suffix = (n % 10 == 2 && n % 100 != 12) ? "nd" : ((n % 10 == 3 && n % 100 != 13) ? "rd" : ((n % 10 == 1 && n % 100 != 11) ? "st" : "th"))
        return "\(n)\(suffix)"
    }

    private func clip(_ sec: Double) -> String {
        if sec < 60 { return String(format: "%.1f s", sec) }
        let s = Int(sec.rounded())
        return String(format: "%d:%02d min", s / 60, s % 60)
    }

    private func rangeChanged(reset: Bool) {
        if target != nil { applyTarget() }
        recompute(reset: reset)
    }

    private func setIn() {
        guard idx < kept.count else { return }
        first = kept[idx]
        if let b = last, b < kept[idx] { last = nil }
        rangeChanged(reset: true)
    }

    private func setOut() {
        guard idx < kept.count else { return }
        let n = kept[idx]
        last = n
        if let a = first, a > n { first = nil }
        rangeChanged(reset: false)
        idx = max(0, kept.count - 1)
        showIdx()
    }

    // MARK: export

    private func outputSize() -> (Int, Int, [String])? {
        guard picW > 3, picH > 3 else { return nil }
        var bw = picW, bh = picH
        if shapeSeg.selected == "crop" {
            let r169 = Int((Double(picW) * 9 / 16).rounded())
            let ch = min(picH, r169)
            let cw = ch == r169 ? picW : Int((Double(picH) * 16 / 9).rounded())
            bw = min(cw, picW)
            bh = min(ch, picH)
        }
        var w: Int = ["uhd": 3840, "hd": 1920][sizeSeg.selected ?? "uhd"] ?? bw
        var notes: [String] = []
        if w > bw { w = bw }
        if format == "h264" && w > 4096 { w = 4096; notes.append("H.264 is limited to 4096 wide — choose H.265 or ProRes for full resolution.") }
        if format == "h265" && w > 8192 { w = 8192; notes.append("H.265 is limited to 8192 wide.") }
        func even(_ x: Double) -> Int { return max(2, Int((x / 2).rounded()) * 2) }
        return (even(Double(w)), even(Double(w) * Double(bh) / Double(bw)), notes)
    }

    private func updateExportUi() {
        let seq = format == "jpegseq"
        for v in [fpsSeg, sizeSeg, shapeSeg, deflickerCheck] as [NSView] { v.isHidden = seq }
        fpsSeg.isHidden = false      // the frame rate also sets the length shown above
        let crop = !seq && shapeSeg.selected == "crop"
        for v in [cropSlider, cropTop, cropBottom] as [NSView] { v.isHidden = !crop }
        rawCheck.isHidden = !seq
        seqNote.isHidden = !seq
        if seq {
            exSummary.stringValue = "\(TL.int(kept.count)) JPEGs\(rawCheck.isOn ? " + RAW files" : ""), renumbered from 000001."
        } else if let sz = outputSize() {
            exSummary.stringValue = "\(sz.0) × \(sz.1) · \(Int(fps)) fps · \(clip(Double(kept.count) / fps))" + (sz.2.isEmpty ? "" : " — " + sz.2.joined(separator: " "))
        } else {
            exSummary.stringValue = ""
        }
        exportBtn.title = exporting ? "EXPORTING…" : (seq ? "EXPORT FRAMES" : "EXPORT VIDEO")
        exportBtn.isEnabled = !exporting && kept.count >= 2
        progress.isHidden = !exporting
        progressLabel.isHidden = !exporting
        cancelBtn.isHidden = !exporting
        relayout()
    }

    private func export() {
        guard !sid.isEmpty, !exporting, kept.count >= 2 else { return }
        window.makeFirstResponder(nil)
        pause()
        var s: JSONDict = ["format": format, "fps": Int(fps), "size": sizeSeg.selected ?? "uhd", "frame": shapeSeg.selected ?? "keep",
                           "cropPos": cropSlider.doubleValue, "deflicker": deflickerCheck.isOn, "withRaw": rawCheck.isOn,
                           "every": every]
        if let a = first { s["first"] = a }
        if let b = last { s["last"] = b }
        ctl?.send(["type": "tl_export", "sid": sid, "settings": s])
    }

    @objc private func cropMoved(_ sender: NSSlider) { }

    // MARK: player

    private func frameURL(_ n: Int) -> String { return "/tl/\(sid)/play/\(n).jpg" }

    private func showIdx() {
        guard !kept.isEmpty else {
            player.image = nil
            player.info = ""
            player.message = sid.isEmpty ? "Choose a timelapse to review." : "No frames in that range."
            timeLabel.stringValue = ""
            return
        }
        let n = kept[idx]
        if let img = cache[n] {
            player.image = img
            player.message = ""
        } else {
            player.message = "Loading frames…"
        }
        load(n)
        prefetch()
        if scrub.currentEditor() == nil { scrub.doubleValue = Double(idx) }
        let f = frames.first(where: { J.int($0["n"]) == n })
        var info = "Frame \(n)"
        if let t = J.num(f?["t"]) {
            let df = DateFormatter()
            df.dateFormat = "EEE d MMM HH:mm:ss"
            info += " · " + df.string(from: Date(timeIntervalSince1970: t))
        }
        player.info = info
        let pos = Double(idx) / fps, total = Double(kept.count) / fps
        timeLabel.stringValue = "\(tc(pos)) / \(tc(total))   ·   \(idx + 1) of \(TL.int(kept.count))"
        layoutBar()
    }

    private func tc(_ sec: Double) -> String {
        let s = Int(sec)
        let fr = Int(((sec - Double(s)) * fps).rounded(.down))
        return String(format: "%d:%02d:%02d", s / 60, s % 60, fr)
    }

    private func load(_ n: Int) {
        if cache[n] != nil || loading.contains(n) || sid.isEmpty { return }
        loading.insert(n)
        let forSid = sid
        ImageLoader.shared.load(frameURL(n)) { [weak self] pic in
            guard let me = self else { return }
            me.loading.remove(n)
            guard me.sid == forSid, let p = pic else { return }
            me.cache[n] = p.image
            me.trimCache()
            if me.idx < me.kept.count && me.kept[me.idx] == n {
                me.player.image = p.image
                me.player.message = ""
            }
            me.prefetch()
        }
    }

    private func prefetch() {
        guard !kept.isEmpty else { return }
        var i = idx
        var asked = 0
        while asked < 48 && loading.count < 6 {
            i += 1
            if i >= kept.count {
                if !loopCheck.isOn { break }
                i = 0
            }
            if i == idx { break }
            if cache[kept[i]] == nil { load(kept[i]) }
            asked += 1
        }
    }

    private func trimCache() {
        if cache.count <= 300 { return }
        // keep the frames just ahead of the playhead; forget the rest
        var keep = Set<Int>()
        var i = idx
        for _ in 0..<200 {
            if i < kept.count { keep.insert(kept[i]) }
            i = (i + 1) % max(1, kept.count)
        }
        for k in Array(cache.keys) where !keep.contains(k) { cache.removeValue(forKey: k) }
    }

    private func step(_ d: Int) {
        guard !kept.isEmpty else { return }
        idx = clamp(idx + d, 0, kept.count - 1)
        showIdx()
    }

    @objc private func scrubbed(_ sender: NSSlider) {
        pause()
        idx = clamp(Int(sender.doubleValue.rounded()), 0, max(0, kept.count - 1))
        showIdx()
    }

    private func togglePlay() { if playing { pause() } else { play() } }

    private func play() {
        guard kept.count > 1 else { return }
        if idx >= kept.count - 1 { idx = 0 }
        playing = true
        playBtn.title = "PAUSE"
        startTimer()
        layoutBar()
    }

    private func pause() {
        playing = false
        timer?.invalidate()
        timer = nil
        playBtn.title = "PLAY"
        layoutBar()
    }

    private func startTimer() {
        timer?.invalidate()
        let tm = Timer(timeInterval: 1.0 / fps, repeats: true) { [weak self] _ in self?.tick() }
        RunLoop.main.add(tm, forMode: .commonModes)
        timer = tm
    }

    private func tick() {
        guard playing, !kept.isEmpty else { return }
        var next = idx + 1
        if next >= kept.count {
            if !loopCheck.isOn { pause(); return }
            next = 0
        }
        if cache[kept[next]] == nil {       // wait for it (never skip frames)
            player.message = "Loading frames…"
            load(kept[next])
            prefetch()
            return
        }
        idx = next
        showIdx()
    }

    // MARK: layout + theme

    func relayout() {
        let W = root.bounds.width, H = root.bounds.height
        if W < 50 { return }
        let lw: CGFloat = 360
        let barH: CGFloat = 46
        leftScroll.frame = NSRect(x: 0, y: 0, width: lw, height: H)
        player.frame = NSRect(x: lw, y: 0, width: W - lw, height: H - barH)
        bar.frame = NSRect(x: lw, y: H - barH, width: W - lw, height: barH)
        layoutBar()

        let pad: CGFloat = 16
        let inner = lw - pad * 2 - 4
        var y: CGFloat = 14
        func put(_ v: NSView, x: CGFloat = pad) { v.setFrameOrigin(NSPoint(x: x, y: y)) }
        func wrap(_ l: NSTextField, gap: CGFloat = 6) {
            let h = l.isHidden ? 0 : TL.height(l, inner)
            l.frame = NSRect(x: pad, y: y, width: inner, height: h)
            if h > 0 { y += h + gap }
        }
        func header(_ l: NSTextField) {
            l.sizeToFit()
            put(l)
            y += l.frame.height + 6
        }
        for b in [refreshBtn, importBtn, inBtn, outBtn, allBtn, cancelBtn, exRevealBtn, exportBtn] { b.sizeToFit() }
        header(sTitle)
        sessionPopup.sizeToFit()
        sessionPopup.frame = NSRect(x: pad - 3, y: y, width: inner + 6, height: sessionPopup.frame.height)
        y += sessionPopup.frame.height + 4
        put(refreshBtn)
        y += refreshBtn.frame.height + 6
        wrap(sessionInfo)
        put(importBtn)
        y += importBtn.frame.height + 4
        wrap(importNote, gap: 2)
        wrap(importProgress, gap: 4)
        y += 12

        header(aTitle)
        put(targetField)
        targetUnit.sizeToFit()
        targetUnit.setFrameOrigin(NSPoint(x: targetField.frame.maxX + 8, y: y + (targetField.frame.height - targetUnit.frame.height) / 2))
        y += max(targetField.frame.height, targetUnit.frame.height) + 6
        exactCheck.sizeToFit()
        put(exactCheck)
        y += exactCheck.frame.height + 6
        wrap(targetResult, gap: 16)

        header(fTitle)
        everySeg.sizeToFit()
        put(everySeg)
        y += everySeg.frame.height + 6
        everyLabel.sizeToFit()
        put(everyLabel)
        everyLabel.setFrameOrigin(NSPoint(x: pad, y: y + (everyField.frame.height - everyLabel.frame.height) / 2))
        everyField.setFrameOrigin(NSPoint(x: everyLabel.frame.maxX + 8, y: y))
        y += everyField.frame.height + 8
        rangeLabel.sizeToFit()
        toLabel.sizeToFit()
        rangeLabel.setFrameOrigin(NSPoint(x: pad, y: y + (firstField.frame.height - rangeLabel.frame.height) / 2))
        firstField.setFrameOrigin(NSPoint(x: rangeLabel.frame.maxX + 8, y: y))
        toLabel.setFrameOrigin(NSPoint(x: firstField.frame.maxX + 8, y: y + (firstField.frame.height - toLabel.frame.height) / 2))
        lastField.setFrameOrigin(NSPoint(x: toLabel.frame.maxX + 8, y: y))
        y += firstField.frame.height + 6
        var x = pad
        for b in [inBtn, outBtn, allBtn] {
            b.setFrameOrigin(NSPoint(x: x, y: y))
            x += b.frame.width + 8
        }
        y += inBtn.frame.height + 6
        wrap(framesNote, gap: 4)
        wrap(framesResult, gap: 16)

        header(xTitle)
        formatPopup.sizeToFit()
        formatPopup.frame = NSRect(x: pad - 3, y: y, width: inner + 6, height: formatPopup.frame.height)
        y += formatPopup.frame.height + 8
        for s in [fpsSeg, sizeSeg, shapeSeg] where !s.isHidden {
            s.sizeToFit()
            put(s)
            y += s.frame.height + 6
        }
        if !cropSlider.isHidden {
            cropTop.sizeToFit(); cropBottom.sizeToFit()
            put(cropTop, x: pad + 8)
            cropTop.setFrameOrigin(NSPoint(x: pad + 8, y: y + 2))
            cropSlider.frame = NSRect(x: cropTop.frame.maxX + 8, y: y, width: inner - cropTop.frame.width - cropBottom.frame.width - 32, height: 20)
            cropBottom.setFrameOrigin(NSPoint(x: cropSlider.frame.maxX + 8, y: y + 2))
            y += 26
        }
        for c in [deflickerCheck, rawCheck] where !c.isHidden {
            c.sizeToFit()
            put(c)
            y += c.frame.height + 6
        }
        wrap(seqNote)
        wrap(exSummary, gap: 8)
        exportBtn.frame = NSRect(x: pad, y: y, width: inner, height: exportBtn.frame.height)
        y += exportBtn.frame.height + 8
        if exporting {
            progress.frame = NSRect(x: pad, y: y, width: inner, height: 8)
            y += 14
            progressLabel.sizeToFit()
            progressLabel.frame = NSRect(x: pad, y: y, width: inner - cancelBtn.frame.width - 8, height: progressLabel.frame.height)
            cancelBtn.setFrameOrigin(NSPoint(x: pad + inner - cancelBtn.frame.width, y: y - 2))
            y += max(progressLabel.frame.height, cancelBtn.frame.height) + 6
        }
        wrap(exResult, gap: 4)
        if !exRevealBtn.isHidden {
            put(exRevealBtn)
            y += exRevealBtn.frame.height + 8
        }
        wrap(exNote, gap: 8)
        left.frame = NSRect(x: 0, y: 0, width: lw, height: max(y + 10, H))
    }

    private func layoutBar() {
        let h = bar.bounds.height, w = bar.bounds.width
        if w < 50 { return }
        playBtn.widthTemplate = "PAUSE"
        playBtn.sizeToFit()
        playBtn.setFrameOrigin(NSPoint(x: 14, y: (h - playBtn.frame.height) / 2))
        loopCheck.sizeToFit()
        loopCheck.setFrameOrigin(NSPoint(x: w - 14 - loopCheck.frame.width, y: (h - loopCheck.frame.height) / 2))
        timeLabel.sizeToFit()
        let tw = max(timeLabel.frame.width, 220)
        timeLabel.frame = NSRect(x: loopCheck.frame.minX - 14 - tw, y: (h - timeLabel.frame.height) / 2, width: tw, height: timeLabel.frame.height)
        timeLabel.alignment = .right
        let sx = playBtn.frame.maxX + 14
        scrub.frame = NSRect(x: sx, y: (h - 20) / 2, width: max(40, timeLabel.frame.minX - 14 - sx), height: 20)
    }

    func applyTheme() {
        let t = Theme.shared
        window.appearance = t.appearance
        for l in [sTitle, aTitle, fTitle, xTitle] { l.font = t.font(-1, bold: true); l.textColor = t.dim }
        for l in [sessionInfo, importNote, importProgress, targetResult, framesNote, seqNote, exNote] { l.font = t.font(-1) }
        for l in [sessionInfo, importNote, framesNote, seqNote, exNote] { l.textColor = t.dim }
        for l in [framesResult, exSummary, exResult] { l.font = t.font(-1) }
        framesResult.textColor = t.text
        exSummary.textColor = t.text
        for l in [everyLabel, timeLabel] { l.font = t.font(-1); l.textColor = t.dim }
        for l in [rangeLabel, toLabel, cropTop, cropBottom] { l.font = t.font(-1.5, bold: true); l.textColor = t.dim }
        timeLabel.font = t.monoDigits(-1)
        for f in [targetField, everyField, firstField, lastField] {
            f.font = t.font(-0.5)
            f.appearance = t.appearance
            let w = f.frame.width
            f.sizeToFit()
            f.setFrameSize(NSSize(width: max(w, 60), height: f.frame.height))
        }
        for p in [sessionPopup, formatPopup] { p.font = t.font(-0.5); p.appearance = t.appearance }
        for s in [targetUnit, everySeg, fpsSeg, sizeSeg, shapeSeg] { s.sizeToFit(); s.needsDisplay = true }
        for c in [exactCheck, deflickerCheck, rawCheck, loopCheck] { c.sizeToFit() }
        leftScroll.appearance = t.appearance
        root.needsDisplay = true
        bar.needsDisplay = true
        player.needsDisplay = true
        updateExportUi()
        showIdx()
        relayout()
    }

    func windowDidResize(_ notification: Notification) { relayout() }
}
