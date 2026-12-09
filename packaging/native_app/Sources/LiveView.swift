// LIVE VIEW: the camera's live picture over the photo area.
//
// Frames come from GET /liveview.jpg?after=<seq>; the next one is asked for
// only once the last is on screen, so frames never pile up and the picture is
// always current. Each frame may carry the camera's focus point (X-Focus:
// x,y,w,h,W,H,focused in the camera's live view coordinates).

import AppKit

final class LiveFeed {
    var onFrame: ((CGImage, Int, String?) -> Void)?
    var onTick: (() -> Void)?
    private var token = 0
    private(set) var seq = 0
    private let session: URLSession
    private let decodeQueue = DispatchQueue(label: "CameraTether.liveview", qos: .userInteractive)

    init() {
        let cfg = URLSessionConfiguration.ephemeral
        cfg.requestCachePolicy = .reloadIgnoringLocalCacheData
        cfg.urlCache = nil
        cfg.timeoutIntervalForRequest = 10
        cfg.timeoutIntervalForResource = 15
        session = URLSession(configuration: cfg)
    }

    func start() {
        token += 1
        seq = 0
        loop(token)
    }

    func stop() { token += 1 }

    private static func header(_ r: HTTPURLResponse, _ name: String) -> String? {
        for (k, v) in r.allHeaderFields {
            if let ks = k as? String, ks.lowercased() == name.lowercased() { return v as? String }
        }
        return nil
    }

    private func again(_ tk: Int, after: Double) {
        DispatchQueue.main.asyncAfter(deadline: .now() + after) { [weak self] in self?.loop(tk) }
    }

    private func loop(_ tk: Int) {
        guard tk == token, let u = ImageLoader.url("/liveview.jpg?after=\(seq)") else { return }
        session.dataTask(with: u) { [weak self] data, response, error in
            guard let me = self else { return }
            let http = response as? HTTPURLResponse
            let code = http?.statusCode ?? 0
            if code == 200, let data = data, let http = http {
                let s = Int(LiveFeed.header(http, "X-Frame-Seq") ?? "") ?? 0
                let focus = LiveFeed.header(http, "X-Focus")
                me.decodeQueue.async {
                    let img = ImageDecode.upright(data)
                    DispatchQueue.main.async {
                        guard tk == me.token else { return }
                        if let img = img {
                            if s > me.seq { me.seq = s }
                            me.onFrame?(img, s, focus)
                        }
                        me.loop(tk)
                    }
                }
                return
            }
            DispatchQueue.main.async {
                guard tk == me.token else { return }
                if code == 204 {
                    me.onTick?()
                    me.loop(tk)
                } else {
                    me.again(tk, after: 0.3)
                }
            }
        }.resume()
    }
}

struct LiveFocus {
    var x: CGFloat, y: CGFloat, w: CGFloat, h: CGFloat, W: CGFloat, H: CGFloat
    var focused: Bool

    init?(header: String?) {
        guard let hdr = header else { return nil }
        let p = hdr.split(separator: ",").map { Double(String($0).trimmingCharacters(in: .whitespaces)) ?? 0 }
        guard p.count >= 7, p[4] > 0, p[5] > 0 else { return nil }
        x = CGFloat(p[0]); y = CGFloat(p[1]); w = CGFloat(p[2]); h = CGFloat(p[3])
        W = CGFloat(p[4]); H = CGFloat(p[5]); focused = p[6] == 1
    }
}

final class LiveViewOverlay: FlippedView, Themed {
    weak var ctl: ShootingController?

    var picture: CGImage? { didSet { needsDisplay = true } }
    var natural = NSSize(width: 3, height: 2)
    var grid = false { didSet { needsDisplay = true; gridBtn.isOn = grid } }
    var focus: LiveFocus? { didSet { needsDisplay = true } }
    var pendingAf: (x: CGFloat, y: CGFloat, t: Double)? { didSet { needsDisplay = true } }
    var afFlash: (ok: Bool, t: Double)? { didSet { needsDisplay = true } }
    var atFit = true { didSet { needsDisplay = true } }
    var canClick = false { didSet { window?.invalidateCursorRects(for: self) } }
    var waiting: String? = "Starting live view…" { didSet { needsDisplay = true } }
    var stalled = false { didSet { badge.textColor = stalled ? Theme.shared.dim : Theme.shared.live } }

    // the bar at the top right
    let bar = PillBox()
    let badge = NSTextField.themedLabel("● LIVE", dim: false, bold: true)
    let fps = NSTextField.themedLabel("")
    let afBtn = ThemedButton("AF", icon: .af, style: .mini, tip: "Autofocus now, at the camera's focus point (A)")
    let afClickBtn = ThemedButton("AF ON CLICK", icon: .afClick, style: .mini,
                                  tip: "On: clicking the picture moves the focus point AND focuses there. Off: clicking only moves the focus point (then A / AF focuses).")
    let zoomSeg = ThemedSegmented(label: nil, items: [])
    let gridBtn = ThemedButton("GRID", icon: .grid, style: .mini, tip: "Rule-of-thirds grid (G)")
    let offBtn = ThemedButton("LIVE VIEW OFF", style: .mini, tip: "Turn live view off (L)")

    // the latest shot, bottom left
    let last = LastShotBox()

    override init(frame: NSRect) {
        super.init(frame: frame)
        wantsLayer = true
        bar.fill = NSColor.black.withAlphaComponent(0.6)
        bar.radius = 15
        addSubview(bar)
        for v in [badge, fps, afBtn, afClickBtn, zoomSeg, gridBtn, offBtn] as [NSView] { bar.addSubview(v) }
        zoomSeg.toolTip = "Magnify around the camera's focus point (Z steps through)"
        zoomSeg.isHidden = true
        afBtn.widthTemplate = "AF ✓"
        afBtn.sizeToFit()
        last.isHidden = true
        addSubview(last)
        badge.textColor = Theme.shared.live
        fps.font = Theme.shared.monoDigits(-1)
    }
    required init?(coder: NSCoder) { fatalError("not used") }

    func applyTheme() {
        let t = Theme.shared
        badge.font = t.font(-1, bold: true)
        badge.textColor = stalled ? t.dim : t.live
        fps.font = t.monoDigits(-1)
        fps.textColor = t.dim
        for b in [afBtn, afClickBtn, gridBtn, offBtn] { b.sizeToFit() }
        zoomSeg.sizeToFit()
        last.applyTheme()
        layoutBar()
        needsDisplay = true
    }

    /// Lays out the bar's contents; returns its size.
    @discardableResult
    func layoutBar() -> NSSize {
        badge.sizeToFit()
        let fpsW = textSize("88 fps  ", Theme.shared.monoDigits(-1)).width + 4
        let h = max(afBtn.frame.height, zoomSeg.frame.height) + 10
        var x: CGFloat = 12
        badge.setFrameOrigin(NSPoint(x: x, y: (h - badge.frame.height) / 2))
        x += badge.frame.width + 6
        fps.frame = NSRect(x: x, y: (h - badge.frame.height) / 2, width: fpsW, height: badge.frame.height)
        x += fpsW + 4
        for v in [afBtn, afClickBtn, zoomSeg, gridBtn, offBtn] as [NSView] {
            if v.isHidden { continue }
            v.setFrameOrigin(NSPoint(x: x, y: (h - v.frame.height) / 2))
            x += v.frame.width + 6
        }
        let size = NSSize(width: x + 2, height: h)
        bar.setFrameSize(size)
        return size
    }

    /// Where the picture sits (aspect fit; black bars around it).
    func picRect() -> NSRect {
        let Wd = bounds.width, Hd = bounds.height
        let a = natural.width / max(1, natural.height)
        let w: CGFloat, h: CGFloat
        if Wd / max(1, Hd) > a { h = Hd; w = Hd * a } else { w = Wd; h = Wd / a }
        return NSRect(x: (Wd - w) / 2, y: (Hd - h) / 2, width: w, height: h)
    }

    override func draw(_ dirtyRect: NSRect) {
        NSColor.black.setFill()
        NSBezierPath(rect: bounds).fill()
        let r = picRect()
        if let img = picture, let ctx = NSGraphicsContext.current?.cgContext {
            ctx.saveGState()
            ctx.translateBy(x: 0, y: r.maxY)
            ctx.scaleBy(x: 1, y: -1)
            ctx.interpolationQuality = .high
            ctx.draw(img, in: CGRect(x: r.minX, y: 0, width: r.width, height: r.height))
            if let ov = ctl?.overlayToDraw(forWidth: r.width, height: r.height) {
                ctx.setAlpha(ov.1)
                ctx.draw(ov.0, in: CGRect(x: r.minX, y: 0, width: r.width, height: r.height))
            }
            ctx.restoreGState()
        }
        if grid {
            NSColor.white.withAlphaComponent(0.45).setFill()
            for k in 1...2 {
                let gx = r.minX + r.width * CGFloat(k) / 3
                let gy = r.minY + r.height * CGFloat(k) / 3
                NSBezierPath(rect: NSRect(x: gx - 0.5, y: r.minY, width: 1, height: r.height)).fill()
                NSBezierPath(rect: NSRect(x: r.minX, y: gy - 0.5, width: r.width, height: 1)).fill()
            }
        }
        if let f = focus, atFit {
            let at: (CGFloat, CGFloat) = pendingAf != nil ? (pendingAf!.x, pendingAf!.y) : (f.x, f.y)
            let bw = f.w / f.W * r.width, bh = f.h / f.H * r.height
            let box = NSRect(x: r.minX + at.0 / f.W * r.width - bw / 2, y: r.minY + at.1 / f.H * r.height - bh / 2,
                             width: bw, height: bh)
            let p = NSBezierPath(roundedRect: box, xRadius: 2, yRadius: 2)
            NSColor.black.withAlphaComponent(0.55).setStroke()
            p.lineWidth = 4
            p.stroke()
            var c = NSColor.white.withAlphaComponent(0.9)
            if let fl = afFlash, uptime() - fl.t < 2.5 { c = fl.ok ? Theme.shared.ready : Theme.shared.live }
            c.setStroke()
            p.lineWidth = 2
            if pendingAf != nil { p.setLineDash([5, 3], count: 2, phase: 0) }
            p.stroke()
        }
        if let w = waiting {
            drawText(w, in: NSRect(x: 0, y: bounds.midY - 20, width: bounds.width, height: 40),
                     font: Theme.shared.font(3), color: NSColor.white.withAlphaComponent(0.8))
        }
    }

    override func resetCursorRects() {
        if canClick { addCursorRect(picRect(), cursor: NSCursor.crosshair) }
    }

    override func mouseDown(with event: NSEvent) { }

    override func mouseUp(with event: NSEvent) {
        let p = convert(event.locationInWindow, from: nil)
        let r = picRect()
        ctl?.lvClickFocus(fx: (p.x - r.minX) / r.width, fy: (p.y - r.minY) / r.height)
    }

    override func setFrameSize(_ newSize: NSSize) {
        super.setFrameSize(newSize)
        window?.invalidateCursorRects(for: self)
    }
}

/// The latest shot while live view runs: click to look at it.
final class LastShotBox: FlippedView, Themed {
    var onClick: (() -> Void)?
    var image: NSImage? { didSet { needsDisplay = true } }
    var name = "" { didSet { needsDisplay = true } }
    private var hover = false
    private var tracking: NSTrackingArea?

    override init(frame: NSRect) {
        super.init(frame: frame)
        setFrameSize(NSSize(width: 188, height: 152))
        toolTip = "Latest shot — click to look at it"
    }
    required init?(coder: NSCoder) { fatalError("not used") }

    func applyTheme() {
        let h = textSize("Ag", Theme.shared.font(-1.5)).height
        setFrameSize(NSSize(width: 188, height: 128 + h + 8))
        needsDisplay = true
    }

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
        if bounds.contains(convert(event.locationInWindow, from: nil)) { onClick?() }
    }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { return true }

    override func draw(_ dirtyRect: NSRect) {
        let t = Theme.shared
        NSColor.black.withAlphaComponent(0.6).setFill()
        NSBezierPath(roundedRect: bounds, xRadius: 6, yRadius: 6).fill()
        let ir = NSRect(x: 4, y: 4, width: bounds.width - 8, height: 120)
        NSColor.black.setFill()
        NSBezierPath(rect: ir).fill()
        if let im = image, im.size.width > 0, im.size.height > 0 {
            let s = min(ir.width / im.size.width, ir.height / im.size.height)
            let w = im.size.width * s, h = im.size.height * s
            im.draw(in: NSRect(x: ir.midX - w / 2, y: ir.midY - h / 2, width: w, height: h), from: .zero,
                    operation: .sourceOver, fraction: 1, respectFlipped: true, hints: nil)
        }
        drawText(name, in: NSRect(x: 6, y: ir.maxY + 2, width: bounds.width - 12, height: bounds.height - ir.maxY - 4),
                 font: t.font(-1.5), color: hover ? t.text : t.dim, align: .left)
    }
}
