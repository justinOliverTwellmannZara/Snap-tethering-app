// The photo area: fit / 100% / 200% zoom, panning, and the AF boxes.
//
// Two pictures, as in the browser version: `low` is the ~2000 px preview shown
// in fit view; `hi` is the camera's full-resolution original used when zoomed,
// so 100% really is one image pixel per screen pixel. Browsing while zoomed
// keeps the zoom level AND the same spot of the frame (e.g. the eye).
//
// Positions (tx, ty) are kept in top-left-origin "stage" coordinates like the
// browser's; the view itself is not flipped and converts when drawing.

import AppKit

final class PhotoView: NSView {
    weak var ctl: ShootingController?

    var level = 0                 // 0 = whole shot (fit), 1 = 100%, 2 = 200%
    var tx: CGFloat = 0, ty: CGFloat = 0
    var captureId: String?        // shot currently shown
    var low: Picture?
    var lowFor: String?
    var hi: Picture?
    var hiFor: String?
    var nativeScale = true
    var lowToken = 0

    final class HiPending {
        let captureId: String, level: Int, cx: CGFloat, cy: CGFloat, u: CGFloat, v: CGFloat
        init(_ id: String, _ level: Int, _ cx: CGFloat, _ cy: CGFloat, _ u: CGFloat, _ v: CGFloat) {
            captureId = id; self.level = level; self.cx = cx; self.cy = cy; self.u = u; self.v = v
        }
    }
    final class Browse {
        let captureId: String
        init(_ id: String) { captureId = id }
    }
    var hiPending: HiPending?
    var browse: Browse?

    /// AF boxes for `captureId` (fractions of the upright picture; origin = CENTRE), drawn when set.
    var afPrimary: NSRect?
    var afOthers: [NSRect] = []

    private var drag: (x: CGFloat, y: CGFloat, tx: CGFloat, ty: CGFloat, moved: Bool)?

    override init(frame: NSRect) {
        super.init(frame: frame)
        wantsLayer = true
        layerContentsRedrawPolicy = .onSetNeedsDisplay
    }
    required init?(coder: NSCoder) { fatalError("not used") }

    override var acceptsFirstResponder: Bool { return true }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { return true }

    var W: CGFloat { return bounds.width }
    var H: CGFloat { return bounds.height }
    var zoomed: Bool { return level > 0 && hi != nil }

    private func topLeft(_ e: NSEvent) -> NSPoint {
        let p = convert(e.locationInWindow, from: nil)
        return NSPoint(x: p.x, y: bounds.height - p.y)
    }

    // MARK: geometry

    func fitScale(_ src: Picture, bottom: CGFloat? = nil, right: CGFloat? = nil) -> CGFloat {
        let b = bottom ?? (ctl?.bottomInset() ?? 0)
        let r = right ?? (ctl?.rightInset() ?? 0)
        return min(max(50, W - r) / src.w, max(50, H - b) / src.h)
    }

    func levelScale(_ level: Int, _ src: Picture? = nil) -> CGFloat {
        guard let s = src ?? hi else { return 1 }
        let backing = window?.backingScaleFactor ?? 1
        let native = CGFloat(level) / backing
        let floor = fitScale(s, bottom: 0, right: 0) * (level == 1 ? 1.5 : 3)
        nativeScale = native >= floor
        return max(native, floor)
    }

    func currentScale() -> CGFloat {
        if zoomed { return levelScale(level) }
        if let l = low { return fitScale(l) }
        return 1
    }

    /// Which fraction of the picture is under stage point (cx, cy).
    func normalizedPoint(_ cx: CGFloat, _ cy: CGFloat) -> (CGFloat, CGFloat) {
        guard let src = zoomed ? hi : low else { return (0.5, 0.5) }
        let s = currentScale()
        let u = (cx - tx) / (src.w * s)
        let v = (cy - ty) / (src.h * s)
        return (clamp(u, 0, 1), clamp(v, 0, 1))
    }

    /// Displayed picture rect in stage (top-left) coordinates.
    func displayedRect() -> NSRect? {
        guard let src = zoomed ? hi : low else { return nil }
        let s = currentScale()
        return NSRect(x: tx, y: ty, width: src.w * s, height: src.h * s)
    }

    func render() {
        guard let src = zoomed ? hi : low else {
            needsDisplay = true
            ctl?.updateZoomBadge()
            return
        }
        let s = zoomed ? levelScale(level) : fitScale(src)
        let dw = src.w * s, dh = src.h * s
        if !zoomed {
            tx = (max(50, W - (ctl?.rightInset() ?? 0)) - dw) / 2
            ty = (max(50, H - (ctl?.bottomInset() ?? 0)) - dh) / 2
        } else {
            tx = dw <= W ? (W - dw) / 2 : min(0, max(W - dw, tx))
            ty = dh <= H ? (H - dh) / 2 : min(0, max(H - dh, ty))
        }
        needsDisplay = true
        window?.invalidateCursorRects(for: self)
        ctl?.updateZoomBadge()
    }

    override func setFrameSize(_ newSize: NSSize) {
        super.setFrameSize(newSize)
        render()
    }

    override func viewDidChangeBackingProperties() {
        super.viewDidChangeBackingProperties()
        render()
    }

    // MARK: drawing

    override func draw(_ dirtyRect: NSRect) {
        Theme.shared.stage.setFill()
        NSBezierPath(rect: bounds).fill()
        guard let ctx = NSGraphicsContext.current?.cgContext else { return }
        guard let src = zoomed ? hi : low, let r = displayedRect() else {
            if low == nil && captureId == nil {
                let t = Theme.shared
                let msg = "No photo yet. Press Space or click SHOOT."
                let f = t.font(2)
                let ts = textSize(msg, f)
                let box = NSRect(x: bounds.midX - ts.width / 2 - 20,
                                 y: bounds.height - (max(50, H - (ctl?.bottomInset() ?? 0)) / 2) - ts.height / 2 - 12,
                                 width: ts.width + 40, height: ts.height + 24)
                let attrs: [NSAttributedStringKey: Any] = [.font: f, .foregroundColor: t.dim]
                (msg as NSString).draw(at: NSPoint(x: box.minX + 20, y: box.minY + 12), withAttributes: attrs)
            }
            return
        }
        let dest = CGRect(x: r.minX, y: H - r.minY - r.height, width: r.width, height: r.height)
        ctx.saveGState()
        ctx.interpolationQuality = .high
        ctx.draw(src.image, in: dest)
        ctx.restoreGState()

        // overlay (a PNG with transparency) stretched over the photo's frame
        if let ov = ctl?.overlayToDraw(forWidth: r.width, height: r.height) {
            ctx.saveGState()
            ctx.setAlpha(ov.1)
            ctx.interpolationQuality = .high
            ctx.draw(ov.0, in: dest)
            ctx.restoreGState()
        }

        // AF boxes on the photo (focus check on)
        if let p = afPrimary {
            drawAfBox(p, in: r, primary: true)
            for o in afOthers { drawAfBox(o, in: r, primary: false) }
        }
    }

    private func drawAfBox(_ b: NSRect, in r: NSRect, primary: Bool) {
        let w = max(6, b.width * r.width), h = max(6, b.height * r.height)
        // b.origin = centre of the box (fractions), b.size = its size
        let x = r.minX + b.origin.x * r.width - w / 2
        let yTop = r.minY + b.origin.y * r.height - h / 2
        let rect = NSRect(x: x, y: H - yTop - h, width: w, height: h)
        let p = NSBezierPath(roundedRect: rect, xRadius: 2, yRadius: 2)
        NSColor.black.withAlphaComponent(0.6).setStroke()
        p.lineWidth = primary ? 4 : 3
        p.stroke()
        (primary ? Theme.shared.afBox : Theme.shared.afBox.withAlphaComponent(0.5)).setStroke()
        p.lineWidth = primary ? 2 : 1
        p.stroke()
    }

    override func resetCursorRects() {
        if zoomed { addCursorRect(bounds, cursor: drag?.moved == true ? NSCursor.closedHand : NSCursor.openHand) }
    }

    // MARK: mouse

    override func mouseDown(with event: NSEvent) {
        window?.makeFirstResponder(self)
        let p = topLeft(event)
        if event.clickCount == 2 {
            drag = nil
            ctl?.cycleZoom(p.x, p.y)
            return
        }
        guard level > 0 else { return }
        drag = (p.x, p.y, tx, ty, false)
    }

    override func mouseDragged(with event: NSEvent) {
        guard var d = drag else { return }
        let p = topLeft(event)
        let dx = p.x - d.x, dy = p.y - d.y
        if !d.moved && hypot(dx, dy) < 4 { return }
        if !d.moved { NSCursor.closedHand.set() }
        d.moved = true
        drag = d
        tx = d.tx + dx
        ty = d.ty + dy
        render()
    }

    override func mouseUp(with event: NSEvent) {
        if drag?.moved == true { window?.invalidateCursorRects(for: self) }
        drag = nil
    }

    override func scrollWheel(with event: NSEvent) {
        if level == 0 || event.modifierFlags.contains(.control) { return }
        let k: CGFloat = event.hasPreciseScrollingDeltas ? 1 : 12
        tx += event.scrollingDeltaX * k
        ty += event.scrollingDeltaY * k
        render()
    }
}
