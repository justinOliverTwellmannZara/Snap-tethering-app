// The small readout at the top left (connection dot, messages, transfer
// warnings, errors, zoom level, RAW/JPEG), and the in-window dialogs
// (yes/no questions and "Quitting…"), all in the app's theme.

import AppKit

final class HudView: FlippedView {
    struct Part {
        var text: String
        var color: NSColor
        var tag: NSColor?        // drawn as a small badge with this border colour
    }
    var dotColor: NSColor = Theme.shared.error { didSet { needsDisplay = true } }
    var parts: [Part] = [] { didSet { needsDisplay = true } }
    var maxWidth: CGFloat = 600

    override func hitTest(_ point: NSPoint) -> NSView? {
        // only the box itself takes the pointer (for its tooltip); it never blocks clicks
        return nil
    }

    func preferredSize() -> NSSize {
        let f = Theme.shared.font(-0.5)
        let h = textSize("Ag", f).height + 12
        var w: CGFloat = 10 + 10 + 10
        for p in parts where !p.text.isEmpty { w += textSize(p.text, p.tag != nil ? Theme.shared.font(-2, bold: true) : f).width + (p.tag != nil ? 12 : 0) + 10 }
        return NSSize(width: min(maxWidth, w), height: h)
    }

    override func draw(_ dirtyRect: NSRect) {
        let t = Theme.shared
        let box = NSBezierPath(roundedRect: bounds.insetBy(dx: 0.5, dy: 0.5), xRadius: bounds.height / 2, yRadius: bounds.height / 2)
        NSColor.black.withAlphaComponent(0.55).setFill()
        box.fill()
        let dot: CGFloat = 9
        dotColor.setFill()
        NSBezierPath(ovalIn: NSRect(x: 11, y: bounds.midY - dot / 2, width: dot, height: dot)).fill()
        var x: CGFloat = 11 + dot + 9
        let f = t.font(-0.5)
        NSGraphicsContext.saveGraphicsState()
        NSBezierPath(rect: NSRect(x: 0, y: 0, width: bounds.width - 10, height: bounds.height)).addClip()
        for p in parts where !p.text.isEmpty {
            let remaining = bounds.width - 10 - x
            if remaining < 24 { break }
            if let tag = p.tag {
                let tf = t.font(-2, bold: true)
                let tw = min(remaining, textSize(p.text, tf).width + 12)
                let th = textSize("Ag", tf).height + 4
                let r = NSRect(x: x, y: bounds.midY - th / 2, width: tw, height: th)
                let bp = NSBezierPath(roundedRect: r.insetBy(dx: 0.5, dy: 0.5), xRadius: 4, yRadius: 4)
                tag.setStroke()
                bp.lineWidth = 1
                bp.stroke()
                drawText(p.text, in: r.insetBy(dx: 5, dy: 0), font: tf, color: p.color)
                x += tw + 10
            } else {
                let tw = min(remaining, textSize(p.text, f).width + 2)
                drawText(p.text, in: NSRect(x: x, y: 0, width: tw, height: bounds.height), font: f, color: p.color, align: .left)
                x += tw + 10
            }
        }
        NSGraphicsContext.restoreGraphicsState()
    }
}

/// A dimmed full-window layer with a card in the middle (dialogs).
class ModalLayer: FlippedView {
    let card = PillBox()
    override init(frame: NSRect) {
        super.init(frame: frame)
        wantsLayer = true
        card.radius = 10
        addSubview(card)
    }
    required init?(coder: NSCoder) { fatalError("not used") }
    override func draw(_ dirtyRect: NSRect) {
        NSColor.black.withAlphaComponent(0.5).setFill()
        NSBezierPath(rect: bounds).fill()
    }
    // swallow clicks behind the card
    override func mouseDown(with event: NSEvent) { }
    override func mouseUp(with event: NSEvent) { }
    override func scrollWheel(with event: NSEvent) { }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { return true }
    override func resetCursorRects() { addCursorRect(bounds, cursor: NSCursor.arrow) }

    func styleCard() {
        card.fill = Theme.shared.panel
        card.stroke = Theme.shared.border
        card.needsDisplay = true
    }
}

final class ConfirmView: ModalLayer {
    let titleLabel = NSTextField.themedLabel("", dim: false, delta: 2, bold: true)
    let textLabel = NSTextField.themedLabel("", dim: true)
    let okBtn = ThemedButton("OK", style: .mini)
    let cancelBtn = ThemedButton("Cancel", style: .mini)
    private var done: ((Bool) -> Void)?
    var isOpen: Bool { return !isHidden }

    override init(frame: NSRect) {
        super.init(frame: frame)
        textLabel.lineBreakMode = .byWordWrapping
        textLabel.usesSingleLineMode = false
        textLabel.cell?.truncatesLastVisibleLine = false
        for v in [titleLabel, textLabel, cancelBtn, okBtn] as [NSView] { card.addSubview(v) }
        okBtn.isOn = true
        okBtn.onClick = { [weak self] in self?.finish(true) }
        cancelBtn.onClick = { [weak self] in self?.finish(false) }
        isHidden = true
    }
    required init?(coder: NSCoder) { fatalError("not used") }

    func ask(title: String, text: String, ok: String, _ completion: @escaping (Bool) -> Void) {
        titleLabel.stringValue = title
        textLabel.stringValue = text
        okBtn.title = ok
        done = completion
        restyle()
        isHidden = false
        layoutCard()
    }

    func finish(_ answer: Bool) {
        guard !isHidden else { return }
        isHidden = true
        let d = done
        done = nil
        d?(answer)
    }

    func restyle() {
        let t = Theme.shared
        styleCard()
        titleLabel.font = t.font(2, bold: true)
        titleLabel.textColor = t.text
        textLabel.font = t.font()
        textLabel.textColor = t.dim
        okBtn.sizeToFit()
        cancelBtn.sizeToFit()
        for b in [okBtn, cancelBtn] {
            b.setFrameSize(NSSize(width: max(90, b.frame.width + 16), height: b.frame.height + 8))
        }
    }

    override func setFrameSize(_ newSize: NSSize) {
        super.setFrameSize(newSize)
        layoutCard()
    }

    func layoutCard() {
        let w = min(460, bounds.width - 40)
        let inner = w - 48
        titleLabel.sizeToFit()
        let th = titleLabel.frame.height
        let bh = (textLabel.stringValue as NSString).boundingRect(
            with: NSSize(width: inner, height: 1000), options: [.usesLineFragmentOrigin],
            attributes: [NSAttributedStringKey.font: textLabel.font ?? Theme.shared.font()]).height
        let h = 24 + th + 10 + ceil(bh) + 22 + okBtn.frame.height + 20
        card.frame = NSRect(x: (bounds.width - w) / 2, y: max(20, (bounds.height - h) / 2 - 30), width: w, height: h)
        titleLabel.frame = NSRect(x: 24, y: 24, width: inner, height: th)
        textLabel.frame = NSRect(x: 24, y: 24 + th + 10, width: inner, height: ceil(bh) + 4)
        let by = h - 20 - okBtn.frame.height
        okBtn.setFrameOrigin(NSPoint(x: w - 24 - okBtn.frame.width, y: by))
        cancelBtn.setFrameOrigin(NSPoint(x: okBtn.frame.minX - 10 - cancelBtn.frame.width, y: by))
    }
}

final class QuitView: ModalLayer {
    let titleLabel = NSTextField.themedLabel("Quitting Snap", dim: false, delta: 2, bold: true)
    let textLabel = NSTextField.themedLabel("", dim: true)
    let spinner = NSProgressIndicator()

    override init(frame: NSRect) {
        super.init(frame: frame)
        textLabel.lineBreakMode = .byWordWrapping
        textLabel.usesSingleLineMode = false
        textLabel.cell?.truncatesLastVisibleLine = false
        spinner.style = .spinning
        spinner.controlSize = .small
        spinner.isDisplayedWhenStopped = false
        for v in [spinner, titleLabel, textLabel] as [NSView] { card.addSubview(v) }
        isHidden = true
    }
    required init?(coder: NSCoder) { fatalError("not used") }

    func show(_ text: String) {
        let t = Theme.shared
        styleCard()
        titleLabel.font = t.font(2, bold: true)
        titleLabel.textColor = t.text
        textLabel.font = t.font()
        textLabel.textColor = t.dim
        spinner.appearance = t.appearance
        textLabel.stringValue = text
        isHidden = false
        spinner.startAnimation(nil)
        layoutCard()
    }

    override func setFrameSize(_ newSize: NSSize) {
        super.setFrameSize(newSize)
        layoutCard()
    }

    func layoutCard() {
        let w = min(460, bounds.width - 40)
        let inner = w - 48
        titleLabel.sizeToFit()
        let th = titleLabel.frame.height
        let bh = (textLabel.stringValue as NSString).boundingRect(
            with: NSSize(width: inner, height: 1000), options: [.usesLineFragmentOrigin],
            attributes: [NSAttributedStringKey.font: textLabel.font ?? Theme.shared.font()]).height
        let h = 24 + th + 10 + ceil(bh) + 26
        card.frame = NSRect(x: (bounds.width - w) / 2, y: max(20, (bounds.height - h) / 2 - 30), width: w, height: h)
        spinner.frame = NSRect(x: 24, y: 24 + (th - 16) / 2, width: 16, height: 16)
        titleLabel.frame = NSRect(x: 48, y: 24, width: inner - 24, height: th)
        textLabel.frame = NSRect(x: 24, y: 24 + th + 10, width: inner, height: ceil(bh) + 4)
    }
}

// MARK: - battery / card warnings

/// A small badge in the corner of the photo that fades in and out, outlined
/// in red: low camera battery, card nearly full. Hidden when all is well.
final class WarningBadges: FlippedView {
    struct Item {
        let icon: Icon
        let text: String
        let level: CGFloat?        // battery fill 0...1
    }
    var items: [Item] = [] {
        didSet {
            isHidden = items.isEmpty
            setFrameSize(preferredSize())
            needsDisplay = true
            if items.isEmpty { pulse?.invalidate(); pulse = nil; alphaValue = 1 } else { startPulse() }
        }
    }
    private var pulse: Timer?
    private var t0 = uptime()

    override init(frame: NSRect) {
        super.init(frame: frame)
        wantsLayer = true
        isHidden = true
    }
    required init?(coder: NSCoder) { fatalError("not used") }
    override func hitTest(_ point: NSPoint) -> NSView? { return bounds.contains(point) ? self : nil }
    override func mouseDown(with event: NSEvent) { }

    private func startPulse() {
        if pulse != nil { return }
        t0 = uptime()
        pulse = Timer.scheduledTimer(withTimeInterval: 1.0 / 20, repeats: true) { [weak self] _ in
            guard let me = self, !me.isHidden else { return }
            let ph = (uptime() - me.t0) * 2 * Double.pi / 1.8         // one fade every 1.8 s
            me.alphaValue = CGFloat(0.3 + 0.7 * (0.5 + 0.5 * cos(ph)))
        }
    }

    private var font: NSFont { return Theme.shared.font(-1, bold: true) }

    func preferredSize() -> NSSize {
        let h = max(26, textSize("Ag", font).height + 10)
        var w: CGFloat = 6
        for it in items { w += h * 0.9 + 4 + textSize(it.text, font).width + 12 }
        return NSSize(width: w, height: h)
    }

    override func draw(_ dirtyRect: NSRect) {
        let t = Theme.shared
        let h = bounds.height
        var x: CGFloat = 0
        for it in items {
            let tw = textSize(it.text, font).width
            let w = h * 0.9 + 4 + tw + 12
            let r = NSRect(x: x, y: 0, width: w, height: h).insetBy(dx: 1, dy: 1)
            let p = NSBezierPath(roundedRect: r, xRadius: 6, yRadius: 6)
            NSColor.black.withAlphaComponent(0.6).setFill()
            p.fill()
            t.error.setStroke()
            p.lineWidth = 1.5
            p.stroke()
            let ir = NSRect(x: r.minX + 5, y: r.midY - h * 0.38, width: h * 0.76, height: h * 0.76)
            Icons.draw(it.icon, in: ir, color: t.error)
            if let lv = it.level {
                // battery charge inside the outline
                let s = ir.width / 24
                let inner = NSRect(x: ir.minX + 4 * s, y: ir.minY + 8.5 * s, width: 14 * s * clamp(lv, 0.04, 1), height: 7 * s)
                t.error.setFill()
                NSBezierPath(rect: inner).fill()
            }
            drawText(it.text, in: NSRect(x: ir.maxX + 4, y: 0, width: tw + 4, height: h), font: font, color: t.error, align: .left)
            x += w + 6
        }
    }
}
