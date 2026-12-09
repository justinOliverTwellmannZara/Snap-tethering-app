// BRACKET settings panel and REFERENCE pane.

import AppKit

struct Insets {
    var top: CGFloat = 0, left: CGFloat = 0, bottom: CGFloat = 0, right: CGFloat = 0
}

// MARK: - BRACKET

/// The small panel that opens above the BRACKET button: on/off, number of
/// shots, step, what to bracket, order, and "shoot it now".
final class BracketPanel: FlippedView, Themed {
    weak var ctl: ShootingController?
    var onHover: ((Bool) -> Void)?

    let title = NSTextField.themedLabel("BRACKET", dim: true, bold: true)
    let armed = ThemedCheck("On — SHOOT and Space fire the whole bracket", on: false)
    let shotsSeg = ThemedSegmented(label: "SHOTS", items: [
        ThemedSegmented.Item(key: "3", title: "3", tip: "3 shots"),
        ThemedSegmented.Item(key: "5", title: "5", tip: "5 shots"),
        ThemedSegmented.Item(key: "7", title: "7", tip: "7 shots"),
        ThemedSegmented.Item(key: "9", title: "9", tip: "9 shots"),
    ])
    let stepSeg = ThemedSegmented(label: "STEP (EV)", items: [
        ThemedSegmented.Item(key: "0.333", title: "⅓", tip: "1/3 stop apart"),
        ThemedSegmented.Item(key: "0.667", title: "⅔", tip: "2/3 stop apart"),
        ThemedSegmented.Item(key: "1", title: "1", tip: "1 stop apart"),
        ThemedSegmented.Item(key: "2", title: "2", tip: "2 stops apart"),
        ThemedSegmented.Item(key: "3", title: "3", tip: "3 stops apart"),
    ])
    let paramSeg = ThemedSegmented(label: "USING", items: [
        ThemedSegmented.Item(key: "shutter", title: "SHUTTER SPEED", tip: "For M mode: the shutter speed changes, aperture and ISO stay"),
        ThemedSegmented.Item(key: "comp", title: "EXP. COMP.", tip: "For A / S / P modes: exposure compensation changes"),
    ])
    let orderSeg = ThemedSegmented(label: "ORDER", items: [
        ThemedSegmented.Item(key: "0-+", title: "0  −  +", tip: "Metered first, then under, then over (the camera's usual order)"),
        ThemedSegmented.Item(key: "-0+", title: "−  0  +", tip: "Darkest to brightest"),
    ])
    let note = NSTextField.themedLabel("M mode: bracket shutter speed. A / S / P: bracket exposure compensation. The setting goes back to where it was afterwards.")
    let shootNow = ThemedButton("SHOOT BRACKET NOW", icon: .bracket, style: .mini, tip: "Fire one bracket now, with these settings")
    let closeBtn = ThemedButton("", icon: .close, style: .mini, tip: "Close")
    private let box = PillBox()
    private var tracking: NSTrackingArea?

    override init(frame: NSRect) {
        super.init(frame: frame)
        wantsLayer = true
        box.radius = 10
        addSubview(box)
        note.lineBreakMode = .byWordWrapping
        note.usesSingleLineMode = false
        note.cell?.truncatesLastVisibleLine = false
        for v in [title, armed, shotsSeg, stepSeg, paramSeg, orderSeg, note, shootNow, closeBtn] as [NSView] { addSubview(v) }
        shootNow.isOn = true
        isHidden = true
    }
    required init?(coder: NSCoder) { fatalError("not used") }

    override func updateTrackingAreas() {
        if let ta = tracking { removeTrackingArea(ta) }
        let ta = NSTrackingArea(rect: .zero, options: [.mouseEnteredAndExited, .activeAlways, .inVisibleRect], owner: self, userInfo: nil)
        addTrackingArea(ta)
        tracking = ta
        super.updateTrackingAreas()
    }
    override func mouseEntered(with event: NSEvent) { onHover?(true) }
    override func mouseExited(with event: NSEvent) { onHover?(false) }
    override func mouseDown(with event: NSEvent) { }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { return true }

    func applyTheme() {
        let t = Theme.shared
        box.fill = t.panel
        box.stroke = t.border
        title.font = t.font(-1, bold: true)
        title.textColor = t.dim
        note.font = t.font(-1.5)
        note.textColor = t.dim
        for s in [shotsSeg, stepSeg, paramSeg, orderSeg] { s.sizeToFit() }
        armed.sizeToFit()
        shootNow.sizeToFit()
        closeBtn.sizeToFit()
        closeBtn.setFrameSize(NSSize(width: closeBtn.frame.height, height: closeBtn.frame.height))
        relayout()
        needsDisplay = true
    }

    /// Lays out and sizes itself; returns the size.
    @discardableResult
    func relayout() -> NSSize {
        let pad: CGFloat = 16
        var w: CGFloat = 0
        for v in [armed, shotsSeg, stepSeg, paramSeg, orderSeg, shootNow] as [NSView] { w = max(w, v.frame.width) }
        w = max(w, 300) + pad * 2
        var y: CGFloat = 12
        title.sizeToFit()
        title.setFrameOrigin(NSPoint(x: pad, y: y + (closeBtn.frame.height - title.frame.height) / 2))
        closeBtn.setFrameOrigin(NSPoint(x: w - pad + 6 - closeBtn.frame.width, y: y))
        y += closeBtn.frame.height + 8
        armed.setFrameOrigin(NSPoint(x: pad, y: y))
        y += armed.frame.height + 12
        for s in [shotsSeg, stepSeg, paramSeg, orderSeg] {
            s.setFrameOrigin(NSPoint(x: pad, y: y))
            y += s.frame.height + 8
        }
        let nh = (note.stringValue as NSString).boundingRect(with: NSSize(width: w - pad * 2, height: 200),
                                                             options: [.usesLineFragmentOrigin],
                                                             attributes: [NSAttributedStringKey.font: note.font ?? Theme.shared.font()]).height
        note.frame = NSRect(x: pad, y: y + 2, width: w - pad * 2, height: ceil(nh) + 4)
        y += ceil(nh) + 12
        shootNow.setFrameOrigin(NSPoint(x: pad, y: y))
        y += shootNow.frame.height + 14
        let size = NSSize(width: w, height: y)
        setFrameSize(size)
        box.frame = bounds
        return size
    }
}

// MARK: - REFERENCE

/// One half of the window keeps a reference picture (a shot from this session
/// or any picture dropped in) while new shots come in on the other half.
/// Fit by default; double-click for 100% at that spot, drag or scroll to look
/// around, double-click again to fit.
final class ReferenceView: FlippedView, Themed {
    weak var ctl: ShootingController?

    var picture: CGImage? { didSet { zoomed = false; needsDisplay = true } }
    var name = "" { didSet { nameLabel.stringValue = name.isEmpty ? "" : "· " + name; layoutHeader() } }
    /// Space taken at the top by the top bar, and at the bottom / right by panels.
    var insets = Insets() { didSet { layoutHeader(); needsDisplay = true } }

    let titleLabel = NSTextField.themedLabel("REFERENCE", dim: true, bold: true)
    let nameLabel = NSTextField.themedLabel("")
    let currentBtn = ThemedButton("CURRENT SHOT", icon: .pin, style: .mini, tip: "Make the shot on the other side the reference (P)")
    let chooseBtn = ThemedButton("CHOOSE…", icon: .folder, style: .mini, tip: "Choose a picture file as the reference (or drop one here)")
    let swapBtn = ThemedButton("SWAP SIDES", icon: .stripRight, style: .mini, tip: "Put the reference on the other side")
    let closeBtn = ThemedButton("", icon: .close, style: .mini, tip: "Leave reference mode")
    private let header = ColorView()

    private var zoomed = false
    private var cx: CGFloat = 0.5, cy: CGFloat = 0.5      // centre of the 100% view, fraction of the picture
    private var drag: (p: NSPoint, cx: CGFloat, cy: CGFloat)?

    override init(frame: NSRect) {
        super.init(frame: frame)
        wantsLayer = true
        header.fill = { Theme.shared.panel.withAlphaComponent(0.9) }
        header.borderEdges = [.maxY]
        addSubview(header)
        for v in [titleLabel, nameLabel, currentBtn, chooseBtn, swapBtn, closeBtn] as [NSView] { header.addSubview(v) }
        isHidden = true
    }
    required init?(coder: NSCoder) { fatalError("not used") }

    override var acceptsFirstResponder: Bool { return false }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { return true }

    func applyTheme() {
        let t = Theme.shared
        titleLabel.font = t.font(-1.5, bold: true)
        titleLabel.textColor = t.dim
        nameLabel.font = t.font(-1)
        nameLabel.textColor = t.text
        for b in [currentBtn, chooseBtn, swapBtn, closeBtn] { b.sizeToFit() }
        closeBtn.setFrameSize(NSSize(width: closeBtn.frame.height, height: closeBtn.frame.height))
        layoutHeader()
        header.needsDisplay = true
        needsDisplay = true
    }

    var headerH: CGFloat { return max(currentBtn.frame.height, 20) + 12 }

    override func setFrameSize(_ newSize: NSSize) {
        super.setFrameSize(newSize)
        layoutHeader()
    }

    private func layoutHeader() {
        let w = bounds.width - insets.right
        header.frame = NSRect(x: 0, y: insets.top, width: max(10, w), height: headerH)
        let h = headerH
        var r = w - 8
        for b in [closeBtn, swapBtn, chooseBtn, currentBtn] {
            r -= b.frame.width
            b.setFrameOrigin(NSPoint(x: r, y: (h - b.frame.height) / 2))
            b.isHidden = r < 120
            r -= 6
        }
        titleLabel.sizeToFit()
        titleLabel.setFrameOrigin(NSPoint(x: 12, y: (h - titleLabel.frame.height) / 2))
        nameLabel.sizeToFit()
        let nx = titleLabel.frame.maxX + 6
        let firstBtn = [currentBtn, chooseBtn, swapBtn, closeBtn].filter { !$0.isHidden }.map { $0.frame.minX }.min() ?? w
        nameLabel.frame = NSRect(x: nx, y: (h - nameLabel.frame.height) / 2, width: max(0, firstBtn - nx - 8), height: nameLabel.frame.height)
    }

    /// Where the picture can go (below the header, clear of panels).
    var area: NSRect {
        let top = insets.top + headerH
        return NSRect(x: insets.left, y: top, width: max(10, bounds.width - insets.left - insets.right),
                      height: max(10, bounds.height - top - insets.bottom))
    }

    private func fitRect(_ img: CGImage) -> NSRect {
        let a = area
        let iw = CGFloat(img.width), ih = CGFloat(img.height)
        let s = min(a.width / iw, a.height / ih)
        return NSRect(x: a.midX - iw * s / 2, y: a.midY - ih * s / 2, width: iw * s, height: ih * s)
    }

    private func zoomRect(_ img: CGImage) -> NSRect {
        let a = area
        let s = 1 / (window?.backingScaleFactor ?? 1)               // 100%: one image pixel per screen pixel
        let w = CGFloat(img.width) * s, h = CGFloat(img.height) * s
        var x = a.midX - cx * w, y = a.midY - cy * h
        if w <= a.width { x = a.midX - w / 2 } else { x = min(a.minX, max(a.maxX - w, x)) }
        if h <= a.height { y = a.midY - h / 2 } else { y = min(a.minY, max(a.maxY - h, y)) }
        return NSRect(x: x, y: y, width: w, height: h)
    }

    override func draw(_ dirtyRect: NSRect) {
        let t = Theme.shared
        t.stage.blended(withFraction: 0.08, of: t.text)?.setFill()
        NSBezierPath(rect: bounds).fill()
        let a = area
        guard let img = picture, let ctx = NSGraphicsContext.current?.cgContext else {
            let msg = "Drop a photo here, or use CURRENT SHOT / CHOOSE…"
            drawText(msg, in: NSRect(x: a.minX + 12, y: a.midY - 20, width: a.width - 24, height: 40),
                     font: t.font(1), color: t.dim)
            return
        }
        let r = zoomed ? zoomRect(img) : fitRect(img)
        NSGraphicsContext.saveGraphicsState()
        NSBezierPath(rect: a).addClip()
        ctx.saveGState()
        ctx.translateBy(x: 0, y: r.maxY)
        ctx.scaleBy(x: 1, y: -1)
        ctx.interpolationQuality = .high
        ctx.draw(img, in: CGRect(x: r.minX, y: 0, width: r.width, height: r.height))
        ctx.restoreGState()
        NSGraphicsContext.restoreGraphicsState()
        if zoomed {
            drawText("100%", in: NSRect(x: a.minX + 10, y: a.minY + 8, width: 60, height: 20),
                     font: t.font(-1.5, bold: true), color: t.text, align: .left)
        }
    }

    // MARK: mouse

    override func mouseDown(with event: NSEvent) {
        let p = convert(event.locationInWindow, from: nil)
        guard let img = picture, area.contains(p) else { return }
        if event.clickCount == 2 {
            if zoomed {
                zoomed = false
            } else {
                let f = fitRect(img)
                cx = clamp((p.x - f.minX) / f.width, 0, 1)
                cy = clamp((p.y - f.minY) / f.height, 0, 1)
                // keep the clicked spot under the pointer
                let s = 1 / (window?.backingScaleFactor ?? 1)
                let w = CGFloat(img.width) * s, h = CGFloat(img.height) * s
                cx = clamp(cx + (area.midX - p.x) / w, 0, 1)
                cy = clamp(cy + (area.midY - p.y) / h, 0, 1)
                zoomed = true
            }
            needsDisplay = true
            return
        }
        if zoomed { drag = (p, cx, cy) }
    }

    override func mouseDragged(with event: NSEvent) {
        guard let d = drag, let img = picture else { return }
        let p = convert(event.locationInWindow, from: nil)
        let s = 1 / (window?.backingScaleFactor ?? 1)
        cx = clamp(d.cx - (p.x - d.p.x) / (CGFloat(img.width) * s), 0, 1)
        cy = clamp(d.cy - (p.y - d.p.y) / (CGFloat(img.height) * s), 0, 1)
        needsDisplay = true
    }

    override func mouseUp(with event: NSEvent) { drag = nil }

    override func scrollWheel(with event: NSEvent) {
        guard zoomed, let img = picture else { return }
        let k: CGFloat = event.hasPreciseScrollingDeltas ? 1 : 12
        let s = 1 / (window?.backingScaleFactor ?? 1)
        cx = clamp(cx - event.scrollingDeltaX * k / (CGFloat(img.width) * s), 0, 1)
        cy = clamp(cy - event.scrollingDeltaY * k / (CGFloat(img.height) * s), 0, 1)
        needsDisplay = true
    }

    override func resetCursorRects() {
        if zoomed { addCursorRect(area, cursor: NSCursor.openHand) }
    }
}

/// The bar between the reference and the shots: drag to resize, double-click for half and half.
final class SplitDivider: FlippedView {
    var onDrag: ((CGFloat) -> Void)?       // new x of the divider's centre, in the superview
    var onReset: (() -> Void)?
    override func draw(_ dirtyRect: NSRect) {
        Theme.shared.border.setFill()
        NSBezierPath(rect: NSRect(x: bounds.midX - 1, y: 0, width: 2, height: bounds.height)).fill()
        Theme.shared.dim.setFill()
        let gh: CGFloat = 36
        NSBezierPath(roundedRect: NSRect(x: bounds.midX - 2, y: bounds.midY - gh / 2, width: 4, height: gh),
                     xRadius: 2, yRadius: 2).fill()
    }
    override func resetCursorRects() { addCursorRect(bounds, cursor: NSCursor.resizeLeftRight) }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { return true }
    override func mouseDown(with event: NSEvent) {
        if event.clickCount == 2 { onReset?() }
    }
    override func mouseDragged(with event: NSEvent) {
        guard let sv = superview else { return }
        onDrag?(sv.convert(event.locationInWindow, from: nil).x)
    }
}
