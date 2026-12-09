// The filmstrip: oldest left, newest right (or a grid in the right-hand
// panel). Each thumbnail shows the file name and four stars (click a star to
// rate, the same star again to clear). Drawn as one view, so a session of
// hundreds of shots stays quick.

import AppKit

final class FilmstripView: FlippedView {
    weak var ctl: ShootingController?
    var vertical = false { didSet { if vertical != oldValue { relayout() } } }
    var minRating = 0 { didSet { if minRating != oldValue { relayout() } } }
    var activeId: String? { didSet { if activeId != oldValue { needsDisplay = true } } }

    private var all: [CaptureItem] = []
    private var shown: [CaptureItem] = []
    private var rects: [String: NSRect] = [:]
    private var images: [String: NSImage] = [:]
    private var hoverStar: (String, Int)?
    private var tracking: NSTrackingArea?

    let thumbW: CGFloat = 112
    let imgW: CGFloat = 108
    let imgH: CGFloat = 72
    let gap: CGFloat = 8
    let padX: CGFloat = 12
    let padY: CGFloat = 10

    var nameH: CGFloat { return textSize("Ag", Theme.shared.font(-1.5)).height + 3 }
    var starsH: CGFloat { return 20 }
    var cellH: CGFloat { return 2 + imgH + nameH + starsH + 2 }
    /// Height the strip needs along the bottom.
    var stripHeight: CGFloat { return cellH + padY * 2 + 4 }

    override var acceptsFirstResponder: Bool { return false }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { return true }

    // MARK: data

    func setItems(_ items: [CaptureItem]) {
        all = items
        var keep: [String: NSImage] = [:]
        for i in items { if let im = images[i.id] { keep[i.id] = im } }
        images = keep
        relayout()
    }

    func thumbChanged(_ id: String) {
        images[id] = nil
        if let r = rects[id] { setNeedsDisplay(r) }
    }

    func itemChanged(_ id: String) {
        if let r = rects[id] { setNeedsDisplay(r) } else { relayout() }
    }

    private func image(for item: CaptureItem) -> NSImage? {
        if let im = images[item.id] { return im }
        guard let d = item.thumbData, let im = NSImage(data: d) else { return nil }
        images[item.id] = im
        // (5.3) keep at most a few hundred decoded thumbnails: a long timelapse
        // brings thousands of frames. A dropped one is decoded again when drawn.
        imageOrder.append(item.id)
        if imageOrder.count > imageLimit * 2 { imageOrder = imageOrder.filter { images[$0] != nil } }
        while images.count > imageLimit, !imageOrder.isEmpty {
            let old = imageOrder.removeFirst()
            if old != item.id { images[old] = nil }
        }
        return im
    }
    private var imageOrder: [String] = []
    private let imageLimit = 400

    // MARK: layout

    func relayout() {
        shown = all.filter { $0.rating >= minRating }
        rects = [:]
        let sv = enclosingScrollView
        let visibleW = sv?.contentSize.width ?? bounds.width
        let visibleH = sv?.contentSize.height ?? bounds.height
        if vertical {
            let cols = max(1, Int((visibleW - 2 * padX + gap) / (thumbW + gap)))
            let usedW = CGFloat(cols) * (thumbW + gap) - gap
            let x0 = max(padX, (visibleW - usedW) / 2)
            for (i, it) in shown.enumerated() {
                let c = i % cols, r = i / cols
                rects[it.id] = NSRect(x: x0 + CGFloat(c) * (thumbW + gap), y: padY + CGFloat(r) * (cellH + gap),
                                      width: thumbW, height: cellH)
            }
            let rows = (shown.count + cols - 1) / cols
            let h = max(visibleH, padY * 2 + CGFloat(rows) * (cellH + gap))
            setFrameSize(NSSize(width: visibleW, height: h))
        } else {
            for (i, it) in shown.enumerated() {
                rects[it.id] = NSRect(x: padX + CGFloat(i) * (thumbW + gap), y: padY, width: thumbW, height: cellH)
            }
            let w = max(visibleW, padX * 2 + CGFloat(shown.count) * (thumbW + gap) - gap)
            setFrameSize(NSSize(width: w, height: max(visibleH, cellH + padY * 2)))
        }
        needsDisplay = true
    }

    func scrollToEnd() {
        DispatchQueue.main.async { [weak self] in
            guard let me = self, let sv = me.enclosingScrollView else { return }
            let cv = sv.contentView
            let target: NSPoint = me.vertical
                ? NSPoint(x: 0, y: max(0, me.bounds.height - cv.bounds.height))
                : NSPoint(x: max(0, me.bounds.width - cv.bounds.width), y: 0)
            cv.scroll(to: target)
            sv.reflectScrolledClipView(cv)
        }
    }

    func scrollIntoView(_ id: String) {
        guard let r = rects[id], let sv = enclosingScrollView else { return }
        let cv = sv.contentView
        let vis = cv.bounds
        if vis.contains(r) { return }
        var o = vis.origin
        if vertical { o.y = max(0, min(bounds.height - vis.height, r.midY - vis.height / 2)) }
        else { o.x = max(0, min(bounds.width - vis.width, r.midX - vis.width / 2)) }
        cv.scroll(to: o)
        sv.reflectScrolledClipView(cv)
    }

    // MARK: drawing

    override func draw(_ dirtyRect: NSRect) {
        let t = Theme.shared
        for it in shown {
            guard let r = rects[it.id], r.intersects(dirtyRect) else { continue }
            drawCell(it, r, t)
        }
        if shown.isEmpty {
            let msg = all.isEmpty ? "Shots appear here as you take them." : "No shots with that many stars."
            drawText(msg, in: NSRect(x: padX, y: padY, width: max(10, bounds.width - 2 * padX), height: 40),
                     font: t.font(-1), color: t.dim, align: vertical ? .center : .left)
        }
    }

    private func drawCell(_ it: CaptureItem, _ r: NSRect, _ t: Theme) {
        let active = it.id == activeId
        let box = NSBezierPath(roundedRect: r, xRadius: 4, yRadius: 4)
        t.bg.setFill()
        box.fill()
        let imgR = NSRect(x: r.minX + 2, y: r.minY + 2, width: imgW, height: imgH)
        NSColor(white: 0.07, alpha: 1).setFill()
        NSBezierPath(rect: imgR).fill()
        if let im = image(for: it), im.size.width > 0, im.size.height > 0 {
            // object-fit: cover
            let s = max(imgW / im.size.width, imgH / im.size.height)
            let sw = imgW / s, sh = imgH / s
            let from = NSRect(x: (im.size.width - sw) / 2, y: (im.size.height - sh) / 2, width: sw, height: sh)
            im.draw(in: imgR, from: from, operation: .sourceOver, fraction: 1, respectFlipped: true, hints: nil)
        } else {
            drawText("…", in: imgR, font: t.font(-1), color: t.dim)
        }
        if it.rawPending {
            let f = t.font(-3, bold: true)
            let ts = textSize("RAW…", f)
            let br = NSRect(x: imgR.maxX - ts.width - 12, y: imgR.minY + 3, width: ts.width + 9, height: ts.height + 2)
            NSColor.black.withAlphaComponent(0.65).setFill()
            NSBezierPath(roundedRect: br, xRadius: 3, yRadius: 3).fill()
            drawText("RAW…", in: br, font: f, color: t.warn)
        }
        if let m = ctl?.wlMarks[it.id], m.check {   // Wireless Mode: a select (✓) on the device
            let f = t.font(-2, bold: true)
            let ts = textSize("✓", f)
            let br = NSRect(x: imgR.minX + 3, y: imgR.minY + 3, width: ts.width + 10, height: ts.height + 2)
            t.ready.setFill()
            NSBezierPath(roundedRect: br, xRadius: 3, yRadius: 3).fill()
            drawText("✓", in: br, font: f, color: .black)
        }
        if let m = ctl?.wlMarks[it.id], m.reject {   // Wireless Mode (TetherGallery): a Reject on the device
            let f = t.font(-2, bold: true)
            let ts = textSize("✗", f)
            let br = NSRect(x: imgR.minX + 3, y: imgR.minY + 3, width: ts.width + 10, height: ts.height + 2)
            t.error.setFill()
            NSBezierPath(roundedRect: br, xRadius: 3, yRadius: 3).fill()
            drawText("✗", in: br, font: f, color: .white)
        }
        let nameR = NSRect(x: r.minX + 3, y: imgR.maxY + 1, width: r.width - 6, height: nameH)
        drawText(it.baseName, in: nameR, font: t.font(-1.5), color: active ? t.text : t.dim)
        // stars
        let side: CGFloat = 13
        let total = side * 4 + 2 * 3
        var x = r.midX - total / 2
        let y = nameR.maxY + (starsH - side) / 2 - 1
        for n in 1...4 {
            let sr = NSRect(x: x, y: y, width: side, height: side)
            let filled = n <= it.rating
            var hot = false
            if let h = hoverStar, h.0 == it.id, n <= h.1 { hot = true }
            if filled || hot {
                Icons.draw(.starFilled, in: sr, color: hot && !filled ? t.star.withAlphaComponent(0.6) : t.star)
            } else {
                Icons.draw(.starFilled, in: sr, color: t.border)
            }
            x += side + 2
        }
        if active {
            t.accent.setStroke()
            let b = NSBezierPath(roundedRect: r.insetBy(dx: 1, dy: 1), xRadius: 4, yRadius: 4)
            b.lineWidth = 2
            b.stroke()
        }
    }

    // MARK: mouse

    private func hit(_ p: NSPoint) -> (CaptureItem, Int)? {
        for it in shown {
            guard let r = rects[it.id], r.contains(p) else { continue }
            let starTop = r.minY + 2 + imgH + nameH
            if p.y >= starTop - 2 {
                let side: CGFloat = 13
                let total = side * 4 + 2 * 3
                let x0 = r.midX - total / 2
                let n = Int(floor((p.x - x0 + 1) / (side + 2))) + 1
                if n >= 1 && n <= 4 { return (it, n) }
            }
            return (it, 0)
        }
        return nil
    }

    override func updateTrackingAreas() {
        if let ta = tracking { removeTrackingArea(ta) }
        let ta = NSTrackingArea(rect: .zero, options: [.mouseMoved, .mouseEnteredAndExited, .activeAlways, .inVisibleRect],
                                owner: self, userInfo: nil)
        addTrackingArea(ta)
        tracking = ta
        super.updateTrackingAreas()
    }

    override func mouseMoved(with event: NSEvent) {
        let p = convert(event.locationInWindow, from: nil)
        var h: (String, Int)? = nil
        if let (it, n) = hit(p), n > 0 { h = (it.id, n) }
        let changed = (h?.0 != hoverStar?.0) || (h?.1 != hoverStar?.1)
        if changed {
            if let old = hoverStar?.0, let r = rects[old] { setNeedsDisplay(r) }
            hoverStar = h
            if let nw = h?.0, let r = rects[nw] { setNeedsDisplay(r) }
        }
    }

    override func mouseExited(with event: NSEvent) {
        if let old = hoverStar?.0, let r = rects[old] { setNeedsDisplay(r) }
        hoverStar = nil
    }

    override func mouseDown(with event: NSEvent) { }

    override func rightMouseDown(with event: NSEvent) {
        let p = convert(event.locationInWindow, from: nil)
        guard let (it, _) = hit(p), let menu = ctl?.thumbnailMenu(it.id) else { return }
        NSMenu.popUpContextMenu(menu, with: event, for: self)
    }

    override func mouseUp(with event: NSEvent) {
        let p = convert(event.locationInWindow, from: nil)
        guard let (it, n) = hit(p) else { return }
        if n > 0 {
            ctl?.sendRating(it.id, it.rating == n ? 0 : n)   // same star again clears
        } else if it.hasJpeg {
            ctl?.showShot(it.id)
        }
    }
}

/// Scroll view for the strip: a plain mouse wheel scrolls it sideways.
final class FilmstripScroll: NSScrollView {
    var horizontal = true
    override func scrollWheel(with event: NSEvent) {
        if horizontal && abs(event.scrollingDeltaY) > abs(event.scrollingDeltaX) {
            let k: CGFloat = event.hasPreciseScrollingDeltas ? 1 : 12
            let cv = contentView
            var o = cv.bounds.origin
            let maxX = max(0, (documentView?.frame.width ?? 0) - cv.bounds.width)
            o.x = clamp(o.x - event.scrollingDeltaY * k, 0, maxX)
            cv.scroll(to: o)
            reflectScrolledClipView(cv)
            return
        }
        super.scrollWheel(with: event)
    }
}
