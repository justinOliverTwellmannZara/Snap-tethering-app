// Focus checker: the camera's AF point at 100% (or 200%) of the
// full-resolution photo. Starts docked in the top-right corner (the fit view
// leaves room for it); drag the title bar to float it anywhere, drag the
// bottom-right corner to resize, double-click the title bar to dock it again.

import AppKit

final class LoupeView: FlippedView, Themed {
    weak var ctl: ShootingController?

    var picture: Picture?            // full-res original of the shot on screen
    var primary: NSRect?             // AF box (fractions), nil = not found
    var message = "" { didSet { needsDisplay = true } }
    var label = "" { didSet { needsDisplay = true } }
    var zoom = 1 { didSet { zoom100.isOn = zoom == 1; zoom200.isOn = zoom == 2; needsDisplay = true } }

    let zoom100 = ThemedButton("100%", style: .mini, tip: "Show the focus point at 100%")
    let zoom200 = ThemedButton("200%", style: .mini, tip: "Show the focus point at 200%")
    let closeBtn = ThemedButton("", icon: .close, style: .mini, tip: "Hide the focus checker (C)")

    private var headerH: CGFloat { return max(26, textSize("Ag", Theme.shared.font(-1)).height + 12) }
    private enum DragKind { case move, resize }
    private var dragKind: DragKind?
    private var dragStart = NSPoint.zero
    private var frameStart = NSRect.zero
    private var dragMoved = false

    override init(frame: NSRect) {
        super.init(frame: frame)
        wantsLayer = true
        for b in [zoom100, zoom200, closeBtn] { addSubview(b) }
        zoom100.onClick = { [weak self] in self?.ctl?.setLoupeZoom(1) }
        zoom200.onClick = { [weak self] in self?.ctl?.setLoupeZoom(2) }
        closeBtn.onClick = { [weak self] in self?.ctl?.setFocusCheck(false) }
        toolTip = nil
    }
    required init?(coder: NSCoder) { fatalError("not used") }

    func applyTheme() {
        for b in [zoom100, zoom200, closeBtn] { b.sizeToFit() }
        layoutHeader()
        needsDisplay = true
    }

    override func setFrameSize(_ newSize: NSSize) {
        super.setFrameSize(newSize)
        layoutHeader()
    }

    private func layoutHeader() {
        var x = bounds.width - 6
        for b in [closeBtn, zoom200, zoom100] {
            b.sizeToFit()
            if b === closeBtn { b.setFrameSize(NSSize(width: b.frame.height, height: b.frame.height)) }
            x -= b.frame.width
            b.setFrameOrigin(NSPoint(x: x, y: (headerH - b.frame.height) / 2))
            x -= 4
        }
    }

    var viewRect: NSRect { return NSRect(x: 1, y: headerH, width: bounds.width - 2, height: bounds.height - headerH - 1) }

    override func draw(_ dirtyRect: NSRect) {
        let t = Theme.shared
        let outer = NSBezierPath(roundedRect: bounds.insetBy(dx: 0.5, dy: 0.5), xRadius: 6, yRadius: 6)
        t.panel.withAlphaComponent(0.97).setFill()
        outer.fill()
        // title bar
        let titleF = t.font(-1, bold: true)
        let titleW = textSize("Focus", titleF).width
        drawText("Focus", in: NSRect(x: 10, y: 0, width: titleW + 2, height: headerH), font: titleF, color: t.text, align: .left)
        let labelMaxX = zoom100.frame.minX - 8
        if labelMaxX > titleW + 24 {
            drawText(label, in: NSRect(x: titleW + 18, y: 0, width: labelMaxX - titleW - 18, height: headerH),
                     font: t.font(-1.5), color: t.dim, align: .left)
        }
        // picture
        let vr = viewRect
        NSGraphicsContext.saveGraphicsState()
        NSBezierPath(rect: vr).addClip()
        NSColor.black.setFill()
        NSBezierPath(rect: vr).fill()
        if let pic = picture, let ctx = NSGraphicsContext.current?.cgContext {
            let backing = window?.backingScaleFactor ?? 1
            let s = CGFloat(zoom) / backing          // points per image pixel
            let c = primary ?? NSRect(x: 0.5, y: 0.5, width: 0, height: 0)   // centre x/y in .origin
            let cx = c.origin.x * pic.w, cy = c.origin.y * pic.h
            let left = vr.midX - cx * s, top = vr.midY - cy * s
            // flipped view: draw the CGImage upright by flipping locally
            ctx.saveGState()
            ctx.translateBy(x: 0, y: top + pic.h * s)
            ctx.scaleBy(x: 1, y: -1)
            ctx.interpolationQuality = zoom >= 2 ? .none : .high
            ctx.draw(pic.image, in: CGRect(x: left, y: 0, width: pic.w * s, height: pic.h * s))
            ctx.restoreGState()
            if let p = primary {
                let bw = p.width * pic.w * s, bh = p.height * pic.h * s
                let br = NSRect(x: vr.midX - bw / 2, y: vr.midY - bh / 2, width: bw, height: bh)
                let bp = NSBezierPath(roundedRect: br, xRadius: 2, yRadius: 2)
                NSColor.black.withAlphaComponent(0.6).setStroke()
                bp.lineWidth = 4
                bp.stroke()
                t.afBox.setStroke()
                bp.lineWidth = 2
                bp.stroke()
            }
        }
        if !message.isEmpty {
            let f = t.font(-1.5)
            let ps = NSMutableParagraphStyle()
            ps.alignment = .center
            let attrs: [NSAttributedStringKey: Any] = [.font: f, .foregroundColor: t.text, .paragraphStyle: ps]
            let inner = vr.insetBy(dx: 12, dy: 8)
            let br = (message as NSString).boundingRect(with: NSSize(width: inner.width, height: 1000),
                                                         options: [.usesLineFragmentOrigin], attributes: attrs)
            let box = NSRect(x: inner.minX, y: inner.maxY - br.height - 8, width: inner.width, height: br.height + 8)
            NSColor.black.withAlphaComponent(0.65).setFill()
            NSBezierPath(roundedRect: box, xRadius: 4, yRadius: 4).fill()
            (message as NSString).draw(with: box.insetBy(dx: 4, dy: 4), options: [.usesLineFragmentOrigin], attributes: attrs)
        }
        NSGraphicsContext.restoreGraphicsState()
        // resize grip
        t.dim.setStroke()
        for k in 0..<3 {
            let o = CGFloat(4 + k * 4)
            let g = NSBezierPath()
            g.move(to: NSPoint(x: bounds.maxX - o, y: bounds.maxY - 3))
            g.line(to: NSPoint(x: bounds.maxX - 3, y: bounds.maxY - o))
            g.lineWidth = 1
            g.stroke()
        }
        t.border.setStroke()
        outer.lineWidth = 1
        outer.stroke()
    }

    override func mouseDown(with event: NSEvent) {
        let p = convert(event.locationInWindow, from: nil)
        let inGrip = p.x > bounds.width - 18 && p.y > bounds.height - 18
        if inGrip {
            dragKind = .resize
        } else if p.y < headerH {
            if event.clickCount == 2 {
                dragKind = nil
                ctl?.dockLoupe()
                return
            }
            dragKind = .move
        } else {
            dragKind = nil
            return
        }
        dragStart = superview?.convert(event.locationInWindow, from: nil) ?? .zero
        frameStart = frame
        dragMoved = false
    }

    override func mouseDragged(with event: NSEvent) {
        guard let k = dragKind, let sv = superview else { return }
        let p = sv.convert(event.locationInWindow, from: nil)
        let dx = p.x - dragStart.x, dy = p.y - dragStart.y
        if !dragMoved && hypot(dx, dy) < 2 { return }
        dragMoved = true
        switch k {
        case .move:
            ctl?.loupeMoved(to: NSPoint(x: frameStart.minX + dx, y: frameStart.minY + dy))
        case .resize:
            let w = max(180, frameStart.width + dx), h = max(200, frameStart.height + dy)
            ctl?.loupeResized(to: NSSize(width: w, height: h))
        }
    }

    override func mouseUp(with event: NSEvent) {
        if dragMoved, let k = dragKind { ctl?.loupeDragEnded(resized: k == .resize) }
        dragKind = nil
        dragMoved = false
    }

    override func resetCursorRects() {
        addCursorRect(NSRect(x: bounds.width - 18, y: bounds.height - 18, width: 18, height: 18), cursor: NSCursor.crosshair)
    }
}
