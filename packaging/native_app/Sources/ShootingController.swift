// The shooting window: everything the browser window did (app.js 4.9.4),
// natively. The camera engine is unchanged; this talks to it over the same
// WebSocket + HTTP endpoints.

import AppKit

// MARK: - window + root view

final class ShootingWindow: NSWindow {
    weak var ctl: ShootingController?

    override func sendEvent(_ event: NSEvent) {
        if let c = ctl {
            switch event.type {
            case .keyDown:
                if c.handleKey(event) { return }
            case .mouseMoved:
                c.mouseMoved(event)
            default:
                break
            }
        }
        super.sendEvent(event)
    }
}

final class RootView: FlippedView {
    weak var ctl: ShootingController?
    private var tracking: NSTrackingArea?

    // drop an image file (PNG with transparency) anywhere on the window: it becomes the overlay
    private func droppedImageURL(_ sender: NSDraggingInfo) -> URL? {
        let pb = sender.draggingPasteboard()
        let urls = pb.readObjects(forClasses: [NSURL.self],
                                  options: [NSPasteboard.ReadingOptionKey.urlReadingFileURLsOnly: true]) as? [URL]
        guard let u = urls?.first else { return nil }
        let ext = u.pathExtension.lowercased()
        return ShootingController.overlayTypes.contains(ext) ? u : nil
    }
    override func draggingEntered(_ sender: NSDraggingInfo) -> NSDragOperation {
        return droppedImageURL(sender) != nil ? .copy : []
    }
    override func performDragOperation(_ sender: NSDraggingInfo) -> Bool {
        guard let u = droppedImageURL(sender), let c = ctl else { return false }
        // dropped on the reference half: it becomes the reference; anywhere else: the overlay
        let p = convert(sender.draggingLocation(), from: nil)
        if c.referenceOn && c.reference.frame.contains(p) { return c.setReference(from: u) }
        return c.setOverlay(from: u)
    }

    override func setFrameSize(_ newSize: NSSize) {
        super.setFrameSize(newSize)
        ctl?.layoutAll(animated: false)
    }
    override func updateTrackingAreas() {
        if let ta = tracking { removeTrackingArea(ta) }
        let ta = NSTrackingArea(rect: .zero, options: [.mouseEnteredAndExited, .activeAlways, .inVisibleRect],
                                owner: self, userInfo: nil)
        addTrackingArea(ta)
        tracking = ta
        super.updateTrackingAreas()
    }
    override func mouseExited(with event: NSEvent) { ctl?.updateEdges(nil) }
    override func draw(_ dirtyRect: NSRect) {
        Theme.shared.stage.setFill()
        NSBezierPath(rect: dirtyRect).fill()
    }
}

/// A small drawn icon (e.g. the folder before the session name).
final class IconView: FlippedView {
    var icon: Icon
    var color: () -> NSColor = { Theme.shared.dim }
    init(_ icon: Icon) {
        self.icon = icon
        super.init(frame: .zero)
    }
    required init?(coder: NSCoder) { fatalError("not used") }
    override func hitTest(_ point: NSPoint) -> NSView? { return nil }
    override func draw(_ dirtyRect: NSRect) { Icons.draw(icon, in: bounds, color: color()) }
}

/// One edge panel's open/closed state (show after 120 ms at the edge, hide
/// 450 ms after the pointer leaves, unless pinned).
final class PanelState {
    let name: String
    let view: EdgePanel
    var pinned = false
    var hover = false
    var atEdge = false
    var open = false
    let showDelay = Delay()
    let hideDelay = Delay()
    var onOpen: (() -> Void)?
    var pinButtons: [ThemedButton] = []
    init(_ name: String, _ view: EdgePanel) {
        self.name = name
        self.view = view
    }
}

/// A new shot waiting to go on screen.
final class Arrival {
    var capture: JSONDict
    var thumb: Data?
    var preview: JSONDict?
    init(_ capture: JSONDict, _ thumb: Data?) {
        self.capture = capture
        self.thumb = thumb
    }
    var id: String { return J.str(capture["captureId"]) ?? "" }
    var capturedAt: Double { return J.num(capture["capturedAt"]) ?? 0 }
    var baseName: String { return J.str(capture["baseName"]) ?? "" }
}

enum Prefs {
    static let d = UserDefaults.standard
    static func bool(_ k: String, _ def: Bool) -> Bool { return d.object(forKey: "prefs." + k) == nil ? def : d.bool(forKey: "prefs." + k) }
    static func str(_ k: String) -> String? { return d.string(forKey: "prefs." + k) }
    static func int(_ k: String, _ def: Int) -> Int { return d.object(forKey: "prefs." + k) == nil ? def : d.integer(forKey: "prefs." + k) }
    static func set(_ k: String, _ v: Any?) {
        if let v = v { d.set(v, forKey: "prefs." + k) } else { d.removeObject(forKey: "prefs." + k) }
    }
}

// MARK: - controller

final class ShootingController: NSObject, NSWindowDelegate {
    let window: ShootingWindow
    let root = RootView()
    let conn = ServiceConnection()
    let gallery = Gallery()
    var engineVersion = ""
    var onQuitRequested: (() -> Void)?           // QUIT pressed, engine not reachable
    var onShowSettings: (() -> Void)?

    // the photo + things over it
    let photo = PhotoView()
    let reference = ReferenceView()
    let divider = SplitDivider()
    let badges = WarningBadges()
    let bracketPanel = BracketPanel()
    let loupe = LoupeView()
    let live = LiveViewOverlay()
    let feed = LiveFeed()
    let hud = HudView()
    let lvBack = ThemedButton("BACK TO LIVE VIEW", icon: .liveDot, style: .pill, tip: "Back to the live picture (L)")
    let confirm = ConfirmView()
    let quitView = QuitView()
    var handles: [String: EdgeHandle] = [:]

    // panels
    let topPanel = EdgePanel(name: "top", edges: [.maxY])
    let leftPanel = EdgePanel(name: "left", edges: [.maxX])
    let rightPanel = EdgePanel(name: "right", edges: [.minX])
    let bottomPanel = EdgePanel(name: "bottom", edges: [.minY])
    var panels: [String: PanelState] = [:]
    let leftW: CGFloat = 320
    let rightW: CGFloat = 290

    // top bar
    let statusDot = StatusDot()
    let statusText = NSTextField.themedLabel("Connecting to camera service…")
    let modelText = NSTextField.themedLabel("", dim: false)
    let batteryText = NSTextField.themedLabel("")
    let sessionIcon = IconView(.folder)
    let sessionText = NSTextField.themedLabel("")
    let versionText = NSTextField.themedLabel("")
    let timingText = NSTextField.themedLabel("")
    let retryBtn = ThemedButton("RETRY", icon: .retry, style: .mini, tip: "Try copying the files that failed again")
    let appSettingsBtn = ThemedButton("", icon: .gear, style: .mini, tip: "Settings: colours, accent, font, type size (Cmd-,)")
    let fullscreenBtn = ThemedButton("FULL SCREEN", icon: .fullScreen, style: .mini, tip: "Full screen (F)")
    let topPin = ThemedButton("PIN", icon: .pin, style: .mini, tip: "Keep this bar visible")
    let quitBtn = ThemedButton("QUIT", icon: .quit, style: .mini, tip: "Quit Snap (closes the camera connection properly)")

    // left: camera settings
    let leftTitle = NSTextField.themedLabel("CAMERA SETTINGS", dim: true, bold: true)
    let refreshBtn = ThemedButton("REFRESH", icon: .refresh, style: .mini, tip: "Re-read settings from the camera")
    let leftPin = ThemedButton("PIN", icon: .pin, style: .mini, tip: "Keep this panel visible")
    let settingsScroll = NSScrollView()
    let settingsList = CameraSettingsList(frame: NSRect(x: 0, y: 0, width: 320, height: 100))

    // right: filmstrip panel header
    let rightTitle = NSTextField.themedLabel("FILMSTRIP", dim: true, bold: true)
    let rightPin = ThemedButton("PIN", icon: .pin, style: .mini, tip: "Keep the filmstrip visible")

    // filmstrip block (bottom, or right panel)
    let stripBlock = FlippedView()
    let filterSeg = ThemedSegmented(label: nil, items: [
        ThemedSegmented.Item(key: "0", title: "All", tip: "Show every shot"),
        ThemedSegmented.Item(key: "1", title: "★1+", tip: "Only shots with 1 star or more"),
        ThemedSegmented.Item(key: "2", title: "★2+", tip: "Only shots with 2 stars or more"),
        ThemedSegmented.Item(key: "3", title: "★3+", tip: "Only shots with 3 stars or more"),
        ThemedSegmented.Item(key: "4", title: "★4", tip: "Only 4-star shots"),
    ])
    let stripSideBtn = ThemedButton("MOVE TO RIGHT", icon: .stripRight, style: .mini,
                                    tip: "Show the filmstrip as a panel on the right instead of along the bottom")
    let newSessionBtn = ThemedButton("START NEW SESSION", icon: .newSession, style: .mini,
                                     tip: "Clear the filmstrip and save new photos into a new session folder")
    let stripScroll = FilmstripScroll()
    let strip = FilmstripView()

    // controls (bottom toolbar)
    let shootBtn = ThemedButton("SHOOT", icon: .shoot, style: .primary, tip: "Take a picture (Space)")
    let lvBtn = ThemedButton("LIVE VIEW", icon: .liveView, style: .tool, tip: "Live view: the camera's live picture on screen (L)")
    let camBtn = ThemedButton("CAMERA", icon: .camera, style: .tool, tip: "Camera settings panel (pins it open)")
    let focusBtn = ThemedButton("FOCUS CHECK", icon: .focus, style: .tool, tip: "Show where the camera focused, at 100% (C)")
    let destSeg = ThemedSegmented(label: "SAVE TO", items: [
        ThemedSegmented.Item(key: "card", title: "CARD",
                             tip: "CARD: the camera saves to its card. The app shows each shot and keeps a copy of the JPEG; the RAW files stay on the card (fastest while shooting)."),
        ThemedSegmented.Item(key: "computer", title: "COMPUTER",
                             tip: "COMPUTER: straight from the camera's memory to the computer; nothing is saved on the card and no card is needed. The computer holds the only copy."),
        ThemedSegmented.Item(key: "both", title: "BOTH", tip: "BOTH: saved on the card AND copied to the computer, RAW files included."),
    ], tall: true)
    let ratedBtn = ThemedButton("COPY RATED RAWS", icon: .copyRated, style: .tool,
                                tip: "Copy the RAW files of the shots you've rated (and only those) from the card to the computer, next to their JPEGs, with their stars. Works in any SAVE TO mode. Also happens by itself when you quit or start a new session.")
    let rawBtn = ThemedButton("RAW VIEW", icon: .raw, style: .tool, tip: "Show the RAW file instead of the camera's JPEG — slower, a few seconds per shot (R)")
    let overlayBtn = ThemedButton("OVERLAY", icon: .overlay, style: .tool,
                                  tip: "Show a PNG with transparency over the photo and live view (O). Drop a PNG on the window, or click to choose one. View menu: change, remove, opacity.")
    let bracketBtn = ThemedButton("BRACKET", icon: .bracket, style: .tool,
                                  tip: "Exposure bracketing fired from Snap: number of shots, step, shutter or exposure compensation (B turns it on / off)")
    let referenceBtn = ThemedButton("REFERENCE", icon: .reference, style: .tool,
                                    tip: "Reference mode: keep a reference picture on one half while new shots come in on the other (P pins the shot on screen)")
    let tlBtn = ThemedButton("TIMELAPSE", icon: .timelapse, style: .tool,
                             tip: "TimeLapse Mode: shoot a timelapse with Snap — interval, schedule, review and export (T)")
    let wlBtn = ThemedButton("WIRELESS", icon: .wireless, style: .tool,
                             tip: "Wireless Mode: receive the shots from an InstaTether device over Wi-Fi (W)")
    let autoShowCheck = ThemedCheck("Auto-show new captures", on: true)
    let hint = NSTextField.themedLabel("Double-click photo: 100% → 200% → fit  |  ← → browse (keeps zoom)  |  1-4 rate, 0 clear  |  C focus check  |  L live view (click: focus point, A focus, Z zoom, G grid)  |  R RAW view  |  B bracket  |  P reference  |  O overlay  |  T timelapse  |  W wireless  |  F full screen")
    let bottomPin = ThemedButton("PIN", icon: .pin, style: .mini, tip: "Keep this panel visible")
    let controlsRow = FlippedView()

    // state
    var cameraConnected = false
    var autoShow = true
    var activeId: String?
    var pendingNewCaptureId: String?
    var lastSettingsRequestAt: Double = 0
    var sessionFolder = ""
    var destination = "both"
    var rawView = false
    var stripRight = false
    var quitting = false
    var activeFilterMin = 0

    // HUD texts
    var captureState = ""
    var rawPendingText = ""
    var transferText = ""
    var lastErrorText = ""
    let captureStateTimer = Delay()
    let errorTimer = Delay()

    // new shots arrive one at a time
    let revealGap = 0.22
    let revealGapCatchup = 0.11
    var awaitingPreview: [String: Arrival] = [:]
    var arrivalQueue: [Arrival] = []
    var lastRevealAt: Double = 0
    let revealTimer = Delay()

    // focus checker
    var focusEnabled = Prefs.bool("focusCheck", false)
    var loupeDocked = Prefs.bool("loupeDocked", true)
    var loupeZoom = Prefs.int("loupeZoom", 1) == 2 ? 2 : 1
    var focusData: JSONDict?
    var focusDataFor: String?
    var focusToken = 0
    var focusCache: [String: JSONDict] = [:]

    // live view
    var lvOn = false, lvRunning = false, lvShowing = false
    var lvFocusSupport: Bool?
    var lvAfOnClick = Prefs.bool("lvAfOnClick", false)
    var lvGrid = Prefs.bool("lvGrid", false)
    var lvZoomChoices: [String]?
    var lvZoomValue: String?
    var lvLastShotId: String?
    var lvShown: [Double] = []
    var lvLastFrameAt: Double = 0
    var lvFocus: LiveFocus?
    var lvPendingAf: (x: CGFloat, y: CGFloat, t: Double)?
    var lvTickTimer: Timer?
    let ratedCountDelay = Delay()
    let afResetDelay = Delay()

    // TimeLapse Mode
    let tlPane = TimeLapsePane()
    var tlOn = false
    var tlW: CGFloat { return 330 + max(0, Theme.shared.fontSize - 12) * 18 }
    var tlReview: TimeLapseReviewController?
    var tlResumeAsked = false

    // Wireless Mode (InstaTether)
    let wlPane = WirelessPane()
    var wlOn = false
    var wlMarks: [String: (star: Bool, check: Bool, reject: Bool)] = [:]
    var wlShots = Set<String>()
    var wlTimer: Timer?
    var wlPinned = Prefs.bool("wl.pinned", true)
    var wlPeek = false                       // unpinned pane slid out (pointer at the right edge)
    let wlHotZone = WirelessHotZone()
    let wlHideDelay = Delay()
    var wlW: CGFloat { return 236 + max(0, Theme.shared.fontSize - 12) * 14 }

    /// The pane of the mode that's on (TimeLapse or Wireless), on the right of the shots.
    var sidePane: NSView? { return tlOn ? tlPane : (wlOn ? wlPane : nil) }
    /// The pane that takes room from the photo (an unpinned Wireless pane floats over it).
    var carvedPane: NSView? { return tlOn ? tlPane : (wlOn && wlPinned ? wlPane : nil) }

    // MARK: setup

    override init() {
        window = ShootingWindow(contentRect: NSRect(x: 0, y: 0, width: 1440, height: 900),
                                styleMask: [.titled, .closable, .miniaturizable, .resizable],
                                backing: .buffered, defer: false)
        super.init()
        window.ctl = self
        window.title = "Snap"
        window.minSize = NSSize(width: 900, height: 600)
        window.collectionBehavior = [.fullScreenPrimary]
        window.backgroundColor = NSColor.black
        window.isReleasedWhenClosed = false
        window.acceptsMouseMovedEvents = true
        window.delegate = self
        if let s = Prefs.str("windowFrame") {
            let r = NSRectFromString(s)
            if r.width >= 900 && r.height >= 600 { window.setFrame(r, display: false) } else { window.center() }
        } else {
            window.center()
        }
        root.ctl = self
        root.frame = NSRect(origin: .zero, size: window.contentRect(forFrameRect: window.frame).size)
        root.autoresizingMask = [.width, .height]
        window.contentView = root
        build()
        applyTheme()
        NotificationCenter.default.addObserver(self, selector: #selector(themeChanged(_:)), name: Theme.changed, object: nil)
        startUp()
    }

    @objc private func themeChanged(_ n: Notification) { applyTheme() }

    private func build() {
        photo.ctl = self
        root.addSubview(photo)
        reference.ctl = self
        root.addSubview(reference)
        divider.isHidden = true
        root.addSubview(divider)
        live.ctl = self
        live.isHidden = true
        root.addSubview(live)
        tlPane.ctl = self
        tlPane.isHidden = true
        root.addSubview(tlPane)        // TimeLapse Mode's pane: under the HUD, loupe and panels
        wlPane.ctl = self
        wlPane.isHidden = true
        root.addSubview(wlPane)        // Wireless Mode's pane, same place
        wlHotZone.isHidden = true
        root.addSubview(wlHotZone)
        wlHotZone.onHover = { [weak self] inside in if inside { self?.peekWireless(true) } }
        wlPane.onHover = { [weak self] inside in
            guard let me = self else { return }
            if inside { me.wlHideDelay.cancel() } else if me.wlPeek { me.wlHideDelay.schedule(0.45) { me.peekWireless(false) } }
        }
        root.addSubview(hud)
        root.addSubview(badges)
        lvBack.isHidden = true
        lvBack.onColor = Theme.shared.live
        lvBack.isOn = true
        root.addSubview(lvBack)
        loupe.ctl = self
        loupe.isHidden = true
        root.addSubview(loupe)
        for n in ["top", "bottom", "left", "right"] {
            let h = EdgeHandle()
            handles[n] = h
            root.addSubview(h)
        }
        for p in [bottomPanel, topPanel, rightPanel, leftPanel] { root.addSubview(p) }
        bracketPanel.ctl = self
        root.addSubview(bracketPanel)
        root.addSubview(confirm)
        root.addSubview(quitView)

        // top bar
        for v in [statusDot, statusText, modelText, batteryText, sessionIcon, sessionText, versionText, timingText,
                  retryBtn, appSettingsBtn, fullscreenBtn, topPin, quitBtn] as [NSView] {
            topPanel.addSubview(v)
        }
        sessionText.toolTip = "Folder new photos are saved into"
        timingText.toolTip = "Where the time went for the last shot"
        retryBtn.isHidden = true
        retryBtn.onColor = Theme.shared.warn
        retryBtn.isOn = true

        // left panel
        for v in [leftTitle, refreshBtn, leftPin, settingsScroll] as [NSView] { leftPanel.addSubview(v) }
        settingsScroll.drawsBackground = false
        settingsScroll.hasVerticalScroller = true
        settingsScroll.autohidesScrollers = true
        settingsScroll.scrollerStyle = .overlay
        settingsScroll.borderType = .noBorder
        settingsScroll.documentView = settingsList
        settingsList.ctl = self

        // right panel header
        for v in [rightTitle, rightPin] as [NSView] { rightPanel.addSubview(v) }

        // filmstrip block
        stripScroll.drawsBackground = false
        stripScroll.borderType = .noBorder
        stripScroll.scrollerStyle = .overlay
        stripScroll.autohidesScrollers = true
        stripScroll.documentView = strip
        strip.ctl = self
        for v in [filterSeg, stripSideBtn, newSessionBtn, stripScroll] as [NSView] { stripBlock.addSubview(v) }
        bottomPanel.addSubview(stripBlock)
        filterSeg.selected = "0"

        // controls
        for v in [shootBtn, lvBtn, camBtn, focusBtn, destSeg, ratedBtn, rawBtn, bracketBtn, referenceBtn, overlayBtn,
                  tlBtn, wlBtn, autoShowCheck, hint, bottomPin] as [NSView] {
            controlsRow.addSubview(v)
        }
        root.registerForDraggedTypes([NSPasteboard.PasteboardType.fileURL])
        bottomPanel.addSubview(controlsRow)
        lvBtn.onColor = Theme.shared.live
        shootBtn.isEnabled = false

        // panels
        for (n, v) in [("top", topPanel), ("bottom", bottomPanel), ("left", leftPanel), ("right", rightPanel)] {
            let p = PanelState(n, v)
            panels[n] = p
            v.onHover = { [weak self, weak p] inside in
                guard let me = self, let p = p else { return }
                if inside {
                    p.hover = true
                    p.hideDelay.cancel()
                } else {
                    p.hover = false
                    me.scheduleHide(p)
                }
            }
        }
        panels["top"]?.pinButtons = [topPin]
        panels["left"]?.pinButtons = [leftPin]
        panels["right"]?.pinButtons = [rightPin]
        panels["bottom"]?.pinButtons = [bottomPin]
        panels["left"]?.onOpen = { [weak self] in
            guard let me = self else { return }
            // settings are cached from connect time; refresh at most every 30 s
            if me.cameraConnected && now() - me.lastSettingsRequestAt > 30 { me.requestSettings() }
        }

        wireActions()
    }

    private func wireActions() {
        shootBtn.onClick = { [weak self] in self?.shoot() }
        tlBtn.onClick = { [weak self] in
            guard let me = self else { return }
            me.setTimeLapseMode(!me.tlOn)
        }
        wlBtn.onClick = { [weak self] in
            guard let me = self else { return }
            me.setWirelessMode(!me.wlOn)
        }
        lvBtn.onClick = { [weak self] in
            guard let me = self else { return }
            me.setLiveView(!me.lvOn)
        }
        camBtn.onClick = { [weak self] in
            guard let me = self, let p = me.panels["left"] else { return }
            me.setPinned(p, !p.pinned)
        }
        focusBtn.onClick = { [weak self] in
            guard let me = self else { return }
            me.setFocusCheck(!me.focusEnabled)
        }
        destSeg.onSelect = { [weak self] mode in self?.chooseDestination(mode) }
        ratedBtn.onClick = { [weak self] in self?.send(["type": "copy_rated_raws"]) }
        rawBtn.onClick = { [weak self] in
            guard let me = self else { return }
            me.setRawView(!me.rawView)
        }
        autoShowCheck.onChange = { [weak self] on in self?.autoShow = on }
        bracketBtn.onClick = { [weak self] in self?.toggleBracketPanel() }
        bracketPanel.armed.onChange = { [weak self] on in self?.setBracketArmed(on) }
        bracketPanel.shotsSeg.onSelect = { [weak self] k in self?.setBracketOption("shots", k) }
        bracketPanel.stepSeg.onSelect = { [weak self] k in self?.setBracketOption("step", k) }
        bracketPanel.paramSeg.onSelect = { [weak self] k in self?.setBracketOption("param", k) }
        bracketPanel.orderSeg.onSelect = { [weak self] k in self?.setBracketOption("order", k) }
        bracketPanel.shootNow.onClick = { [weak self] in self?.fireBracket() }
        bracketPanel.closeBtn.onClick = { [weak self] in self?.showBracketPanel(false) }
        bracketPanel.onHover = { [weak self] inside in
            // the panel sits above the toolbar: while the pointer is on it, the toolbar stays out
            guard let me = self, let p = me.panels["bottom"] else { return }
            if inside { p.hover = true; p.hideDelay.cancel() } else { p.hover = false; me.scheduleHide(p) }
        }
        referenceBtn.onClick = { [weak self] in
            guard let me = self else { return }
            me.setReferenceOn(!me.referenceOn)
        }
        reference.currentBtn.onClick = { [weak self] in self?.pinCurrentAsReference() }
        reference.chooseBtn.onClick = { [weak self] in self?.chooseReference() }
        reference.swapBtn.onClick = { [weak self] in self?.swapReferenceSide() }
        reference.closeBtn.onClick = { [weak self] in self?.setReferenceOn(false) }
        divider.onDrag = { [weak self] x in self?.dividerMoved(x) }
        divider.onReset = { [weak self] in
            self?.referenceFraction = 0.5
            Prefs.set("referenceFraction", 0.5)
            self?.layoutAll(animated: false)
        }
        overlayBtn.onClick = { [weak self] in
            guard let me = self else { return }
            if me.overlayImage == nil { me.chooseOverlay() } else { me.setOverlayOn(!me.overlayOn) }
        }
        filterSeg.onSelect = { [weak self] k in
            guard let me = self else { return }
            me.filterSeg.selected = k
            me.activeFilterMin = Int(k) ?? 0
            me.strip.minRating = me.activeFilterMin
        }
        stripSideBtn.onClick = { [weak self] in
            guard let me = self else { return }
            me.setStripSide(me.stripRight ? "bottom" : "right", save: true)
        }
        newSessionBtn.onClick = { [weak self] in self?.askNewSession() }
        for (n, b) in [("top", topPin), ("left", leftPin), ("right", rightPin), ("bottom", bottomPin)] {
            b.onClick = { [weak self] in
                guard let me = self, let p = me.panels[n] else { return }
                me.setPinned(p, !p.pinned)
            }
        }
        refreshBtn.onClick = { [weak self] in self?.requestSettings() }
        retryBtn.onClick = { [weak self] in
            self?.send(["type": "retry_failed"])
            self?.setCaptureState("Trying the files that weren't copied again…")
        }
        appSettingsBtn.onClick = { [weak self] in self?.onShowSettings?() }
        fullscreenBtn.onClick = { [weak self] in self?.toggleFullscreen() }
        quitBtn.onClick = { [weak self] in self?.askQuit() }
        lvBack.onClick = { [weak self] in self?.lvShow(true) }

        live.afBtn.onClick = { [weak self] in self?.lvAutofocus() }
        live.afClickBtn.onClick = { [weak self] in
            guard let me = self else { return }
            me.lvSetAfOnClick(!me.lvAfOnClick)
        }
        live.gridBtn.onClick = { [weak self] in
            guard let me = self else { return }
            me.lvSetGrid(!me.lvGrid)
        }
        live.offBtn.onClick = { [weak self] in self?.setLiveView(false) }
        live.zoomSeg.onSelect = { [weak self] c in self?.lvSetZoom(c) }
        live.last.onClick = { [weak self] in
            guard let me = self, let id = me.lvLastShotId else { return }
            me.showShot(id)
        }

        feed.onFrame = { [weak self] img, _, focus in self?.lvFrame(img, focus) }
        feed.onTick = { [weak self] in self?.lvTick() }

        conn.onOpen = { [weak self] in self?.socketOpened() }
        conn.onClose = { [weak self] in self?.socketClosed() }
        conn.onEvent = { [weak self] e in self?.handleEvent(e) }
    }

    private func startUp() {
        // Settings > General: how SAVE TO, RAW VIEW and auto-show start ("last" = as last time)
        let startSave = Prefs.str("start.saveTo") ?? "last"
        if ["card", "computer", "both"].contains(startSave) { Prefs.set("destination", startSave) }
        if Prefs.str("start.rawView") == "off" { Prefs.set("rawView", false) }
        autoShow = Prefs.bool("start.autoShow", true)
        autoShowCheck.isOn = autoShow
        rawView = Prefs.bool("rawView", false)
        rawBtn.isOn = rawView
        destination = Prefs.str("destination") ?? "both"
        setDestinationButtons(destination)
        lvSetAfOnClick(lvAfOnClick)
        lvSetGrid(lvGrid)
        setLoupeZoom(loupeZoom)
        setStripSide(Prefs.str("stripSide") == "right" ? "right" : "bottom", save: false)
        // first launch: the top bar and the toolbar start pinned (unpin them to get the full screen)
        let pins = (UserDefaults.standard.dictionary(forKey: "prefs.pinnedPanels") as? [String: Bool])
            ?? ["top": true, "bottom": true]
        for n in ["top", "bottom", "left", "right"] {
            if n == "right" && !stripRight { continue }
            if pins[n] == true, let p = panels[n] { setPinned(p, true) }
        }
        if focusEnabled { setFocusCheck(true) }
        loadSavedOverlay()
        loadBracketPrefs()
        loadSavedReference()
        updateRatedCount()
        refreshHud()
        layoutAll(animated: false)
        if Prefs.bool("start.reopenMode", false) {          // Settings > General > Quitting
            let last = Prefs.str("lastMode") ?? "none"
            DispatchQueue.main.async { [weak self] in
                if last == "wireless" { self?.setWirelessMode(true) }
                if last == "timelapse" { self?.setTimeLapseMode(true) }
            }
        }
    }

    func showWindow() {
        window.makeKeyAndOrderFront(nil)
        window.makeFirstResponder(photo)
    }

    func startConnection() { conn.start() }

    func saveWindowFrame() {
        if !window.styleMask.contains(.fullScreen) { Prefs.set("windowFrame", NSStringFromRect(window.frame)) }
    }

    // MARK: theme

    func applyTheme() {
        let t = Theme.shared
        window.appearance = t.appearance
        for l in [statusText, batteryText, sessionText, versionText, timingText, hint] {
            l.font = t.font(-0.5)
            l.textColor = t.dim
        }
        modelText.font = t.font(-0.5)
        modelText.textColor = t.text
        for l in [leftTitle, rightTitle] {
            l.font = t.font(-1.5, bold: true)
            l.textColor = t.dim
        }
        for b in [retryBtn, appSettingsBtn, fullscreenBtn, topPin, quitBtn, refreshBtn, leftPin, rightPin,
                  stripSideBtn, newSessionBtn, bottomPin, lvBack, shootBtn] {
            b.sizeToFit()
            b.needsDisplay = true
        }
        for b in [lvBtn, camBtn, focusBtn, ratedBtn, rawBtn, bracketBtn, referenceBtn, overlayBtn, tlBtn, wlBtn] {
            b.showsLabel = t.toolbarLabels
            b.sizeToFit()
            b.needsDisplay = true
        }
        filterSeg.sizeToFit()
        destSeg.sizeToFit()
        autoShowCheck.sizeToFit()
        settingsScroll.appearance = t.appearance
        stripScroll.appearance = t.appearance
        for v in [settingsList, loupe, live, reference, bracketPanel, tlPane, wlPane] as [Themed] { v.applyTheme() }
        badges.items = badges.items
        confirm.restyle()
        for p in [topPanel, leftPanel, rightPanel, bottomPanel] { p.needsDisplay = true }
        for (_, h) in handles { h.needsDisplay = true }
        strip.relayout()
        root.needsDisplay = true
        photo.needsDisplay = true
        refreshHud()
        layoutAll(animated: false)
    }

    // MARK: layout

    var topH: CGFloat { return max(fullscreenBtn.frame.height, textSize("Ag", Theme.shared.font(-0.5)).height) + 16 }
    var filtersRowH: CGFloat { return max(filterSeg.frame.height, stripSideBtn.frame.height) + 12 }
    var controlsH: CGFloat {
        let tool = max(lvBtn.frame.height, destSeg.frame.height, shootBtn.frame.height)
        return tool + 18
    }
    var bottomH: CGFloat { return controlsH + (stripRight ? 0 : filtersRowH + strip.stripHeight) }

    func isOpen(_ n: String) -> Bool { return panels[n]?.open ?? false }

    func rightPanelWidth() -> CGFloat { return stripRight && isOpen("right") ? rightW : 0 }

    func rightInset() -> CGFloat {
        // reference on the right: the right panel and the docked focus window sit over the reference
        if referenceOn && referenceSide == "right" { return 0 }
        if carvedPane != nil {   // the photo already ends at the mode's pane (clear of the right panel)
            return (!focusEnabled || !loupeDocked) ? 0 : loupe.frame.width + 24
        }
        let s = rightPanelWidth()
        if !focusEnabled || !loupeDocked { return s }
        return s + loupe.frame.width + 24
    }

    func bottomInset() -> CGFloat { return isOpen("bottom") ? bottomH : 0 }

    func layoutAll(animated: Bool) {
        let W = root.bounds.width, H = root.bounds.height
        if W < 10 || H < 10 { return }
        let lOpen = isOpen("left"), rOpen = stripRight && isOpen("right")
        let tOpen = isOpen("top"), bOpen = isOpen("bottom")
        let lx: CGFloat = lOpen ? leftW : 0
        let rx: CGFloat = rOpen ? rightW : 0
        let th = topH, bh = bottomH

        var frames: [(NSView, NSRect)] = []
        frames.append((topPanel, NSRect(x: lx, y: tOpen ? 0 : -th - 2, width: W - lx - rx, height: th)))
        frames.append((leftPanel, NSRect(x: lOpen ? 0 : -leftW - 2, y: 0, width: leftW, height: H)))
        frames.append((rightPanel, NSRect(x: rOpen ? W - rightW : W + 2, y: 0, width: rightW, height: H)))
        frames.append((bottomPanel, NSRect(x: lx, y: bOpen ? H - bh : H + 2, width: W - lx - rx, height: bh)))
        if animated {
            NSAnimationContext.runAnimationGroup({ ctx in
                ctx.duration = 0.18
                for (v, f) in frames { v.animator().frame = f }
            }, completionHandler: nil)
        } else {
            for (v, f) in frames { v.frame = f }
        }
        rightPanel.isHidden = !stripRight

        // handles where hidden panels wait
        handles["top"]?.frame = NSRect(x: W / 2 - 24, y: 6, width: 48, height: 4)
        handles["bottom"]?.frame = NSRect(x: W / 2 - 24, y: H - 10, width: 48, height: 4)
        handles["left"]?.frame = NSRect(x: 6, y: H / 2 - 24, width: 4, height: 48)
        handles["right"]?.frame = NSRect(x: W - 10, y: H / 2 - 24, width: 4, height: 48)
        handles["top"]?.isHidden = tOpen
        handles["bottom"]?.isHidden = bOpen
        handles["left"]?.isHidden = lOpen
        handles["right"]?.isHidden = !stripRight || rOpen

        layoutTopBar(width: W - lx - rx, height: th)
        layoutLeftPanel()
        layoutRightPanel()
        layoutBottomPanel(width: W - lx - rx)

        // reference mode: the reference on one side, the shots on the other
        var photoFrame = root.bounds
        if referenceOn {
            let refW = round(W * clamp(referenceFraction, 0.15, 0.85))
            if referenceSide == "left" {
                reference.frame = NSRect(x: 0, y: 0, width: refW, height: H)
                photoFrame = NSRect(x: refW, y: 0, width: W - refW, height: H)
            } else {
                reference.frame = NSRect(x: W - refW, y: 0, width: refW, height: H)
                photoFrame = NSRect(x: 0, y: 0, width: W - refW, height: H)
            }
            let dx = referenceSide == "left" ? refW : W - refW
            divider.frame = NSRect(x: dx - 4, y: 0, width: 8, height: H)
            var ins = Insets()
            ins.top = tOpen ? th : 0
            ins.bottom = bOpen ? bh : 0
            if referenceSide == "left" { ins.left = lOpen ? max(0, leftW - 0) : 0 } else { ins.right = rx }
            if referenceSide == "left" && lOpen { ins.left = min(ins.left, refW - 40) }
            reference.insets = ins
        }
        reference.isHidden = !referenceOn
        divider.isHidden = !referenceOn
        // TimeLapse / Wireless Mode: the mode's pane on the right of the shots' side
        tlPane.isHidden = !tlOn
        let wlShown = wlOn && !tlOn && (wlPinned || wlPeek)
        wlPane.isHidden = !wlShown
        wlHotZone.isHidden = !(wlOn && !tlOn && !wlPinned && !wlPeek)
        if let pane = sidePane {
            let paneRight = min(photoFrame.maxX, W - rx)
            let pw = min(pane === tlPane ? tlW : wlW, max(180, photoFrame.width - 200))
            let top: CGFloat = tOpen ? th : 0
            let bottom: CGFloat = H - (bOpen ? bh : 0)
            pane.frame = NSRect(x: paneRight - pw, y: top, width: pw, height: max(40, bottom - top))
            wlHotZone.frame = NSRect(x: paneRight - 14, y: top, width: 14, height: max(40, bottom - top))
            if pane === carvedPane {
                photoFrame.size.width = max(40, paneRight - pw - photoFrame.minX)
            }
        }
        photo.frame = photoFrame
        live.frame = photoFrame
        confirm.frame = root.bounds
        quitView.frame = root.bounds

        // HUD, live view bar, back-to-live button
        let hudTop: CGFloat = tOpen ? th + 8 : 12
        let hudLeft: CGFloat = max(lOpen ? leftW + 14 : 14, photoFrame.minX + 14)
        // right edge of the shots' side, clear of the right panel
        let shotsRight = min(photoFrame.maxX, W - rx) - 14
        var barW: CGFloat = 0
        if lvOn {
            let bs = live.layoutBar()
            barW = bs.width
            live.bar.setFrameOrigin(NSPoint(x: shotsRight - bs.width - photoFrame.minX, y: hudTop))
        }
        lvBack.sizeToFit()
        lvBack.setFrameOrigin(NSPoint(x: shotsRight - lvBack.frame.width, y: hudTop))
        var reserve: CGFloat = 14
        if lvShowing { reserve += barW + 12 } else if lvOn { reserve += lvBack.frame.width + 12 }
        if focusEnabled && loupeDocked && !lvShowing { reserve = max(reserve, loupe.frame.width + 24 + rx) }
        hud.maxWidth = max(120, shotsRight + 14 - hudLeft - reserve)
        let hs = hud.preferredSize()
        hud.frame = NSRect(x: hudLeft, y: hudTop, width: hs.width, height: hs.height)
        hud.needsDisplay = true
        live.last.setFrameOrigin(NSPoint(x: max(14 + lx, photoFrame.minX + 14) - photoFrame.minX,
                                         y: H - 14 - live.last.frame.height - (bOpen ? bh : 0)))
        // battery / card warnings: bottom-right corner of the shots' side
        let bsz = badges.preferredSize()
        badges.frame = NSRect(x: shotsRight - bsz.width, y: H - (bOpen ? bh : 0) - 14 - bsz.height,
                              width: bsz.width, height: bsz.height)
        // bracket panel: above the BRACKET button
        if !bracketPanel.isHidden {
            if !bOpen {
                bracketPanel.isHidden = true
            } else {
                let size = bracketPanel.relayout()
                let b = root.convert(bracketBtn.frame, from: controlsRow)
                let x = clamp(b.midX - size.width / 2, 8, max(8, W - size.width - 8))
                bracketPanel.frame = NSRect(x: x, y: H - bh - size.height - 8, width: size.width, height: size.height)
            }
        }

        applyLoupeGeometry()
        photo.render()
        live.needsDisplay = true
    }

    private func place(_ v: NSView, x: CGFloat, h: CGFloat) {
        v.setFrameOrigin(NSPoint(x: x, y: round((h - v.frame.height) / 2)))
    }

    private func layoutTopBar(width: CGFloat, height: CGFloat) {
        // right side, from the right edge
        var r = width - 12
        for b in [quitBtn, topPin, fullscreenBtn, appSettingsBtn] {
            if b === appSettingsBtn { b.setFrameSize(NSSize(width: b.frame.height + 8, height: b.frame.height)) }
            r -= b.frame.width
            place(b, x: r, h: height)
            r -= 8
        }
        if !retryBtn.isHidden {
            retryBtn.sizeToFit()
            r -= retryBtn.frame.width
            place(retryBtn, x: r, h: height)
            r -= 8
        }
        r -= 6
        // left side
        var x: CGFloat = 16
        statusDot.frame = NSRect(x: x, y: (height - 10) / 2, width: 10, height: 10)
        x += 18
        func put(_ l: NSTextField, maxW: CGFloat) {
            if l.stringValue.isEmpty { l.isHidden = true; return }
            l.isHidden = false
            l.sizeToFit()
            let w = min(l.frame.width + 2, max(0, maxW))
            l.frame = NSRect(x: x, y: round((height - l.frame.height) / 2), width: w, height: l.frame.height)
            x += w + 14
        }
        put(statusText, maxW: min(360, r - x))
        put(modelText, maxW: min(200, r - x))
        put(batteryText, maxW: min(160, r - x))
        // session and timing share what's left; the version stays whole
        versionText.sizeToFit()
        let verW = versionText.stringValue.isEmpty ? 0 : versionText.frame.width + 16
        let sessNat = sessionText.stringValue.isEmpty ? 0 : textSize(sessionText.stringValue, sessionText.font!).width + 24
        let timNat = timingText.stringValue.isEmpty ? 0 : textSize(timingText.stringValue, timingText.font!).width + 4
        let avail = max(0, r - x - verW)
        let sessW = min(sessNat, max(avail * 0.45, avail - timNat))
        let timW = max(0, min(timNat, avail - sessW))
        if sessNat > 0 && sessW > 40 {
            let side = round(textSize("Ag", sessionText.font!).height * 0.9)
            sessionIcon.isHidden = false
            sessionIcon.frame = NSRect(x: x, y: round((height - side) / 2), width: side, height: side)
            sessionText.isHidden = false
            sessionText.sizeToFit()
            sessionText.frame = NSRect(x: x + side + 5, y: round((height - sessionText.frame.height) / 2),
                                       width: sessW - side - 5 - 14, height: sessionText.frame.height)
            x += sessW
        } else {
            sessionIcon.isHidden = true
            sessionText.isHidden = true
        }
        if verW > 0 && x + verW <= r {
            versionText.isHidden = false
            place(versionText, x: x, h: height)
            x += verW
        } else {
            versionText.isHidden = true
        }
        if timW > 30 {
            timingText.isHidden = false
            timingText.sizeToFit()
            timingText.frame = NSRect(x: x, y: round((height - timingText.frame.height) / 2), width: timW, height: timingText.frame.height)
        } else {
            timingText.isHidden = true
        }
    }

    private func layoutLeftPanel() {
        let w = leftW, h = root.bounds.height
        leftTitle.sizeToFit()
        let hh = max(leftPin.frame.height, leftTitle.frame.height) + 20
        place(leftTitle, x: 16, h: hh)
        var r = w - 12 - leftPin.frame.width
        place(leftPin, x: r, h: hh)
        r -= 8 + refreshBtn.frame.width
        place(refreshBtn, x: r, h: hh)
        let f = NSRect(x: 0, y: hh, width: w - 1, height: h - hh)
        if settingsScroll.frame != f {
            settingsScroll.frame = f
            settingsList.setWidth(settingsScroll.contentSize.width)
        }
    }

    private func layoutRightPanel() {
        let w = rightW, h = root.bounds.height
        rightTitle.sizeToFit()
        let hh = max(rightPin.frame.height, rightTitle.frame.height) + 16
        place(rightTitle, x: 16, h: hh)
        place(rightPin, x: w - 12 - rightPin.frame.width, h: hh)
        if stripRight {
            stripBlock.frame = NSRect(x: 1, y: hh, width: w - 1, height: h - hh)
            layoutStripBlock()
        }
    }

    private func layoutBottomPanel(width: CGFloat) {
        let ch = controlsH
        if !stripRight {
            stripBlock.frame = NSRect(x: 0, y: 1, width: width, height: filtersRowH + strip.stripHeight)
            layoutStripBlock()
        }
        controlsRow.frame = NSRect(x: 0, y: bottomH - ch, width: width, height: ch)
        // controls, left to right
        var x: CGFloat = 16
        let h = ch
        fitToolbar(width: width)
        for v in [shootBtn, lvBtn, camBtn, focusBtn, destSeg, ratedBtn, rawBtn, bracketBtn, referenceBtn, overlayBtn, tlBtn, wlBtn, autoShowCheck] as [NSView] {
            place(v, x: x, h: h)
            x += v.frame.width + (v === shootBtn ? 16 : 10)
        }
        let pinX = width - 16 - bottomPin.frame.width
        place(bottomPin, x: pinX, h: h)
        let hintW = pinX - 14 - (x + 8)
        if hintW > 80 {
            hint.isHidden = false
            hint.sizeToFit()
            hint.frame = NSRect(x: x + 8, y: round((h - hint.frame.height) / 2), width: hintW, height: hint.frame.height)
        } else {
            hint.isHidden = true
        }
    }

    /// Too narrow for icons + captions: show icons only (the captions come back when there's room).
    private func fitToolbar(width: CGFloat) {
        let tools = [lvBtn, camBtn, focusBtn, ratedBtn, rawBtn, bracketBtn, referenceBtn, overlayBtn, tlBtn, wlBtn]
        let wantLabels = Theme.shared.toolbarLabels
        func total() -> CGFloat {
            var w: CGFloat = 16 + shootBtn.frame.width + 16 + destSeg.frame.width + 10 + autoShowCheck.frame.width + 10
            for b in tools { w += b.preferredSize.width + 10 }
            return w + 16 + bottomPin.frame.width + 16
        }
        for b in tools where b.showsLabel != wantLabels { b.showsLabel = wantLabels }
        if wantLabels && total() > width { for b in tools { b.showsLabel = false } }
        for b in tools { b.sizeToFit() }
    }

    private func layoutStripBlock() {
        let w = stripBlock.bounds.width, h = stripBlock.bounds.height
        if stripRight {
            // filters on one line, the two buttons on the next
            var y: CGFloat = 4
            filterSeg.setFrameOrigin(NSPoint(x: 12, y: y))
            y += filterSeg.frame.height + 6
            stripSideBtn.setFrameOrigin(NSPoint(x: 12, y: y))
            newSessionBtn.setFrameOrigin(NSPoint(x: 12 + stripSideBtn.frame.width + 6, y: y))
            if newSessionBtn.frame.maxX > w - 8 {
                y += stripSideBtn.frame.height + 6
                newSessionBtn.setFrameOrigin(NSPoint(x: 12, y: y))
            }
            y += newSessionBtn.frame.height + 4
            stripScroll.horizontal = false
            stripScroll.hasVerticalScroller = true
            stripScroll.hasHorizontalScroller = false
            setStripFrame(NSRect(x: 0, y: y, width: w, height: max(10, h - y)))
        } else {
            let fh = filtersRowH
            place(filterSeg, x: 12, h: fh)
            var r = w - 16 - newSessionBtn.frame.width
            place(newSessionBtn, x: r, h: fh)
            r -= 8 + stripSideBtn.frame.width
            place(stripSideBtn, x: r, h: fh)
            stripScroll.horizontal = true
            stripScroll.hasVerticalScroller = false
            stripScroll.hasHorizontalScroller = true
            setStripFrame(NSRect(x: 0, y: fh, width: w, height: strip.stripHeight))
        }
        strip.vertical = stripRight
    }

    private func setStripFrame(_ f: NSRect) {
        let changed = stripScroll.frame.size != f.size
        stripScroll.frame = f
        if changed { strip.relayout() }
    }

    // MARK: panels

    let edgePx: CGFloat = 38

    func mouseMoved(_ e: NSEvent) {
        if NSEvent.pressedMouseButtons != 0 { return }
        if confirm.isOpen || !quitView.isHidden { return }
        let p = root.convert(e.locationInWindow, from: nil)
        updateEdges(edgeAt(p))
        // a panel that slid out under a still pointer may never get its "exited" event
        for (_, q) in panels where q.open && q.hover && !q.atEdge && !q.pinned {
            if !q.view.frame.contains(p) {
                q.hover = false
                scheduleHide(q)
            }
        }
    }

    private func edgeAt(_ p: NSPoint) -> String? {
        let W = root.bounds.width, H = root.bounds.height
        var c: [(String, CGFloat)] = []
        if p.y < edgePx { c.append(("top", p.y)) }
        if H - p.y < edgePx { c.append(("bottom", H - p.y)) }
        if p.x < edgePx { c.append(("left", p.x)) }
        if W - p.x < edgePx && stripRight { c.append(("right", W - p.x)) }
        if p.x < 0 || p.y < 0 || p.x > W || p.y > H { return nil }
        c.sort { $0.1 < $1.1 }
        return c.first?.0
    }

    func updateEdges(_ edge: String?) {
        for (_, p) in panels {
            let hot = edge == p.name
            if hot && !p.atEdge { edgeEnter(p) } else if !hot && p.atEdge { edgeLeave(p) }
        }
    }

    private func edgeEnter(_ p: PanelState) {
        p.atEdge = true
        p.hover = true
        p.hideDelay.cancel()
        p.showDelay.schedule(0.12) { [weak self, weak p] in
            guard let me = self, let p = p else { return }
            me.openPanel(p)
        }
    }

    private func edgeLeave(_ p: PanelState) {
        p.atEdge = false
        p.hover = p.open && pointerInside(p.view)
        p.showDelay.cancel()
        if !p.hover { scheduleHide(p) }
    }

    private func pointerInside(_ v: NSView) -> Bool {
        guard let w = v.window else { return false }
        let p = v.convert(w.mouseLocationOutsideOfEventStream, from: nil)
        return v.bounds.contains(p)
    }

    func scheduleHide(_ p: PanelState) {
        p.hideDelay.schedule(0.45) { [weak self, weak p] in
            guard let me = self, let p = p else { return }
            me.closePanel(p)
        }
    }

    func openPanel(_ p: PanelState) {
        p.hideDelay.cancel()
        if p.open { return }
        p.open = true
        layoutAll(animated: true)
        p.onOpen?()
    }

    func closePanel(_ p: PanelState) {
        if p.pinned || p.hover || !p.open { return }
        if editingInside(p.view) { return }
        p.open = false
        layoutAll(animated: true)
    }

    private func editingInside(_ v: NSView) -> Bool {
        guard let fr = window.firstResponder as? NSText, let tf = fr.delegate as? NSView else { return false }
        return tf.isDescendant(of: v)
    }

    func setPinned(_ p: PanelState, _ pinned: Bool) {
        p.pinned = pinned
        for b in p.pinButtons {
            b.title = pinned ? "PINNED" : "PIN"
            b.isOn = pinned
            b.sizeToFit()
        }
        if p === panels["left"] { camBtn.isOn = pinned }
        var pins: [String: Bool] = [:]
        for (n, q) in panels { pins[n] = q.pinned }
        UserDefaults.standard.set(pins, forKey: "prefs.pinnedPanels")
        layoutAll(animated: false)          // PIN / PINNED changed width
        if pinned { openPanel(p) } else { p.hover = p.open && pointerInside(p.view); closePanel(p) }
    }

    func setStripSide(_ side: String, save: Bool) {
        let right = side == "right"
        stripRight = right
        stripBlock.removeFromSuperview()
        if right { rightPanel.addSubview(stripBlock) } else { bottomPanel.addSubview(stripBlock) }
        stripSideBtn.title = right ? "MOVE TO BOTTOM" : "MOVE TO RIGHT"
        stripSideBtn.icon = right ? .stripBottom : .stripRight
        stripSideBtn.toolTip = right ? "Put the filmstrip back along the bottom"
            : "Show the filmstrip as a panel on the right instead of along the bottom"
        stripSideBtn.sizeToFit()
        if save { Prefs.set("stripSide", right ? "right" : "bottom") }
        if let rp = panels["right"] {
            if right && save { openPanel(rp) }
            if !right {
                rp.pinned = false
                rp.open = false
                rightPin.title = "PIN"
                rightPin.isOn = false
                rightPin.sizeToFit()
            }
        }
        layoutAll(animated: false)
        strip.relayout()
        strip.scrollToEnd()
    }

    // MARK: connection

    func send(_ obj: JSONDict) {
        _ = conn.send(obj)
    }

    private func socketOpened() {
        setStatus(Theme.shared.error, "Connected to service, waiting for camera…")
        requestGallery()
        if let d = Prefs.str("destination") { send(["type": "set_destination", "mode": d]) }
        if !Prefs.bool("lcdReview", true) { send(["type": "set_lcd_review", "enabled": false]) }  // Settings > General
        if tlOn {
            send(["type": "tl_mode", "on": true])
            send(["type": "tl_hello"])
        } else {
            send(["type": "tl_status"])   // only answers if a timelapse is on or waiting to be resumed
        }
        if wlOn {
            send(["type": "wl_mode", "on": true])
            send(["type": "wl_status"])
        }
    }

    private func socketClosed() {
        if quitting {
            quitView.show("Closing…")
            return
        }
        setStatus(Theme.shared.error, "Service connection lost — retrying…")
        cameraConnected = false
        shootBtn.isEnabled = false
    }

    /// View > Reconnect: same as reloading the browser window.
    func reconnect() {
        clearSessionView()
        if lvOn { lvState("off", [:]) }
        conn.reconnect()
    }

    // MARK: events from the engine

    func handleEvent(_ e: JSONDict) {
        let type = J.str(e["type"]) ?? ""
        if SnapEvents.forSettings.contains(type) {      // the Settings window listens too
            NotificationCenter.default.post(name: SnapEvents.engine, object: nil, userInfo: ["event": e])
            if type == "settings" { return }
        }
        if type.hasPrefix("tl_") {
            timeLapseEvent(type, e)
            return
        }
        if type.hasPrefix("wl_") {
            wirelessEvent(type, e)
            return
        }
        switch type {
        case "camera_status":
            let status = J.str(e["status"]) ?? ""
            if status == "READY" {
                let was = cameraConnected
                if !was { send(["type": "get_health"]) }
                if let b = J.str(e["battery"]) { batteryLevel = b }
                cameraConnected = true
                settingsList.cameraConnected = true
                if !was && settingsList.advOpen {
                    // the list was left open: fill it once the camera has settled
                    DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) { [weak self] in
                        if let me = self, me.cameraConnected, !me.settingsList.advLoaded { me.settingsList.requestAll() }
                    }
                }
                setStatus(Theme.shared.ready, "Ready")
                modelText.stringValue = J.str(e["model"]) ?? ""
                let b = J.str(e["battery"]) ?? ""
                batteryText.stringValue = b.isEmpty ? "" : "Battery: \(b)"
                shootBtn.isEnabled = true
                lastErrorText = ""
            } else if status == "PREPARING" {
                cameraConnected = false
                settingsList.cameraConnected = false
                setStatus(Theme.shared.error, "Camera found — getting the card ready for tethering…")
                modelText.stringValue = J.str(e["model"]) ?? ""
                shootBtn.isEnabled = false
            } else {
                cameraConnected = false
                settingsList.cameraConnected = false
                settingsList.cameraLost()
                batteryLevel = nil
                cardStorage = []
                updateWarnings()
                bracketRunning = false
                setStatus(Theme.shared.error, "Camera disconnected")
                modelText.stringValue = ""
                batteryText.stringValue = ""
                shootBtn.isEnabled = false
            }
            refreshHud()
            layoutAll(animated: false)

        case "capture_started":
            setCaptureState("Capturing…")

        case "file_received":
            guard let cap = J.dict(e["capture"]) else { break }
            let id = J.str(cap["captureId"]) ?? ""
            let isRaw = J.bool(e["isRaw"])
            let thumb = J.str(e["thumbBase64"]).flatMap { Data(base64Encoded: $0) }
            if !isRaw && !gallery.has(id) {
                // a brand-new shot: its thumbnail and photo appear together, one shot at a time
                let a = Arrival(cap, thumb)
                if J.bool(e["previewPending"]) { awaitingPreview[id] = a } else { queueArrival(a) }
                break
            }
            if mergeIntoArrival(cap) { break }     // its RAW, before the shot itself is on screen
            upsertGalleryItem(cap, thumb: thumb)
            if isRaw && rawView && photo.captureId == id {
                reshowCurrent()
            } else if photo.captureId == id {
                refreshHud()
            }

        case "gallery":
            for c in (J.arr(e["captures"]) ?? []) {
                if let d = c as? JSONDict { gallery.upsert(d) }
            }
            renderFilmstrip()
            for i in gallery.ordered where i.hasJpeg && i.thumbData == nil { requestThumbnail(i.id) }

        case "thumbnail":
            if let id = J.str(e["captureId"]), let b = J.str(e["imageBase64"]), let d = Data(base64Encoded: b),
               let item = gallery.get(id) {
                item.thumbData = d
                strip.thumbChanged(id)
            }

        case "rated_copy":
            let state = J.str(e["state"]) ?? ""
            let n = J.int(e["count"]) ?? 0
            let why = J.str(e["why"]) ?? ""
            if state == "none" {
                setCaptureState("No rated shots with a RAW still on the card — nothing to copy.")
            } else if state == "started" {
                setCaptureState(why == "COPY RATED RAWS pressed"
                    ? "Copying \(n) rated \(plural(n, "RAW")) from the card…"
                    : "Copying \(n) rated \(plural(n, "RAW")) from the card (\(why))…")
            } else if state == "done" {
                setCaptureState("Rated RAWs copied: \(J.int(e["copied"]) ?? 0) — saved next to their JPEGs, with their stars.")
            }
            scheduleRatedCount()

        case "rating_changed":
            scheduleRatedCount()
            let id = J.str(e["captureId"]) ?? ""
            let rating = J.int(e["rating"]) ?? 0
            if let q = findArrival(id) { q.capture["rating"] = rating }
            if let item = gallery.get(id) {
                item.rating = rating
                strip.relayout()
                setCaptureState(rating > 0 ? "\(item.baseName): \(String(repeating: "★", count: rating))"
                                           : "\(item.baseName): rating cleared")
            }

        case "preview_ready":
            let id = J.str(e["captureId"]) ?? ""
            if let waiting = awaitingPreview[id] {
                awaitingPreview[id] = nil
                waiting.preview = e
                queueArrival(waiting)
                break
            }
            if !gallery.has(id) { break }          // from before "Start new session"
            showNewShot(id, e)

        case "transfer_status":
            var parts: [String] = []
            let retrying = J.int(e["retrying"]) ?? 0
            if retrying > 0 { parts.append("⚠ \(retrying) \(plural(retrying, "file")) not copied yet — retrying") }
            let stuckList = J.strings(e["stuck"])
            let stuck = stuckList.count
            if stuck > 0 {
                parts.append("⚠ \(stuck) \(plural(stuck, "file")) not copied, still on the card (" +
                             stuckList.prefix(4).joined(separator: ", ") + (stuck > 4 ? "…" : "") +
                             ") — press RETRY in the top bar, or it tries again when the camera reconnects")
            }
            transferText = parts.joined(separator: " · ")
            retryBtn.isHidden = stuck == 0
            retryBtn.title = "RETRY \(stuck) \(stuck == 1 ? "FILE" : "FILES")"
            let reason = J.str(e["reason"]) ?? ""
            retryBtn.toolTip = reason.isEmpty ? "Try copying the files that failed again"
                                              : "Try copying the files that failed again. Last problem: \(reason)"
            if let rec = J.int(e["recovered"]), rec > 0 { setCaptureState("\(rec) copied (after a retry)") }
            refreshHud()
            layoutAll(animated: false)

        case "notice":
            setCaptureState(J.str(e["message"]) ?? "")

        case "liveview":
            lvState(J.str(e["state"]) ?? "off", e)

        case "liveview_af":
            lvAfResult(J.bool(e["ok"]), J.str(e["detail"]))

        case "liveview_afpoint":
            if !J.bool(e["ok"]) {
                lvPendingAf = nil
                live.pendingAf = nil
                setCaptureState(J.str(e["detail"]) ?? "The focus point didn't move.")
            }

        case "liveview_focus_support":
            let avail = J.bool(e["available"])
            lvFocusSupport = avail
            live.canClick = avail
            if !avail {
                setCaptureState("Live view on — this camera connection doesn't report the focus point, so it can't be shown or moved by clicking.")
            }

        case "liveview_zoom":
            lvZoomValue = J.str(e["value"])
            lvRenderZoom()

        case "raw_queue":
            let n = J.int(e["count"]) ?? 0
            rawPendingText = n > 0 ? "\(n) RAW waiting to copy" : ""
            refreshHud()
            if quitting { showQuitting(n) }

        case "copy_raw":
            refreshHud()

        case "destination":
            setDestinationButtons(J.str(e["mode"]) ?? destination)
            updateWarnings()
            if let ok = e["ok"], !(ok is NSNull), !J.bool(ok), let detail = J.str(e["detail"]), !detail.isEmpty {
                setCaptureState(detail)
            }

        case "quitting":
            quitting = true
            showQuitting(J.int(e["rawCount"]))

        case "quit_done":
            quitView.show("Closing…")

        case "session":
            setSession(J.str(e["folder"]) ?? "")

        case "app_info":
            engineVersion = J.str(e["version"]) ?? ""
            updateVersionText()

        case "session_started":
            clearSessionView()
            let folder = J.str(e["folder"]) ?? ""
            setSession(folder)
            setCaptureState("New session started — photos now go to “\(folder)”")

        case "camera_settings":
            var rows: [JSONDict] = []
            for s in (J.arr(e["settings"]) ?? []) { if let d = s as? JSONDict { rows.append(d) } }
            settingsList.render(rows)

        case "camera_health":
            if let b = J.str(e["battery"]) { batteryLevel = b }
            cardStorage = (J.arr(e["storage"]) ?? []).compactMap { $0 as? JSONDict }
            updateWarnings()

        case "bracket":
            bracketEvent(e)

        case "camera_settings_all":
            var secs: [JSONDict] = []
            for s in (J.arr(e["sections"]) ?? []) { if let d = s as? JSONDict { secs.append(d) } }
            settingsList.renderAll(secs)

        case "setting_changed":
            settingsList.update(name: J.str(e["name"]) ?? "", value: e["value"])

        case "error":
            setStatus(cameraConnected ? Theme.shared.ready : Theme.shared.error, cameraConnected ? "Ready" : "Error")
            lastErrorText = J.str(e["message"]) ?? ""
            errorTimer.schedule(12) { [weak self] in
                self?.lastErrorText = ""
                self?.refreshHud()
            }
            captureState = ""
            refreshHud()

        default:
            break   // lcd_review, screen_test, ... (not shown by the window)
        }
    }

    func updateVersionText() {
        let mine = (Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String) ?? ""
        var s = "Snap \(mine)"
        if !engineVersion.isEmpty { s += " · engine \(engineVersion)" }
        versionText.stringValue = s
        layoutAll(animated: false)
    }

    // MARK: new shots, one at a time

    private func queueArrival(_ a: Arrival) {
        arrivalQueue.append(a)
        scheduleReveal()
    }

    private func scheduleReveal() {
        if revealTimer.isPending || arrivalQueue.isEmpty { return }
        let gap = arrivalQueue.count >= 3 ? revealGapCatchup : revealGap
        let wait = max(0, lastRevealAt + gap - uptime())
        revealTimer.schedule(wait) { [weak self] in
            self?.revealNext()
            self?.scheduleReveal()
        }
    }

    private func revealNext() {
        guard !arrivalQueue.isEmpty else { return }
        let a = arrivalQueue.removeFirst()
        lastRevealAt = uptime()
        if captureState == "Capturing…" { setCaptureState("") }
        let id = a.id
        // a shot that only arrives now because its download needed a retry: it goes into
        // its place in the filmstrip, but doesn't pull the view back from newer shots
        let late = gallery.ordered.contains { $0.capturedAt > a.capturedAt && $0.hasJpeg }
        upsertGalleryItem(a.capture, thumb: a.thumb)
        if late {
            setCaptureState("\(a.baseName) arrived late (after a retry) — it's in the filmstrip")
        } else if let pv = a.preview {
            showNewShot(id, pv)
        } else {
            setCaptureState("\(a.baseName) received")
        }
    }

    private func findArrival(_ id: String) -> Arrival? {
        if let a = awaitingPreview[id] { return a }
        return arrivalQueue.first { $0.id == id }
    }

    private func mergeIntoArrival(_ cap: JSONDict) -> Bool {
        guard let a = findArrival(J.str(cap["captureId"]) ?? "") else { return false }
        let oldRating = J.int(a.capture["rating"]) ?? 0
        var c = cap
        if (J.int(cap["rating"]) ?? 0) == 0 { c["rating"] = oldRating }
        a.capture = c
        return true
    }

    private func clearArrivals() {
        awaitingPreview = [:]
        arrivalQueue = []
        revealTimer.cancel()
    }

    private func showNewShot(_ id: String, _ ev: JSONDict) {
        let shotName = gallery.get(id)?.baseName ?? "New shot"
        if lvOn { lvSetLast(id, shotName) }
        let timing = J.dict(ev["timing"])
        if !autoShow {
            if let t = timing { showShotTiming("\(shotName) (auto-show off)", t) }
            else { setCaptureState("New capture ready (auto-show off) — \(J.num(ev["generationTimeSec"]) ?? 0)s") }
        } else if photo.level > 0 || photo.browse != nil {
            // reviewing a zoomed shot: don't yank it away; show the newest once the zoom is reset
            pendingNewCaptureId = id
            if let t = timing { showShotTiming("\(shotName) (reset zoom to view it)", t) }
            else { setCaptureState("New capture ready — reset zoom (double-click / Esc) to view it") }
        } else {
            setActiveThumb(id)
            let onShown: () -> Void = { [weak self] in if let t = timing { self?.showShotTiming(shotName, t) } }
            if useRaw(id) {
                showLow(id, path: previewPath(id), onShown: onShown)
            } else if let b = J.str(ev["imageBase64"]), let data = Data(base64Encoded: b) {
                showLow(id, data: data, onShown: onShown)
            } else {
                showLow(id, path: previewPath(id), onShown: onShown)
            }
        }
    }

    /// "DSC_0123 · camera 1.20 s · transfer 0.25 s · prepare 0.05 s · on screen 1.55 s after SHOOT · 2.1 MB"
    private func showShotTiming(_ name: String, _ t: JSONDict) {
        let nowS = now()
        var parts = [name]
        if let c = J.num(t["camera"]) { parts.append("camera \(fmtS(c))") }
        if let w = J.num(t["waited"]), w >= 0.05 { parts.append("queued \(fmtS(w))") }
        var transfer = "transfer \(fmtS(J.num(t["transfer"]) ?? 0))"
        if let b = J.num(t["busy"]), b >= 0.05 { transfer += " (camera busy \(fmtS(b)))" }
        parts.append(transfer)
        parts.append("prepare \(fmtS((J.num(t["prepare"]) ?? 0) + (J.num(t["save"]) ?? 0)))")
        if let tr = J.num(t["trigger"]), tr > 0 { parts.append("on screen \(fmtS(nowS - tr)) after SHOOT") }
        else if let an = J.num(t["announced"]), an > 0 { parts.append("on screen \(fmtS(nowS - an)) after the camera announced it") }
        parts.append(String(format: "%.1f MB", (J.num(t["bytes"]) ?? 0) / 1e6))
        timingText.stringValue = "· " + parts.joined(separator: " · ")
        timingText.toolTip = parts.joined(separator: " · ")
        layoutAll(animated: false)
    }

    // MARK: HUD

    func setCaptureState(_ text: String) {
        captureState = text
        captureStateTimer.cancel()
        if !text.isEmpty {
            captureStateTimer.schedule(8) { [weak self] in
                self?.captureState = ""
                self?.refreshHud()
            }
        }
        refreshHud()
    }

    func setStatus(_ color: NSColor, _ text: String) {
        statusDot.color = color
        hud.dotColor = color
        statusText.stringValue = text
        layoutAll(animated: false)
    }

    private func setSession(_ folder: String) {
        sessionFolder = folder
        sessionText.stringValue = folder
        layoutAll(animated: false)
    }

    func updateZoomBadge() { refreshHud() }

    func refreshHud() {
        let t = Theme.shared
        var parts: [HudView.Part] = []
        parts.append(HudView.Part(text: captureState, color: t.text, tag: nil))
        parts.append(HudView.Part(text: rawPendingText, color: t.warn, tag: nil))
        parts.append(HudView.Part(text: transferText, color: t.warn, tag: nil))
        parts.append(HudView.Part(text: lastErrorText, color: t.error, tag: nil))
        if photo.level > 0 {
            parts.append(HudView.Part(text: "\(photo.level * 100)%" + (photo.nativeScale ? "" : " (preview res)"),
                                      color: t.text, tag: t.border))
        }
        if rawView, let id = photo.captureId, let item = gallery.get(id) {
            if item.hasRaw {
                parts.append(HudView.Part(text: "RAW", color: t.ready, tag: t.ready))
            } else {
                let s = item.rawPending ? "JPEG · RAW still on card"
                    : (destination == "card" ? "JPEG · RAW stays on the card" : "JPEG · no RAW")
                parts.append(HudView.Part(text: s, color: t.warn, tag: t.warn))
            }
        }
        if overlayOn && overlayImage != nil && overlayHiddenForOrientation {
            parts.append(HudView.Part(text: "OVERLAY HIDDEN · other orientation", color: t.dim, tag: t.border))
        }
        hud.parts = parts
        let hs = hud.preferredSize()
        hud.setFrameSize(hs)
    }

    // MARK: requests

    func requestGallery() { send(["type": "get_gallery"]) }
    func requestThumbnail(_ id: String) { send(["type": "get_thumbnail", "captureId": id]) }
    func sendRating(_ id: String, _ rating: Int) { send(["type": "set_rating", "captureId": id, "rating": rating]) }
    func setCameraSetting(_ name: String, _ value: String) { send(["type": "set_camera_setting", "name": name, "value": value]) }
    func requestSettings() {
        lastSettingsRequestAt = now()
        send(["type": "get_camera_settings"])
        if settingsList.advOpen { settingsList.requestAll() }
    }
    func requestAllSettings() { send(["type": "get_all_camera_settings"]) }

    func shoot() {
        if !cameraConnected { return }
        if tlBlocks("The timelapse is taking the pictures. Pause it to take your own shot.") { return }
        if bracketArmed { fireBracket(); return }
        send(["type": "capture"])
    }

    private func rateShownShot(_ n: Int) {
        guard let id = photo.captureId, gallery.has(id) else {
            setCaptureState("No photo on screen to rate.")
            return
        }
        sendRating(id, n)
    }

    /// Hand the keyboard back to the photo (Space / arrows), and let the
    /// settings panel slide away if the pointer has left it.
    func focusPhoto() {
        window.makeFirstResponder(photo)
        if let p = panels["left"], !p.hover {
            DispatchQueue.main.async { [weak self] in self?.scheduleHide(p) }
        }
    }

    // MARK: picture paths

    func useRaw(_ id: String) -> Bool { return rawView && (gallery.get(id)?.hasRaw ?? false) }
    func jpegFullPath(_ id: String) -> String { return "/capture/\(id)/full.jpg" }
    func fullPath(_ id: String) -> String { return jpegFullPath(id) + (useRaw(id) ? "?raw=1" : "") }
    func previewPath(_ id: String) -> String { return "/capture/\(id)/preview.jpg" + (useRaw(id) ? "?raw=1" : "") }
    func focusPath(_ id: String) -> String { return "/capture/\(id)/focus.json" }

    /// Full-resolution original; a RAW rendering that fails falls back to the camera JPEG.
    func loadFullFor(_ id: String, _ completion: @escaping (Picture?) -> Void) {
        let path = fullPath(id)
        ImageLoader.shared.loadFull(path) { [weak self] pic in
            guard let me = self else { return }
            if pic == nil && path != me.jpegFullPath(id) {
                me.setCaptureState("Couldn't render the RAW for this shot — showing the JPEG")
                ImageLoader.shared.loadFull(me.jpegFullPath(id), completion: completion)
            } else {
                completion(pic)
            }
        }
    }

    private func slowMsg(_ id: String) -> String {
        return useRaw(id) ? "Decoding RAW… (a few seconds per shot)" : "Loading full resolution…"
    }

    // MARK: photo view: fit / 100% / 200%

    func showLow(_ id: String, path: String? = nil, data: Data? = nil, onShown: (() -> Void)? = nil) {
        photo.lowToken += 1
        let token = photo.lowToken
        photo.browse = nil
        photo.hiPending = nil
        let isRaw = (path ?? "").contains("raw=1")
        let slow = Delay()
        if isRaw {
            slow.schedule(0.3) { [weak self] in
                guard let me = self, token == me.photo.lowToken else { return }
                me.setCaptureState("Decoding RAW… (a few seconds per shot)")
            }
        }
        let done: (Picture?) -> Void = { [weak self] pic in
            slow.cancel()
            guard let me = self, token == me.photo.lowToken else { return }
            guard let pic = pic else {
                if isRaw {
                    me.setCaptureState("Couldn't render the RAW for this shot — showing the JPEG")
                    ImageLoader.shared.load("/capture/\(id)/preview.jpg") { [weak me] p2 in
                        guard let me2 = me, token == me2.photo.lowToken else { return }
                        if let p2 = p2 { me2.lowLoaded(id, p2, onShown) } else { me2.setCaptureState("Couldn't load that photo.") }
                    }
                } else {
                    me.setCaptureState("Couldn't load that photo.")
                }
                return
            }
            if isRaw { me.setCaptureState("") }
            me.lowLoaded(id, pic, onShown)
        }
        if let d = data {
            ImageLoader.shared.decode(d, tag: "new:" + id, completion: done)
        } else {
            ImageLoader.shared.load(path ?? previewPath(id), completion: done)
        }
    }

    private func lowLoaded(_ id: String, _ pic: Picture, _ onShown: (() -> Void)?) {
        photo.low = pic
        photo.lowFor = id
        photo.captureId = id
        photo.level = 0
        photo.hi = nil
        photo.hiFor = nil
        photo.render()
        onShotChanged()
        onShown?()
    }

    /// Load a shot's fit-view preview in the background without touching zoom.
    private func refreshLowSilently(_ id: String) {
        photo.lowToken += 1
        let token = photo.lowToken
        ImageLoader.shared.load(previewPath(id)) { [weak self] pic in
            guard let me = self, let pic = pic, token == me.photo.lowToken, me.photo.captureId == id else { return }
            me.photo.low = pic
            me.photo.lowFor = id
            if me.photo.level == 0 { me.photo.render() }
        }
    }

    func resetZoom() {
        if photo.level == 0 && photo.hiPending == nil && photo.browse == nil { return }
        photo.hiPending = nil
        photo.browse = nil
        if let id = pendingNewCaptureId, autoShow {
            pendingNewCaptureId = nil
            photo.level = 0
            setActiveThumb(id)
            showLow(id, path: previewPath(id))
            return
        }
        if let id = photo.captureId, photo.lowFor != id {
            // browsed while zoomed and the fit-size preview isn't in yet: keep the
            // zoomed picture up until it is
            showLow(id, path: previewPath(id))
            return
        }
        photo.level = 0
        photo.render()
    }

    private func goToLevel(_ level: Int, _ cx: CGFloat, _ cy: CGFloat) {
        guard photo.low != nil, let id = photo.captureId else { return }
        if level == 0 { resetZoom(); return }
        if photo.hiPending != nil || photo.browse != nil { return }     // already loading
        if photo.hi != nil && photo.hiFor == id {
            applyLevel(level, cx, cy, nil)
            return
        }
        // first zoom on this shot: load the full-resolution original, then zoom in on the spot clicked
        let uv = photo.normalizedPoint(cx, cy)
        let pending = PhotoView.HiPending(id, level, cx, cy, uv.0, uv.1)
        photo.hiPending = pending
        let slow = Delay()
        slow.schedule(0.25) { [weak self] in
            guard let me = self, me.photo.hiPending === pending else { return }
            me.setCaptureState(me.slowMsg(id))
        }
        loadFullFor(id) { [weak self] full in
            slow.cancel()
            guard let me = self, me.photo.hiPending === pending else { return }
            let loaded = full
            guard let full = loaded, me.photo.captureId == id else {
                me.photo.hiPending = nil
                if loaded == nil { me.setCaptureState("Couldn't load the full-resolution photo.") }
                return
            }
            me.photo.hi = full
            me.photo.hiFor = id
            me.photo.hiPending = nil
            me.setCaptureState("")
            me.applyLevel(pending.level, pending.cx, pending.cy, (pending.u, pending.v))
        }
    }

    private func applyLevel(_ level: Int, _ cx: CGFloat, _ cy: CGFloat, _ uv: (CGFloat, CGFloat)?) {
        let p = uv ?? photo.normalizedPoint(cx, cy)
        guard let hi = photo.hi else { return }
        photo.level = level
        let s = photo.levelScale(level)
        photo.tx = cx - p.0 * hi.w * s
        photo.ty = cy - p.1 * hi.h * s
        photo.render()
        if level > 0, let id = photo.captureId { preloadNeighbours(id) }
    }

    func cycleZoom(_ cx: CGFloat, _ cy: CGFloat) {
        goToLevel((photo.level + 1) % 3, cx, cy)
    }

    /// Show another shot. In fit view a normal preview load; while zoomed the
    /// new shot opens at the SAME zoom level on the SAME spot of the frame.
    func showShot(_ id: String) {
        pendingNewCaptureId = nil
        if lvShowing { lvShow(false) }      // looking at a shot: the live picture steps aside (L brings it back)
        setActiveThumb(id)
        if photo.level > 0 && photo.hi != nil {
            browseZoomed(id)
        } else {
            showLow(id, path: previewPath(id))
        }
    }

    private func browseZoomed(_ id: String) {
        let W = photo.W, H = photo.H
        let level = photo.level
        let uv = photo.normalizedPoint(W / 2, H / 2)
        let b = PhotoView.Browse(id)
        photo.browse = b
        photo.hiPending = nil
        let slow = Delay()
        slow.schedule(0.25) { [weak self] in
            guard let me = self, me.photo.browse === b else { return }
            me.setCaptureState(me.slowMsg(id))
        }
        loadFullFor(id) { [weak self] full in
            slow.cancel()
            guard let me = self, me.photo.browse === b else { return }    // user moved on again
            me.photo.browse = nil
            guard let full = full else {
                me.setCaptureState("Couldn't load that photo at full resolution.")
                return
            }
            me.photo.captureId = id
            me.photo.hi = full
            me.photo.hiFor = id
            me.setCaptureState("")
            me.applyLevel(level, W / 2, H / 2, uv)
            me.refreshLowSilently(id)           // so zooming back out shows this shot
            me.onShotChanged()
        }
    }

    private func preloadNeighbours(_ id: String) {
        if rawView { return }                   // RAW decodes are heavy: only what's asked for
        let items = gallery.filtered(minRating: activeFilterMin)
        guard let i = items.index(where: { $0.id == id }) else { return }
        for j in [i + 1, i - 1] where j >= 0 && j < items.count && items[j].hasJpeg {
            loadFullFor(items[j].id) { _ in }
        }
    }

    private func onShotChanged() {
        refreshHud()
        if focusEnabled { updateLoupe() }
        if photo.level > 0, let id = photo.captureId { preloadNeighbours(id) }
    }

    private func clearSessionView() {
        clearArrivals()
        gallery.clear()
        activeId = nil
        pendingNewCaptureId = nil
        ImageLoader.shared.clearFull()
        focusCache = [:]
        photo.lowToken += 1
        photo.browse = nil
        photo.hiPending = nil
        photo.level = 0
        photo.captureId = nil
        photo.low = nil
        photo.lowFor = nil
        photo.hi = nil
        photo.hiFor = nil
        photo.afPrimary = nil
        photo.afOthers = []
        photo.render()
        renderFilmstrip()
        if focusEnabled { updateLoupe() }
        refreshHud()
    }

    private func reshowCurrent() {
        guard let id = photo.captureId else { refreshHud(); return }
        if photo.level > 0 && photo.hi != nil { browseZoomed(id) } else { showLow(id, path: previewPath(id)) }
        if focusEnabled { updateLoupe() }
    }

    // MARK: filmstrip

    private func upsertGalleryItem(_ cap: JSONDict, thumb: Data?) {
        let (item, isNew) = gallery.upsert(cap, thumb: thumb)
        scheduleRatedCount()
        if isNew { strip.setItems(gallery.ordered) } else if thumb != nil { strip.thumbChanged(item.id) } else { strip.itemChanged(item.id) }
        if !isNew { strip.relayout() }
        if item.hasJpeg && item.thumbData == nil { requestThumbnail(item.id) }
        if isNew { strip.scrollToEnd() }        // a brand-new capture: scroll it into view
    }

    private func renderFilmstrip() {
        strip.setItems(gallery.ordered)
        strip.activeId = activeId
        scheduleRatedCount()
    }

    private func setActiveThumb(_ id: String) {
        activeId = id
        strip.activeId = id
    }

    private func navigate(_ direction: Int) {
        let items = gallery.filtered(minRating: activeFilterMin)
        if items.isEmpty { return }
        let current = photo.browse?.captureId ?? activeId
        var index = items.index(where: { $0.id == current }) ?? -1
        if index == -1 {
            index = items.count - 1             // nothing selected yet: start at the newest
        } else {
            index = direction > 0 ? min(items.count - 1, index + 1) : max(0, index - 1)
        }
        let target = items[index]
        if target.id == current && photo.captureId == target.id { return }
        showShot(target.id)
        strip.scrollIntoView(target.id)
    }

    // MARK: focus checker

    func setFocusCheck(_ on: Bool) {
        focusEnabled = on
        Prefs.set("focusCheck", on)
        focusBtn.isOn = on
        loupe.isHidden = !on
        if on {
            applyLoupeGeometry()
            updateLoupe()
        } else {
            photo.afPrimary = nil
            photo.afOthers = []
        }
        layoutAll(animated: false)
    }

    func setLoupeZoom(_ z: Int) {
        loupeZoom = z
        Prefs.set("loupeZoom", z)
        loupe.zoom = z
    }

    private func loadFocus(_ id: String, _ completion: @escaping (JSONDict?) -> Void) {
        if let d = focusCache[id] { completion(d); return }
        ImageLoader.shared.loadJSON(focusPath(id)) { [weak self] d in
            if let d = d, let me = self {
                // "still reading" answers aren't kept
                let reason = (J.str(d["reason"]) ?? "").lowercased()
                if J.bool(d["found"]) || !reason.contains("try again") { me.focusCache[id] = d }
            }
            completion(d)
        }
    }

    private static func box(_ v: Any?) -> NSRect? {
        guard let b = J.dict(v), let x = J.num(b["x"]), let y = J.num(b["y"]) else { return nil }
        return NSRect(x: x, y: y, width: J.num(b["w"]) ?? 0, height: J.num(b["h"]) ?? 0)   // origin = centre
    }

    func updateLoupe() {
        let id = photo.captureId
        focusToken += 1
        let token = focusToken
        focusData = nil
        focusDataFor = id
        loupe.picture = nil
        loupe.primary = nil
        loupe.label = ""
        updateAfOverlay()
        guard let cid = id else {
            loupe.message = "No photo yet."
            return
        }
        let item = gallery.get(cid)
        loupe.message = "Reading focus point…"
        loadFocus(cid) { [weak self] d in
            guard let me = self, token == me.focusToken else { return }
            guard let d = d else {
                me.loupe.message = "Couldn't read the focus point for this shot."
                return
            }
            me.focusData = d
            me.loupe.label = (item != nil ? item!.baseName + " · " : "") + (J.str(d["label"]) ?? "")
            me.updateAfOverlay()
            me.loupe.message = J.bool(d["found"]) ? "Loading…" : ""
            me.loadFullFor(cid) { [weak self] full in
                guard let me2 = self, token == me2.focusToken else { return }
                me2.loupe.picture = full
                me2.drawLoupe()
            }
        }
    }

    private func drawLoupe() {
        guard let d = focusData, loupe.picture != nil else { return }
        if J.bool(d["found"]) {
            loupe.primary = ShootingController.box(d["primary"])
            loupe.message = ""
        } else {
            loupe.primary = nil
            loupe.message = (J.str(d["reason"]).flatMap { $0.isEmpty ? nil : $0 } ?? "No focus point recorded.") +
                " Showing the center of the frame."
        }
        loupe.needsDisplay = true
    }

    /// AF boxes on the main photo.
    private func updateAfOverlay() {
        guard focusEnabled, let d = focusData, J.bool(d["found"]), focusDataFor == photo.captureId else {
            photo.afPrimary = nil
            photo.afOthers = []
            photo.needsDisplay = true
            return
        }
        photo.afPrimary = ShootingController.box(d["primary"])
        var others: [NSRect] = []
        for o in (J.arr(d["others"]) ?? []) { if let b = ShootingController.box(o) { others.append(b) } }
        photo.afOthers = others
        photo.needsDisplay = true
    }

    private func loupeSize() -> NSSize {
        if let s = UserDefaults.standard.dictionary(forKey: "prefs.loupeSize"),
           let w = J.num(s["w"]), let h = J.num(s["h"]) {
            return NSSize(width: max(180, w), height: max(200, h))
        }
        return NSSize(width: 300, height: 330)
    }

    private func clampLoupePos(_ p: NSPoint) -> NSPoint {
        let maxX = max(0, root.bounds.width - 60), maxY = max(0, root.bounds.height - 40)
        return NSPoint(x: clamp(p.x, 0, maxX), y: clamp(p.y, 0, maxY))
    }

    func applyLoupeGeometry() {
        let sz = loupe.frame.width >= 180 ? loupe.frame.size : loupeSize()
        let W = root.bounds.width
        let pos = UserDefaults.standard.dictionary(forKey: "prefs.loupePos")
        if loupeDocked || (loupe.frame.width < 180 && pos == nil) {
            let right = carvedPane?.frame.minX ?? (W - rightPanelWidth())   // a mode's pane: left of it
            loupe.frame = NSRect(x: right - 12 - sz.width, y: 12, width: sz.width, height: sz.height)
        } else if loupe.frame.width >= 180 {
            // floating where it was put: just keep it on screen
            loupe.frame = NSRect(origin: clampLoupePos(loupe.frame.origin), size: sz)
        } else if let pos = pos, let x = J.num(pos["x"]), let y = J.num(pos["y"]) {
            loupe.frame = NSRect(origin: clampLoupePos(NSPoint(x: x, y: y)), size: sz)
        }
    }

    func loupeMoved(to p: NSPoint) {
        loupeDocked = false
        loupe.setFrameOrigin(clampLoupePos(p))
    }

    func loupeResized(to s: NSSize) {
        if loupeDocked {
            loupe.frame = NSRect(x: loupe.frame.maxX - s.width, y: loupe.frame.minY, width: s.width, height: s.height)
        } else {
            loupe.setFrameSize(s)
        }
        loupe.needsDisplay = true
    }

    func loupeDragEnded(resized: Bool) {
        if resized {
            UserDefaults.standard.set(["w": Double(loupe.frame.width), "h": Double(loupe.frame.height)], forKey: "prefs.loupeSize")
        } else {
            Prefs.set("loupeDocked", false)
            UserDefaults.standard.set(["x": Double(loupe.frame.minX), "y": Double(loupe.frame.minY)], forKey: "prefs.loupePos")
        }
        layoutAll(animated: false)       // the photo can use the full width again
    }

    func dockLoupe() {
        loupeDocked = true
        Prefs.set("loupeDocked", true)
        layoutAll(animated: false)
    }

    // MARK: full screen, quit, new session

    func toggleFullscreen() { window.toggleFullScreen(nil) }

    func windowDidEnterFullScreen(_ notification: Notification) { fullScreenChanged(true) }
    func windowDidExitFullScreen(_ notification: Notification) { fullScreenChanged(false) }
    private func fullScreenChanged(_ on: Bool) {
        fullscreenBtn.title = on ? "EXIT FULL SCREEN" : "FULL SCREEN"
        fullscreenBtn.icon = on ? .exitFullScreen : .fullScreen
        fullscreenBtn.sizeToFit()
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.05) { [weak self] in self?.layoutAll(animated: false) }
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        // closing the shooting window quits the app (cleanly); the window stays
        // up showing "Quitting…" until the camera is closed
        NSApp.terminate(nil)
        return false
    }

    func windowDidEndLiveResize(_ notification: Notification) { saveWindowFrame() }
    func windowDidMove(_ notification: Notification) { saveWindowFrame() }

    private func askQuit() {
        if quitting { return }
        if !Prefs.bool("quit.ask", true) && !tlPane.isActive {   // Settings > General > Quitting
            if !conn.send(["type": "quit_app"]) { onQuitRequested?(); return }
            quitting = true
            engineQuitRequested = true
            showQuitting(nil)
            return
        }
        let tlNote = tlPane.isActive ? "\n\nA timelapse is on: it stops taking frames now, and Snap offers to carry on with it next time." : ""
        confirm.ask(title: "Quit Snap?",
                    text: "The camera connection is closed properly and any RAW files still on the card are copied first." + tlNote,
                    ok: "Quit") { [weak self] ok in
            guard let me = self, ok else { return }
            if !me.conn.send(["type": "quit_app"]) {
                me.onQuitRequested?()           // engine already gone
                return
            }
            me.quitting = true
            me.engineQuitRequested = true
            me.showQuitting(nil)
        }
    }

    /// True once QUIT was sent to the engine (it is already shutting down).
    var engineQuitRequested = false

    /// Called when quitting from the menu / Cmd-Q / the close button.
    func nativeQuitting() {
        quitting = true
        showQuitting(nil)
    }

    func showQuitting(_ rawCount: Int?) {
        let n = rawCount ?? 0
        quitView.show(n > 0
            ? "Closing the camera connection and copying \(n) RAW \(plural(n, "file")) still on the card…"
            : "Closing the camera connection…")
        if confirm.isOpen { confirm.finish(false) }
    }

    private func askNewSession() {
        if tlBlocks("Pause or stop the timelapse before starting a new Snap session.") { return }
        let wherE = sessionFolder.isEmpty ? "the current session folder" : "“\(sessionFolder)”"
        confirm.ask(title: "Start a new session?",
                    text: "The filmstrip will be cleared. Photos already taken stay saved in \(wherE). New photos will go into a new session folder.",
                    ok: "Start New Session") { [weak self] ok in
            if ok { self?.send(["type": "new_session"]) }
        }
    }

    // MARK: RAW VIEW, SAVE TO, COPY RATED RAWS

    func setRawView(_ on: Bool) {
        rawView = on
        Prefs.set("rawView", on)
        rawBtn.isOn = on
        setCaptureState(on ? "RAW view on — shots are decoded from the RAW file (slower)" : "RAW view off — showing the camera JPEG")
        reshowCurrent()
    }

    private func setDestinationButtons(_ mode: String) {
        destination = mode
        destSeg.selected = mode
        refreshHud()
    }

    private func chooseDestination(_ mode: String) {
        if tlBlocks("SAVE TO can't change while the timelapse is taking pictures. Pause it first.") {
            setDestinationButtons(destination)
            return
        }
        Prefs.set("destination", mode)
        setDestinationButtons(mode)
        send(["type": "set_destination", "mode": mode])
        let msg: [String: String] = [
            "card": "SAVE TO CARD — the camera keeps everything on its card; the app shows each shot (RAWs stay on the card)",
            "computer": "SAVE TO COMPUTER — straight to the computer, nothing on the card (no card needed)",
            "both": "SAVE TO BOTH — on the card and copied to the computer, RAWs included",
        ]
        setCaptureState(msg[mode] ?? "")
    }

    private func scheduleRatedCount() {
        if ratedCountDelay.isPending { return }
        ratedCountDelay.schedule(0.15) { [weak self] in self?.updateRatedCount() }
    }

    private func updateRatedCount() {
        let n = gallery.ratedOnCardCount
        ratedBtn.title = n > 0 ? "COPY RATED RAWS (\(n))" : "COPY RATED RAWS"
        ratedBtn.isOn = n > 0
        ratedBtn.sizeToFit()
        layoutAll(animated: false)
    }

    // MARK: live view

    private func setLiveView(_ on: Bool) {
        if on && tlBlocks("Live view waits while the timelapse is taking pictures. Pause it first.") { return }
        if on && !cameraConnected {
            setCaptureState("Connect the camera to use live view.")
            return
        }
        send(["type": "liveview", "on": on])
        lvState(on ? "starting" : "off", [:])
    }

    private func lvState(_ state: String, _ ev: JSONDict) {
        if state == "starting" || state == "on" {
            let was = lvOn
            lvOn = true
            lvRunning = state == "on"
            lvBtn.isOn = true
            if !was {
                lvShown = []
                lvLastFrameAt = 0
                lvLastShotId = nil
                lvFocus = nil
                lvPendingAf = nil
                live.focus = nil
                live.pendingAf = nil
                live.afFlash = nil
                live.last.isHidden = true
                live.waiting = "Starting live view…"
                live.picture = nil
                lvShow(true)
                feed.start()
                lvTickTimer?.invalidate()
                lvTickTimer = Timer.scheduledTimer(withTimeInterval: 0.5, repeats: true) { [weak self] _ in self?.lvTick() }
                setCaptureState("Live view on — click the picture to move the focus point, A focuses, Z zooms, G grid, L turns it off")
            }
            if state == "on" {
                let z = J.dict(ev["zoomChoices"])
                lvZoomChoices = z != nil ? J.strings(z!["choices"]) : nil
                lvZoomValue = z != nil ? J.str(z!["value"]) : nil
                lvRenderZoom()
            }
            layoutAll(animated: false)
            return
        }
        // off
        let was = lvOn
        lvOn = false
        lvRunning = false
        feed.stop()
        lvTickTimer?.invalidate()
        lvTickTimer = nil
        lvBtn.isOn = false
        lvShow(false)
        lvBack.isHidden = true
        live.picture = nil
        if was {
            let reason = J.str(ev["reason"]) ?? ""
            setCaptureState(reason.isEmpty ? "Live view off" : "Live view off — \(reason)")
        }
        layoutAll(animated: false)
    }

    func lvShow(_ show: Bool) {
        lvShowing = show && lvOn
        live.isHidden = !lvShowing
        lvBack.isHidden = !lvOn || lvShowing
        layoutAll(animated: false)
    }

    private func lvFrame(_ img: CGImage, _ focusHeader: String?) {
        live.natural = NSSize(width: img.width, height: img.height)
        live.picture = img
        lvSetFocus(focusHeader)
        live.waiting = nil
        let t = uptime()
        lvLastFrameAt = t
        lvShown.append(t)
        lvTick()
    }

    func lvTick() {
        let t = uptime()
        lvShown = lvShown.filter { t - $0 < 2 }
        let stalled = lvLastFrameAt == 0 || t - lvLastFrameAt > 1.5
        live.stalled = stalled
        live.fps.stringValue = stalled ? (lvLastFrameAt > 0 ? "waiting…" : "") : "\(Int((Double(lvShown.count) / 2).rounded())) fps"
        if let f = live.afFlash, t - f.t >= 2.5 { live.afFlash = nil }
    }

    private var lvAtFit: Bool {
        guard let choices = lvZoomChoices, !choices.isEmpty, let v = lvZoomValue else { return true }
        let l = v.lowercased()
        return l.contains("entire") || l.contains("full") || l.contains("fit")
    }

    private func lvSetFocus(_ header: String?) {
        guard let f = LiveFocus(header: header) else {
            lvFocus = nil
            live.focus = nil
            return
        }
        lvFocus = f
        // a click moved it: the camera has caught up once its frames show the new spot
        if let p = lvPendingAf, abs(f.x - p.x) <= f.w / 2 && abs(f.y - p.y) <= f.h / 2 { lvPendingAf = nil }
        if let p = lvPendingAf, uptime() - p.t > 2 { lvPendingAf = nil }
        live.atFit = lvAtFit
        live.pendingAf = lvPendingAf
        live.focus = f
    }

    func lvClickFocus(fx: CGFloat, fy: CGFloat) {
        if !lvRunning { return }
        if lvFocusSupport == false || lvFocus == nil {
            setCaptureState("The focus point isn't reported by this camera connection, so it can't be moved by clicking.")
            return
        }
        if !lvAtFit {
            setCaptureState("Zoom back to FIT (Z) to move the focus point by clicking.")
            return
        }
        if fx < 0 || fx > 1 || fy < 0 || fy > 1 { return }      // on the black bars
        guard let f = lvFocus else { return }
        lvPendingAf = (x: min(max(fx * f.W, f.w / 2), f.W - f.w / 2),
                       y: min(max(fy * f.H, f.h / 2), f.H - f.h / 2), t: uptime())
        live.afFlash = nil
        live.pendingAf = lvPendingAf
        send(["type": "liveview_afpoint", "fx": Double(fx), "fy": Double(fy), "af": lvAfOnClick])
        if lvAfOnClick { lvAfBusy() }
    }

    private func lvSetAfOnClick(_ on: Bool) {
        lvAfOnClick = on
        Prefs.set("lvAfOnClick", on)
        live.afClickBtn.isOn = on
        live.afClickBtn.onColor = Theme.shared.warn
    }

    private func lvSetGrid(_ on: Bool) {
        lvGrid = on
        Prefs.set("lvGrid", on)
        live.grid = on
        live.gridBtn.onColor = Theme.shared.warn
    }

    private func lvAfBusy() {
        afResetDelay.cancel()
        live.afBtn.stateColor = Theme.shared.warn
        live.afBtn.title = "AF…"
    }

    private func lvAutofocus() {
        if !lvRunning {
            setCaptureState("Autofocus works once the live picture is showing.")
            return
        }
        lvAfBusy()
        send(["type": "liveview_af"])
    }

    private func lvAfResult(_ ok: Bool, _ detail: String?) {
        live.afBtn.stateColor = ok ? Theme.shared.ready : Theme.shared.error
        live.afBtn.title = ok ? "AF ✓" : "AF ✗"
        live.afFlash = (ok: ok, t: uptime())
        DispatchQueue.main.asyncAfter(deadline: .now() + 2.6) { [weak self] in self?.lvTick() }
        if !ok { setCaptureState("The camera couldn't focus there (or its lens is set to manual focus).") }
        afResetDelay.schedule(1.5) { [weak self] in
            self?.live.afBtn.stateColor = nil
            self?.live.afBtn.title = "AF"
        }
    }

    private func lvRenderZoom() {
        let choices = lvZoomChoices ?? []
        live.zoomSeg.items = choices.map { c in
            let l = c.lowercased()
            let label = (l.contains("entire") || l.contains("full") || l.contains("fit")) ? "FIT"
                : c.components(separatedBy: .whitespaces).joined()
            return ThemedSegmented.Item(key: c, title: label, tip: "Magnify around the camera's focus point (Z steps through)")
        }
        live.zoomSeg.selected = lvZoomValue
        live.zoomSeg.isHidden = choices.count < 2
        live.atFit = lvAtFit
        layoutAll(animated: false)
    }

    private func lvSetZoom(_ c: String) {
        lvZoomValue = c
        lvRenderZoom()
        send(["type": "liveview_zoom", "value": c])
    }

    private func lvStepZoom(_ dir: Int) {
        guard let choices = lvZoomChoices, choices.count >= 2 else { return }
        let i = max(0, choices.index(of: lvZoomValue ?? "") ?? 0)
        lvSetZoom(choices[(i + dir + choices.count) % choices.count])
    }

    private func lvSetLast(_ id: String, _ name: String) {
        lvLastShotId = id
        live.last.isHidden = false
        live.last.name = "\(name) — click to look at it"
        // its thumbnail now, the sharper preview once the file is saved
        if let d = gallery.get(id)?.thumbData { live.last.image = NSImage(data: d) }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.4) { [weak self] in
            guard let me = self, me.lvLastShotId == id else { return }
            ImageLoader.shared.load(me.previewPath(id)) { [weak self] pic in
                guard let me2 = self, me2.lvLastShotId == id, let pic = pic else { return }
                me2.live.last.image = NSImage(cgImage: pic.image, size: NSSize(width: pic.w, height: pic.h))
            }
        }
    }

    // MARK: overlay

    static let overlayTypes = ["png", "tif", "tiff", "psd", "gif", "jpg", "jpeg", "heic", "webp"]
    var overlayImage: CGImage?
    var overlayOn = Prefs.bool("overlayOn", true)
    var overlayOpacity = Prefs.d.object(forKey: "prefs.overlayOpacity") == nil ? 1.0 : Prefs.d.double(forKey: "prefs.overlayOpacity")
    var overlayName = Prefs.str("overlayName") ?? ""
    private var overlayHiddenForOrientation = false

    /// Where the app keeps its own copy (so moving or deleting the original doesn't lose it).
    private var overlayStore: URL {
        let base = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        return base.appendingPathComponent("CameraTether", isDirectory: true)
    }

    private func loadSavedOverlay() {
        let fm = FileManager.default
        guard let files = try? fm.contentsOfDirectory(at: overlayStore, includingPropertiesForKeys: nil, options: []) else {
            updateOverlayButton()
            return
        }
        if let u = files.first(where: { $0.lastPathComponent.hasPrefix("overlay.") }),
           let data = try? Data(contentsOf: u), let img = ImageDecode.upright(data) {
            overlayImage = img
        }
        updateOverlayButton()
    }

    @discardableResult
    func setOverlay(from url: URL) -> Bool {
        guard let data = try? Data(contentsOf: url), let img = ImageDecode.upright(data) else {
            setCaptureState("That file couldn't be opened as a picture.")
            return false
        }
        let fm = FileManager.default
        try? fm.createDirectory(at: overlayStore, withIntermediateDirectories: true, attributes: nil)
        if let old = try? fm.contentsOfDirectory(at: overlayStore, includingPropertiesForKeys: nil, options: []) {
            for u in old where u.lastPathComponent.hasPrefix("overlay.") { try? fm.removeItem(at: u) }
        }
        let ext = url.pathExtension.isEmpty ? "png" : url.pathExtension.lowercased()
        try? data.write(to: overlayStore.appendingPathComponent("overlay." + ext))
        overlayImage = img
        overlayName = url.lastPathComponent
        Prefs.set("overlayName", overlayName)
        let hasAlpha: Bool
        switch img.alphaInfo {
        case .none, .noneSkipFirst, .noneSkipLast: hasAlpha = false
        default: hasAlpha = true
        }
        setOverlayOn(true)
        setCaptureState(hasAlpha ? "Overlay on: \(overlayName) (O shows / hides it)"
                                 : "Overlay on: \(overlayName) — it has no transparency, so lower its opacity (View > Overlay Opacity) to see the photo through it")
        return true
    }

    func chooseOverlay() {
        let p = NSOpenPanel()
        p.title = "Choose an Overlay"
        p.message = "A PNG with transparency works best. It is stretched over the photo's frame."
        p.allowedFileTypes = ShootingController.overlayTypes
        p.canChooseDirectories = false
        p.allowsMultipleSelection = false
        p.beginSheetModal(for: window) { [weak self] r in
            if r == NSApplication.ModalResponse.OK, let u = p.url { self?.setOverlay(from: u) }
        }
    }

    func removeOverlay() {
        let fm = FileManager.default
        if let old = try? fm.contentsOfDirectory(at: overlayStore, includingPropertiesForKeys: nil, options: []) {
            for u in old where u.lastPathComponent.hasPrefix("overlay.") { try? fm.removeItem(at: u) }
        }
        overlayImage = nil
        overlayName = ""
        Prefs.set("overlayName", nil)
        updateOverlayButton()
        redrawOverlay()
        setCaptureState("Overlay removed")
    }

    func setOverlayOn(_ on: Bool) {
        overlayOn = on
        Prefs.set("overlayOn", on)
        updateOverlayButton()
        redrawOverlay()
    }

    func setOverlayOpacity(_ v: Double) {
        overlayOpacity = clamp(v, 0.05, 1)
        Prefs.set("overlayOpacity", overlayOpacity)
        if overlayImage != nil && !overlayOn { setOverlayOn(true) } else { redrawOverlay() }
        setCaptureState("Overlay opacity \(Int((overlayOpacity * 100).rounded()))%")
    }

    private func updateOverlayButton() {
        overlayBtn.isOn = overlayOn && overlayImage != nil
        overlayBtn.toolTip = overlayImage == nil
            ? "Show a PNG with transparency over the photo and live view (O). Drop a PNG on the window, or click to choose one."
            : "Overlay: \(overlayName) — click or O to show / hide; View menu to change, remove or set its opacity"
    }

    private func redrawOverlay() {
        photo.needsDisplay = true
        live.needsDisplay = true
        refreshHud()
    }

    /// The overlay to draw over a picture of this size (nil = none). An
    /// overlay made for the other orientation (landscape vs vertical) is not
    /// stretched across: it is left off, and the readout says so.
    func overlayToDraw(forWidth w: CGFloat, height h: CGFloat) -> (CGImage, CGFloat)? {
        guard overlayOn, let img = overlayImage, w > 0, h > 0 else { return nil }
        let oa = CGFloat(img.width) / max(1, CGFloat(img.height)), pa = w / h
        let mismatch = (oa > 1.05 && pa < 0.95) || (oa < 0.95 && pa > 1.05)
        if mismatch != overlayHiddenForOrientation {
            overlayHiddenForOrientation = mismatch
            DispatchQueue.main.async { [weak self] in self?.refreshHud() }
        }
        return mismatch ? nil : (img, CGFloat(overlayOpacity))
    }

    // MARK: battery / card warnings

    var batteryLevel: String?
    var cardStorage: [JSONDict] = []
    // Settings > General > Shooting: the levels for the red warnings
    static var lowBatteryPercent: Int { return Prefs.int("warn.battery", 20) }
    static var lowCardShots: Int { return Prefs.int("warn.cardShots", 50) }
    static var lowCardFraction: Double { return Double(Prefs.int("warn.cardPercent", 5)) / 100 }

    /// Battery as a number when the camera reports one ("37%"), or a word ("Low").
    private func batteryPercent() -> Int? {
        guard let b = batteryLevel else { return nil }
        let digits = b.filter { "0123456789".contains($0) }
        if let n = Int(digits), b.contains("%") || n <= 100 { return n }
        let l = b.lowercased()
        if l.contains("empty") { return 0 }
        if l.contains("low") { return 10 }
        return nil
    }

    func updateWarnings() {
        var items: [WarningBadges.Item] = []
        var tips: [String] = []
        if cameraConnected, let pct = batteryPercent(), pct <= ShootingController.lowBatteryPercent {
            items.append(WarningBadges.Item(icon: .battery, text: "\(pct)%", level: CGFloat(pct) / 100))
            tips.append("Camera battery low: \(batteryLevel ?? "")")
        }
        // the card only matters when photos go to it
        if cameraConnected && destination != "computer" && !cardStorage.isEmpty {
            var cap = 0.0, free = 0.0, shots = 0, shotsKnown = true
            for c in cardStorage {
                cap += J.num(c["capacityKB"]) ?? 0
                free += J.num(c["freeKB"]) ?? 0
                if let n = J.int(c["freeImages"]) { shots += n } else { shotsKnown = false }
            }
            let lowShots = shotsKnown && shots <= ShootingController.lowCardShots
            let lowSpace = cap > 0 && free / cap < ShootingController.lowCardFraction
            if lowShots || lowSpace {
                let text = shotsKnown ? "\(shots) left" : String(format: "%.0f%% free", cap > 0 ? free / cap * 100 : 0)
                items.append(WarningBadges.Item(icon: .card, text: text, level: nil))
                tips.append(String(format: "Card nearly full: %.1f GB free", free / 1_048_576) + (shotsKnown ? ", about \(shots) shots left" : ""))
            }
        }
        badges.items = items
        badges.toolTip = tips.joined(separator: "\n")
        layoutAll(animated: false)
    }

    // MARK: bracketing

    var bracketArmed = false
    var bracketShots = "3"
    var bracketStep = "1"
    var bracketParam = "shutter"
    var bracketOrder = "0-+"
    var bracketRunning = false

    private func loadBracketPrefs() {
        bracketShots = Prefs.str("bracketShots") ?? "3"
        bracketStep = Prefs.str("bracketStep") ?? "1"
        bracketParam = Prefs.str("bracketParam") ?? "shutter"
        bracketOrder = Prefs.str("bracketOrder") ?? "0-+"
        bracketPanel.shotsSeg.selected = bracketShots
        bracketPanel.stepSeg.selected = bracketStep
        bracketPanel.paramSeg.selected = bracketParam
        bracketPanel.orderSeg.selected = bracketOrder
        setBracketArmed(Prefs.bool("bracketArmed", false))
    }

    func setBracketOption(_ key: String, _ value: String) {
        switch key {
        case "shots": bracketShots = value; bracketPanel.shotsSeg.selected = value
        case "step": bracketStep = value; bracketPanel.stepSeg.selected = value
        case "param": bracketParam = value; bracketPanel.paramSeg.selected = value
        case "order": bracketOrder = value; bracketPanel.orderSeg.selected = value
        default: return
        }
        Prefs.set("bracket" + key.prefix(1).uppercased() + key.dropFirst(), value)
        updateShootTitle()
    }

    func setBracketArmed(_ on: Bool) {
        bracketArmed = on
        Prefs.set("bracketArmed", on)
        bracketPanel.armed.isOn = on
        bracketBtn.isOn = on
        updateShootTitle()
    }

    private func updateShootTitle() {
        shootBtn.title = bracketArmed ? "SHOOT ×\(bracketShots)" : "SHOOT"
        shootBtn.toolTip = bracketArmed ? "Fire the bracket: \(bracketShots) shots, \(stepText()) apart (Space)" : "Take a picture (Space)"
        shootBtn.sizeToFit()
        layoutAll(animated: false)
    }

    private func stepText() -> String {
        switch bracketStep {
        case "0.333": return "1/3 EV"
        case "0.667": return "2/3 EV"
        default: return "\(bracketStep) EV"
        }
    }

    func toggleBracketPanel() { showBracketPanel(bracketPanel.isHidden) }

    func showBracketPanel(_ show: Bool) {
        bracketPanel.isHidden = !show
        if show, let p = panels["bottom"] { openPanel(p) }
        layoutAll(animated: false)
    }

    func fireBracket() {
        if tlBlocks("The timelapse is taking the pictures. Pause it to shoot a bracket.") { return }
        if !cameraConnected {
            setCaptureState("Connect the camera to shoot a bracket.")
            return
        }
        if bracketRunning {
            setCaptureState("A bracket is already being shot…")
            return
        }
        bracketRunning = true
        send(["type": "bracket", "param": bracketParam, "shots": (Int(bracketShots) ?? 3) as Int,
              "step": (Double(bracketStep) ?? 1) as Double, "order": bracketOrder])
        setCaptureState("Bracket: \(bracketShots) shots, \(stepText()) apart…")
    }

    private func bracketEvent(_ e: JSONDict) {
        let state = J.str(e["state"]) ?? ""
        let n = J.int(e["count"]) ?? 0
        switch state {
        case "started":
            bracketRunning = true
        case "shot":
            let v = J.str(e["value"]) ?? ""
            let shown = bracketParam == "shutter" ? formatShutterSpeedLabel(v) : v + " EV"
            setCaptureState("Bracket \(J.int(e["index"]) ?? 0)/\(n) · \(shown)")
        case "done":
            bracketRunning = false
            setCaptureState("Bracket done: \(J.int(e["fired"]) ?? n) shots — setting put back")
        case "failed":
            bracketRunning = false
            setCaptureState("Bracket stopped: " + (J.str(e["detail"]) ?? "the camera didn't go along."))
        default:
            break
        }
    }

    // MARK: reference mode

    var referenceOn = Prefs.bool("referenceOn", false)
    var referenceSide = Prefs.str("referenceSide") == "right" ? "right" : "left"
    var referenceFraction = Prefs.d.object(forKey: "prefs.referenceFraction") == nil ? 0.5 : CGFloat(Prefs.d.double(forKey: "prefs.referenceFraction"))

    private func loadSavedReference() {
        let fm = FileManager.default
        if let files = try? fm.contentsOfDirectory(at: overlayStore, includingPropertiesForKeys: nil, options: []),
           let u = files.first(where: { $0.lastPathComponent.hasPrefix("reference.") }),
           let data = try? Data(contentsOf: u), let img = ImageDecode.upright(data) {
            reference.picture = img
            reference.name = Prefs.str("referenceName") ?? ""
        }
        referenceBtn.isOn = referenceOn
        layoutAll(animated: false)
    }

    func setReferenceOn(_ on: Bool) {
        referenceOn = on
        Prefs.set("referenceOn", on)
        referenceBtn.isOn = on
        if on && reference.picture == nil && photo.captureId != nil { pinCurrentAsReference() }
        if on && reference.picture == nil {
            setCaptureState("Reference mode: drop a photo on the reference side, or press P to pin the shot on screen")
        }
        layoutAll(animated: false)
    }

    /// Keep the reference's own copy, so it survives quitting and the original moving.
    private func storeReference(_ data: Data, ext: String, name: String) -> Bool {
        guard let img = ImageDecode.upright(data) else { return false }
        let fm = FileManager.default
        try? fm.createDirectory(at: overlayStore, withIntermediateDirectories: true, attributes: nil)
        if let old = try? fm.contentsOfDirectory(at: overlayStore, includingPropertiesForKeys: nil, options: []) {
            for u in old where u.lastPathComponent.hasPrefix("reference.") { try? fm.removeItem(at: u) }
        }
        try? data.write(to: overlayStore.appendingPathComponent("reference." + ext))
        reference.picture = img
        reference.name = name
        Prefs.set("referenceName", name)
        if !referenceOn { setReferenceOn(true) }
        return true
    }

    @discardableResult
    func setReference(from url: URL) -> Bool {
        guard let data = try? Data(contentsOf: url),
              storeReference(data, ext: url.pathExtension.isEmpty ? "jpg" : url.pathExtension.lowercased(),
                             name: url.lastPathComponent) else {
            setCaptureState("That file couldn't be opened as a picture.")
            return false
        }
        setCaptureState("Reference: \(url.lastPathComponent)")
        return true
    }

    /// The shot on screen (or a filmstrip shot) becomes the reference.
    func pinAsReference(_ id: String) {
        guard let item = gallery.get(id), item.hasJpeg else {
            setCaptureState("That shot has no picture to use yet.")
            return
        }
        setCaptureState("Pinning \(item.baseName) as the reference…")
        ImageLoader.shared.loadData(fullPath(id)) { [weak self] data in
            guard let me = self else { return }
            if let d = data, me.storeReference(d, ext: "jpg", name: item.baseName) {
                me.setCaptureState("Reference: \(item.baseName)")
            } else {
                me.setCaptureState("Couldn't load \(item.baseName) as the reference.")
            }
        }
    }

    func pinCurrentAsReference() {
        guard let id = photo.captureId else {
            setCaptureState("No shot on screen to pin — take one, or drop a photo on the reference side.")
            if !referenceOn { setReferenceOn(true) }
            return
        }
        pinAsReference(id)
    }

    func chooseReference() {
        let p = NSOpenPanel()
        p.title = "Choose a Reference Picture"
        p.allowedFileTypes = ShootingController.overlayTypes + ["nef", "dng", "cr2", "cr3", "arw"]
        p.canChooseDirectories = false
        p.allowsMultipleSelection = false
        p.beginSheetModal(for: window) { [weak self] r in
            if r == NSApplication.ModalResponse.OK, let u = p.url { self?.setReference(from: u) }
        }
    }

    func swapReferenceSide() {
        referenceSide = referenceSide == "left" ? "right" : "left"
        Prefs.set("referenceSide", referenceSide)
        if !referenceOn { setReferenceOn(true) } else { layoutAll(animated: false) }
    }

    private func dividerMoved(_ x: CGFloat) {
        let W = root.bounds.width
        guard W > 0 else { return }
        let refW = referenceSide == "left" ? x : W - x
        referenceFraction = clamp(refW / W, 0.15, 0.85)
        Prefs.set("referenceFraction", Double(referenceFraction))
        layoutAll(animated: false)
    }

    /// Right-click on a thumbnail.
    func thumbnailMenu(_ id: String) -> NSMenu? {
        guard let item = gallery.get(id) else { return nil }
        let m = NSMenu()
        let show = NSMenuItem(title: "Show \(item.baseName)", action: #selector(menuShowShot(_:)), keyEquivalent: "")
        show.target = self
        show.representedObject = id
        m.addItem(show)
        let ref = NSMenuItem(title: "Use as Reference", action: #selector(menuPinReference(_:)), keyEquivalent: "")
        ref.target = self
        ref.representedObject = id
        m.addItem(ref)
        return m
    }

    @objc private func menuShowShot(_ sender: NSMenuItem) {
        if let id = sender.representedObject as? String { showShot(id) }
    }

    @objc private func menuPinReference(_ sender: NSMenuItem) {
        if let id = sender.representedObject as? String { pinAsReference(id) }
    }

    // MARK: keyboard

    /// Returns true if the key was used.
    func handleKey(_ e: NSEvent) -> Bool {
        if confirm.isOpen {
            switch e.keyCode {
            case 53: confirm.finish(false)
            case 36, 76: confirm.finish(true)
            default: break
            }
            return !e.modifierFlags.contains(.command)    // no shooting / rating while the dialog is up
        }
        let editing = window.firstResponder is NSText
        if e.keyCode == 53 {                               // Esc
            if !bracketPanel.isHidden { showBracketPanel(false); return true }
            resetZoom()
            return !editing
        }
        if editing { return false }                        // typing in a settings field
        let mods = e.modifierFlags.intersection([.command, .control, .option])
        if !mods.isEmpty { return false }
        if !quitView.isHidden { return true }
        let rep = e.isARepeat
        // Settings > Keys: a key given to another action, or a moved key, is translated here
        guard let code = KeyMap.translate(e.keyCode) else { return false }
        switch code {
        case 49:                                            // Space
            if !rep { shoot() }                             // holding the key must not machine-gun the shutter
        case 123: navigate(-1)                              // ←
        case 124: navigate(1)                               // →
        case 3: if !rep { toggleFullscreen() }              // F
        case 8: if !rep { setFocusCheck(!focusEnabled) }    // C
        case 15: if !rep { setRawView(!rawView) }           // R
        case 37:                                            // L
            if rep { break }
            if lvOn && !lvShowing { lvShow(true) } else { setLiveView(!lvOn) }
        case 11: if !rep { setBracketArmed(!bracketArmed) }  // B
        case 17: if !rep { setTimeLapseMode(!tlOn) }       // T
        case 13: if !rep { setWirelessMode(!wlOn) }        // W
        case 35: if !rep { pinCurrentAsReference() }        // P
        case 31:                                            // O
            if rep { break }
            if overlayImage == nil { chooseOverlay() } else { setOverlayOn(!overlayOn) }
        case 0: if !rep && lvOn { lvAutofocus() }           // A
        case 5: if !rep && lvOn { lvSetGrid(!lvGrid) }      // G
        case 6: if !rep && lvOn { lvStepZoom(e.modifierFlags.contains(.shift) ? -1 : 1) }   // Z
        case 29, 82: if !rep { rateShownShot(0) }           // 0
        case 18, 83: if !rep { rateShownShot(1) }
        case 19, 84: if !rep { rateShownShot(2) }
        case 20, 85: if !rep { rateShownShot(3) }
        case 21, 86: if !rep { rateShownShot(4) }
        default:
            return false
        }
        return true
    }
}
