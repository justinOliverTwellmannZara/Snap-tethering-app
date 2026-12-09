// Themed controls drawn by the app itself, so every colour, font and size
// follows Settings: buttons (toolbar, mini, primary), segmented pickers, a
// check box, and the panels that slide in from the window edges.

import AppKit

class FlippedView: NSView {
    override var isFlipped: Bool { return true }
}

/// A view that paints one theme colour (with optional border lines).
class ColorView: FlippedView {
    var fill: () -> NSColor = { Theme.shared.panel }
    var borderEdges: [NSRectEdge] = []
    override func draw(_ dirtyRect: NSRect) {
        fill().setFill()
        NSBezierPath(rect: bounds).fill()
        if !borderEdges.isEmpty {
            Theme.shared.border.setFill()
            for e in borderEdges {
                switch e {
                case .minY: NSBezierPath(rect: NSRect(x: 0, y: 0, width: bounds.width, height: 1)).fill()
                case .maxY: NSBezierPath(rect: NSRect(x: 0, y: bounds.height - 1, width: bounds.width, height: 1)).fill()
                case .minX: NSBezierPath(rect: NSRect(x: 0, y: 0, width: 1, height: bounds.height)).fill()
                case .maxX: NSBezierPath(rect: NSRect(x: bounds.width - 1, y: 0, width: 1, height: bounds.height)).fill()
                }
            }
        }
    }
}

func textSize(_ s: String, _ font: NSFont) -> NSSize {
    let sz = (s as NSString).size(withAttributes: [NSAttributedStringKey.font: font])
    return NSSize(width: ceil(sz.width), height: ceil(sz.height))
}

func drawText(_ s: String, in r: NSRect, font: NSFont, color: NSColor, align: NSTextAlignment = .center) {
    let ps = NSMutableParagraphStyle()
    ps.alignment = align
    ps.lineBreakMode = .byTruncatingTail
    let attrs: [NSAttributedStringKey: Any] = [.font: font, .foregroundColor: color, .paragraphStyle: ps]
    let h = textSize(s, font).height
    let rr = NSRect(x: r.minX, y: r.midY - h / 2, width: r.width, height: h)
    (s as NSString).draw(with: rr, options: [.usesLineFragmentOrigin, .truncatesLastVisibleLine], attributes: attrs)
}

// MARK: - Button

final class ThemedButton: FlippedView {
    enum Style { case tool, mini, primary, pill }

    var title: String { didSet { invalidate() } }
    var icon: Icon? { didSet { needsDisplay = true } }
    let style: Style
    var isOn = false { didSet { if isOn != oldValue { needsDisplay = true } } }
    var isEnabled = true { didSet { if isEnabled != oldValue { needsDisplay = true } } }
    /// Colour for the "on" state (default: the accent).
    var onColor: NSColor? { didSet { needsDisplay = true } }
    /// A temporary state colour (e.g. AF busy / ok / failed) for border + label.
    var stateColor: NSColor? { didSet { needsDisplay = true } }
    var onClick: (() -> Void)?
    /// Tool buttons: show the caption under the icon (Settings > Toolbar labels).
    var showsLabel = true { didSet { invalidate() } }
    /// Size the button for this text too, so changing titles don't jump (e.g. "AF ✓").
    var widthTemplate: String?

    private var hover = false
    private var pressed = false
    private var tracking: NSTrackingArea?

    init(_ title: String, icon: Icon? = nil, style: Style, tip: String? = nil) {
        self.title = title
        self.icon = icon
        self.style = style
        super.init(frame: .zero)
        toolTip = tip
        sizeToFit()
    }
    required init?(coder: NSCoder) { fatalError("not used") }

    override var acceptsFirstResponder: Bool { return false }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { return true }

    private func invalidate() {
        needsDisplay = true
    }

    var preferredSize: NSSize {
        let t = Theme.shared
        switch style {
        case .tool:
            let f = t.font(-2.5, bold: true)
            let iconSide = round(t.fontSize * 1.6)
            if !showsLabel || title.isEmpty { return NSSize(width: iconSide + 18, height: iconSide + 16) }
            let w = max(textSize(title, f).width + 16, iconSide + 22)
            return NSSize(width: w, height: iconSide + textSize(title, f).height + 16)
        case .mini, .pill:
            let f = t.font(-1.5, bold: true)
            var ts = textSize(title, f)
            if let tpl = widthTemplate { ts.width = max(ts.width, textSize(tpl, f).width) }
            let iconW: CGFloat = icon == nil ? 0 : ts.height + (title.isEmpty ? 0 : 5)
            return NSSize(width: ts.width + iconW + 16, height: ts.height + 9)
        case .primary:
            let f = t.font(1, bold: true)
            let ts = textSize(title, f)
            let iconSide = round(t.fontSize * 1.75)
            return NSSize(width: ts.width + iconSide + 40, height: max(iconSide + 18, ts.height + 22))
        }
    }

    func sizeToFit() {
        setFrameSize(preferredSize)
    }

    override func updateTrackingAreas() {
        if let ta = tracking { removeTrackingArea(ta) }
        let ta = NSTrackingArea(rect: .zero, options: [.mouseEnteredAndExited, .activeAlways, .inVisibleRect],
                                owner: self, userInfo: nil)
        addTrackingArea(ta)
        tracking = ta
        super.updateTrackingAreas()
    }
    override func mouseEntered(with event: NSEvent) { hover = true; needsDisplay = true }
    override func mouseExited(with event: NSEvent) { hover = false; needsDisplay = true }

    override func mouseDown(with event: NSEvent) {
        guard isEnabled else { return }
        pressed = true
        needsDisplay = true
        var inside = true
        while let e = window?.nextEvent(matching: [.leftMouseUp, .leftMouseDragged]) {
            let p = convert(e.locationInWindow, from: nil)
            inside = bounds.contains(p)
            if pressed != inside { pressed = inside; needsDisplay = true }
            if e.type == .leftMouseUp { break }
        }
        pressed = false
        needsDisplay = true
        if inside { onClick?() }
    }

    override func draw(_ dirtyRect: NSRect) {
        let t = Theme.shared
        let on = isOn
        let accent = onColor ?? t.accent
        var fg = on ? accent : (hover ? t.text : t.dim)
        var border = on ? accent : t.border
        if let sc = stateColor { fg = sc; border = sc }
        let r = bounds.insetBy(dx: 0.5, dy: 0.5)
        let radius: CGFloat = style == .pill ? r.height / 2 : (style == .tool || style == .primary ? 7 : 4)
        let path = NSBezierPath(roundedRect: r, xRadius: radius, yRadius: radius)

        if style == .primary {
            var fill = isEnabled ? t.accent : t.border
            if pressed { fill = fill.blended(withFraction: 0.25, of: .black) ?? fill }
            else if hover && isEnabled { fill = fill.blended(withFraction: 0.12, of: .white) ?? fill }
            fill.setFill()
            path.fill()
            let label = isEnabled ? (t.accent.luminance > 0.6 ? NSColor.black : NSColor.white) : t.dim
            let f = t.font(1, bold: true)
            let iconSide = round(t.fontSize * 1.75)
            let tw = textSize(title, f).width
            let total = iconSide + 10 + tw
            let x0 = bounds.midX - total / 2
            Icons.draw(.shoot, in: NSRect(x: x0, y: bounds.midY - iconSide / 2, width: iconSide, height: iconSide), color: label)
            drawText(title, in: NSRect(x: x0 + iconSide + 10, y: 0, width: tw + 2, height: bounds.height),
                     font: f, color: label, align: .left)
            return
        }

        if on {
            accent.withAlphaComponent(0.16).setFill()
            path.fill()
        } else if pressed {
            t.text.withAlphaComponent(0.14).setFill()
            path.fill()
        } else if hover && isEnabled {
            t.text.withAlphaComponent(0.06).setFill()
            path.fill()
        }
        if style != .tool || on || hover {
            border.setStroke()
            path.lineWidth = 1
            path.stroke()
        }
        if !isEnabled { fg = t.dim.withAlphaComponent(0.45) }

        switch style {
        case .tool:
            let f = t.font(-2.5, bold: true)
            let iconSide = round(t.fontSize * 1.6)
            if !showsLabel || title.isEmpty {
                if let ic = icon {
                    Icons.draw(ic, in: NSRect(x: bounds.midX - iconSide / 2, y: bounds.midY - iconSide / 2,
                                              width: iconSide, height: iconSide), color: fg)
                }
            } else {
                let th = textSize(title, f).height
                let top = (bounds.height - iconSide - th - 3) / 2
                if let ic = icon {
                    Icons.draw(ic, in: NSRect(x: bounds.midX - iconSide / 2, y: top, width: iconSide, height: iconSide), color: fg)
                }
                drawText(title, in: NSRect(x: 2, y: top + iconSide + 3, width: bounds.width - 4, height: th),
                         font: f, color: fg)
            }
        case .mini, .pill:
            let f = t.font(-1.5, bold: true)
            if let ic = icon {
                let side = textSize("M", f).height
                if title.isEmpty {
                    Icons.draw(ic, in: NSRect(x: bounds.midX - side / 2, y: bounds.midY - side / 2, width: side, height: side), color: fg)
                } else {
                    let tw = textSize(title, f).width
                    let x0 = bounds.midX - (side + 5 + tw) / 2
                    Icons.draw(ic, in: NSRect(x: x0, y: bounds.midY - side / 2, width: side, height: side), color: fg)
                    drawText(title, in: NSRect(x: x0 + side + 5, y: 0, width: tw + 2, height: bounds.height),
                             font: f, color: fg, align: .left)
                }
            } else {
                drawText(title, in: bounds.insetBy(dx: 4, dy: 0), font: f, color: fg)
            }
        case .primary:
            break
        }
    }
}

// MARK: - Segmented picker

final class ThemedSegmented: FlippedView {
    struct Item {
        let key: String
        let title: String
        let tip: String
    }
    var label: String?
    var items: [Item] { didSet { sizeToFit(); needsDisplay = true } }
    var selected: String? { didSet { needsDisplay = true } }
    var onSelect: ((String) -> Void)?
    var tall = false
    private var hover: Int = -1
    private var tracking: NSTrackingArea?

    init(label: String?, items: [Item], tall: Bool = false) {
        self.label = label
        self.items = items
        self.tall = tall
        super.init(frame: .zero)
        sizeToFit()
    }
    required init?(coder: NSCoder) { fatalError("not used") }

    override var acceptsFirstResponder: Bool { return false }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { return true }

    private var font: NSFont { return Theme.shared.font(tall ? -1 : -1.5, bold: true) }
    private var labelWidth: CGFloat { return label == nil ? 0 : textSize(label!, Theme.shared.font(-2.5, bold: true)).width + 18 }
    private func segWidth(_ i: Int) -> CGFloat { return textSize(items[i].title, font).width + (tall ? 24 : 14) }

    func sizeToFit() {
        var w = labelWidth
        for i in 0..<items.count { w += segWidth(i) }
        let h = textSize("M", font).height + (tall ? 22 : 8)
        setFrameSize(NSSize(width: ceil(w) + 1, height: h))
    }

    private func segRect(_ i: Int) -> NSRect {
        var x = labelWidth
        for k in 0..<i { x += segWidth(k) }
        return NSRect(x: x, y: 0, width: segWidth(i), height: bounds.height)
    }

    private func index(at p: NSPoint) -> Int {
        for i in 0..<items.count where segRect(i).contains(p) { return i }
        return -1
    }

    override func updateTrackingAreas() {
        if let ta = tracking { removeTrackingArea(ta) }
        let ta = NSTrackingArea(rect: .zero, options: [.mouseEnteredAndExited, .mouseMoved, .activeAlways, .inVisibleRect],
                                owner: self, userInfo: nil)
        addTrackingArea(ta)
        tracking = ta
        super.updateTrackingAreas()
    }
    override func mouseMoved(with event: NSEvent) {
        let i = index(at: convert(event.locationInWindow, from: nil))
        if i != hover {
            hover = i
            needsDisplay = true
            toolTip = i >= 0 && !items[i].tip.isEmpty ? items[i].tip : nil
        }
    }
    override func mouseExited(with event: NSEvent) { hover = -1; needsDisplay = true }

    override func mouseUp(with event: NSEvent) {
        let i = index(at: convert(event.locationInWindow, from: nil))
        if i >= 0 { onSelect?(items[i].key) }
    }
    override func mouseDown(with event: NSEvent) { }

    override func draw(_ dirtyRect: NSRect) {
        let t = Theme.shared
        let r = bounds.insetBy(dx: 0.5, dy: 0.5)
        let path = NSBezierPath(roundedRect: r, xRadius: 6, yRadius: 6)
        t.border.setStroke()
        path.lineWidth = 1
        path.stroke()
        if let l = label {
            drawText(l, in: NSRect(x: 4, y: 0, width: labelWidth - 6, height: bounds.height),
                     font: t.font(-2.5, bold: true), color: t.dim)
        }
        NSGraphicsContext.saveGraphicsState()
        path.addClip()
        for i in 0..<items.count {
            let sr = segRect(i)
            let sel = items[i].key == selected
            if sel {
                t.accent.withAlphaComponent(0.2).setFill()
                NSBezierPath(rect: sr).fill()
            } else if i == hover {
                t.text.withAlphaComponent(0.06).setFill()
                NSBezierPath(rect: sr).fill()
            }
            if i > 0 || label != nil {
                t.border.setFill()
                NSBezierPath(rect: NSRect(x: sr.minX, y: 0, width: 1, height: bounds.height)).fill()
            }
            drawText(items[i].title, in: sr, font: font, color: sel ? t.accent : (i == hover ? t.text : t.dim))
        }
        NSGraphicsContext.restoreGraphicsState()
    }
}

// MARK: - Check box

final class ThemedCheck: FlippedView {
    var title: String { didSet { sizeToFit(); needsDisplay = true } }
    var isOn: Bool { didSet { needsDisplay = true } }
    var onChange: ((Bool) -> Void)?

    init(_ title: String, on: Bool, tip: String? = nil) {
        self.title = title
        self.isOn = on
        super.init(frame: .zero)
        toolTip = tip
        sizeToFit()
    }
    required init?(coder: NSCoder) { fatalError("not used") }
    override var acceptsFirstResponder: Bool { return false }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { return true }

    func sizeToFit() {
        let f = Theme.shared.font(-1)
        let ts = textSize(title, f)
        setFrameSize(NSSize(width: ts.height + 8 + ts.width + 2, height: max(ts.height, 16) + 4))
    }

    override func mouseUp(with event: NSEvent) {
        if bounds.contains(convert(event.locationInWindow, from: nil)) {
            isOn = !isOn
            onChange?(isOn)
        }
    }
    override func mouseDown(with event: NSEvent) { }

    override func draw(_ dirtyRect: NSRect) {
        let t = Theme.shared
        let f = t.font(-1)
        let side = textSize(title, f).height - 2
        let box = NSRect(x: 1, y: bounds.midY - side / 2, width: side, height: side)
        let p = NSBezierPath(roundedRect: box, xRadius: 3, yRadius: 3)
        if isOn {
            t.accent.setFill()
            p.fill()
            let c = NSBezierPath()
            c.move(to: NSPoint(x: box.minX + side * 0.24, y: box.minY + side * 0.52))
            c.line(to: NSPoint(x: box.minX + side * 0.43, y: box.minY + side * 0.72))
            c.line(to: NSPoint(x: box.minX + side * 0.78, y: box.minY + side * 0.3))
            c.lineWidth = 1.8
            c.lineCapStyle = .roundLineCapStyle
            c.lineJoinStyle = .roundLineJoinStyle
            (t.accent.luminance > 0.6 ? NSColor.black : NSColor.white).setStroke()
            c.stroke()
        } else {
            t.border.setStroke()
            p.lineWidth = 1.2
            p.stroke()
        }
        drawText(title, in: NSRect(x: box.maxX + 7, y: 0, width: bounds.width - box.maxX - 7, height: bounds.height),
                 font: f, color: t.text, align: .left)
    }
}

// MARK: - Edge panels

/// One of the four bars/panels that slide in from a window edge (top bar,
/// camera settings on the left, filmstrip on the right, controls at the
/// bottom). Reports pointer enter/leave to the window controller.
final class EdgePanel: ColorView {
    let name: String
    var onHover: ((Bool) -> Void)?
    private var tracking: NSTrackingArea?

    init(name: String, edges: [NSRectEdge]) {
        self.name = name
        super.init(frame: .zero)
        borderEdges = edges
        wantsLayer = true
        fill = { Theme.shared.panel.withAlphaComponent(0.96) }
    }
    required init?(coder: NSCoder) { fatalError("not used") }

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
    // clicks on the panel background must not fall through to the photo
    override func mouseDown(with event: NSEvent) { }
}

/// The little grab handle that peeks out where a hidden panel will appear.
final class EdgeHandle: FlippedView {
    override func hitTest(_ point: NSPoint) -> NSView? { return nil }
    override func draw(_ dirtyRect: NSRect) {
        Theme.shared.text.withAlphaComponent(0.28).setFill()
        let r = bounds
        NSBezierPath(roundedRect: r, xRadius: min(r.width, r.height) / 2, yRadius: min(r.width, r.height) / 2).fill()
    }
}

/// A rounded translucent box (HUD readouts, live view bar, badges).
final class PillBox: FlippedView {
    var fill = NSColor.black.withAlphaComponent(0.6)
    var stroke: NSColor?
    var radius: CGFloat = 8
    override func draw(_ dirtyRect: NSRect) {
        let p = NSBezierPath(roundedRect: bounds.insetBy(dx: 0.5, dy: 0.5), xRadius: radius, yRadius: radius)
        fill.setFill()
        p.fill()
        if let s = stroke {
            s.setStroke()
            p.lineWidth = 1
            p.stroke()
        }
    }
}

/// A coloured status dot (camera connection).
final class StatusDot: FlippedView {
    var color: NSColor = Theme.shared.error { didSet { needsDisplay = true } }
    override func draw(_ dirtyRect: NSRect) {
        color.setFill()
        let s = min(bounds.width, bounds.height)
        NSBezierPath(ovalIn: NSRect(x: bounds.midX - s / 2, y: bounds.midY - s / 2, width: s, height: s)).fill()
    }
}
