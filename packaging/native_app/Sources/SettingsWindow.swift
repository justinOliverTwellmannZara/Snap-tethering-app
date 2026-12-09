// Settings (Cmd-,): tabs GENERAL, APPEARANCE (colour palette, accent, font,
// type size, toolbar labels), WIRELESS, TIMELAPSE, KEYS (SettingsTabs.swift).
// Changes apply at once and are remembered. The window itself is drawn in
// the theme it is editing.

import AppKit

final class SettingsWindowController: NSObject, NSWindowDelegate {
    let window: NSWindow
    private let content = ColorView()
    private let appearanceView = FlippedView()          // the APPEARANCE tab (5.0 settings)
    private let general = GeneralSettingsTab()
    private let wireless = WirelessSettingsTab()
    private let timelapse = TimeLapseSettingsTab()
    private let keys = KeysSettingsTab()
    private let scroll = NSScrollView()
    private let tabBar = ThemedSegmented(label: nil, items: [
        ThemedSegmented.Item(key: "general", title: "GENERAL", tip: "Saving, shooting, quitting, log"),
        ThemedSegmented.Item(key: "appearance", title: "APPEARANCE", tip: "Colours, type, toolbar"),
        ThemedSegmented.Item(key: "wireless", title: "WIRELESS", tip: "The wireless device"),
        ThemedSegmented.Item(key: "timelapse", title: "TIMELAPSE", tip: "TimeLapse defaults"),
        ThemedSegmented.Item(key: "keys", title: "KEYS", tip: "Keyboard keys"),
    ])
    private var tab = Prefs.str("settings.tab") ?? "general"
    private let W: CGFloat = 660
    private var labels: [NSTextField] = []
    private var sectionLabels: [NSTextField] = []
    private let presetPopup = NSPopUpButton(frame: .zero, pullsDown: false)
    private var wells: [(String, NSColorWell)] = []
    private let fontPopup = NSPopUpButton(frame: .zero, pullsDown: false)
    private let sizeSlider = NSSlider(value: 12, minValue: Double(Theme.minFontSize), maxValue: Double(Theme.maxFontSize),
                                      target: nil, action: nil)
    private let sizeValue = NSTextField.themedLabel("12 pt", dim: false)
    private let labelsCheck = ThemedCheck("Show labels under toolbar icons", on: true)
    private let resetBtn = ThemedButton("Reset to Defaults", icon: .refresh, style: .mini)
    private let doneBtn = ThemedButton("Done", style: .mini)
    private let preview = SettingsPreview()

    private let colorKeys: [(String, String)] = [
        ("background", "Background"), ("panel", "Bars and panels"), ("text", "Text"),
        ("dimText", "Secondary text"), ("accent", "Accent (highlights)"), ("border", "Lines and borders"),
        ("stage", "Behind the photo"),
    ]

    override init() {
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 660, height: 700),
                          styleMask: [.titled, .closable, .resizable], backing: .buffered, defer: false)
        super.init()
        window.title = "Snap Settings"
        window.isReleasedWhenClosed = false
        window.delegate = self
        content.fill = { Theme.shared.bg }
        window.contentView = content
        window.minSize = NSSize(width: 660, height: 420)
        window.maxSize = NSSize(width: 660, height: 4000)
        scroll.drawsBackground = false
        scroll.hasVerticalScroller = true
        scroll.autohidesScrollers = true
        scroll.borderType = .noBorder
        content.addSubview(scroll)
        content.addSubview(tabBar)
        tabBar.onSelect = { [weak self] k in self?.selectTab(k) }
        build()
        refresh()
        NotificationCenter.default.addObserver(self, selector: #selector(themeChanged(_:)), name: Theme.changed, object: nil)
        window.center()
    }

    func show() {
        refresh()
        selectTab(tab)
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        window.makeFirstResponder(nil)          // no box focused (and left unfilled) on opening
    }

    func selectTab(_ k: String) {
        if tab == "keys" && k != "keys" { keys.disappear() }
        tab = ["general", "appearance", "wireless", "timelapse", "keys"].contains(k) ? k : "general"
        Prefs.set("settings.tab", tab)
        window.makeFirstResponder(nil)
        tabBar.selected = tab
        let v: NSView
        switch tab {
        case "appearance": v = appearanceView
        case "wireless": wireless.appear(); v = wireless
        case "timelapse": timelapse.appear(); v = timelapse
        case "keys": keys.appear(); v = keys
        default: general.appear(); v = general
        }
        scroll.documentView = v
        relayoutTabs()
        scroll.contentView.scroll(to: .zero)
    }

    func windowDidResize(_ notification: Notification) { relayoutTabs() }

    private func relayoutTabs() {
        let b = content.bounds
        tabBar.sizeToFit()
        tabBar.setFrameOrigin(NSPoint(x: (b.width - tabBar.frame.width) / 2, y: 12))
        let top = tabBar.frame.maxY + 10
        scroll.frame = NSRect(x: 0, y: top, width: b.width, height: max(40, b.height - top))
        let w = scroll.contentSize.width
        for t in [general, wireless, timelapse, keys] as [NSView] { t.setFrameSize(NSSize(width: w, height: t.frame.height)) }
        general.relayout(); wireless.relayout(); timelapse.relayout(); keys.relayout()
        layout()
    }

    @objc private func themeChanged(_ n: Notification) { refresh() }

    private func section(_ title: String) -> NSTextField {
        let l = NSTextField.themedLabel(title.uppercased(), dim: true, delta: -1.5, bold: true)
        sectionLabels.append(l)
        appearanceView.addSubview(l)
        return l
    }

    private func label(_ title: String) -> NSTextField {
        let l = NSTextField.themedLabel(title, dim: false)
        labels.append(l)
        appearanceView.addSubview(l)
        return l
    }

    private func build() {
        _ = section("Colours")
        _ = label("Palette")
        for p in Palette.presets { presetPopup.addItem(withTitle: p.name) }
        presetPopup.addItem(withTitle: "Custom")
        presetPopup.target = self
        presetPopup.action = #selector(presetChosen(_:))
        appearanceView.addSubview(presetPopup)
        for (key, title) in colorKeys {
            _ = label(title)
            let w = NSColorWell(frame: NSRect(x: 0, y: 0, width: 54, height: 24))
            w.target = self
            w.action = #selector(colorChanged(_:))
            w.identifier = NSUserInterfaceItemIdentifier(rawValue: key)
            appearanceView.addSubview(w)
            wells.append((key, w))
        }
        _ = section("Text")
        _ = label("Font")
        fontPopup.addItem(withTitle: "System font")
        fontPopup.menu?.addItem(NSMenuItem.separator())
        for fam in NSFontManager.shared.availableFontFamilies.sorted() {
            if fam.hasPrefix(".") { continue }
            fontPopup.addItem(withTitle: fam)
        }
        fontPopup.target = self
        fontPopup.action = #selector(fontChosen(_:))
        appearanceView.addSubview(fontPopup)
        _ = label("Type size")
        sizeSlider.target = self
        sizeSlider.action = #selector(sizeChanged(_:))
        sizeSlider.numberOfTickMarks = Int(Theme.maxFontSize - Theme.minFontSize) + 1
        sizeSlider.allowsTickMarkValuesOnly = true
        appearanceView.addSubview(sizeSlider)
        appearanceView.addSubview(sizeValue)
        _ = section("Toolbar")
        labelsCheck.onChange = { on in Theme.shared.setToolbarLabels(on) }
        appearanceView.addSubview(labelsCheck)
        _ = section("Preview")
        appearanceView.addSubview(preview)
        resetBtn.onClick = { Theme.shared.resetToDefaults() }
        doneBtn.onClick = { [weak self] in self?.window.performClose(nil) }
        doneBtn.isOn = true
        appearanceView.addSubview(resetBtn)
        appearanceView.addSubview(doneBtn)
    }

    private func refresh() {
        let t = Theme.shared
        window.appearance = t.appearance
        for l in labels { l.font = t.font(-0.5); l.textColor = t.text }
        for l in sectionLabels { l.font = t.font(-1.5, bold: true); l.textColor = t.dim }
        for p in [presetPopup, fontPopup] { p.font = t.font(-0.5); p.appearance = t.appearance }
        if let i = Palette.presets.index(where: { $0.name == t.presetName }) { presetPopup.selectItem(at: i) }
        else { presetPopup.selectItem(withTitle: "Custom") }
        for (k, w) in wells { w.color = t.color(k) }
        if t.fontFamily.isEmpty { fontPopup.selectItem(at: 0) } else { fontPopup.selectItem(withTitle: t.fontFamily) }
        sizeSlider.doubleValue = Double(t.fontSize)
        sizeValue.stringValue = "\(Int(t.fontSize)) pt"
        sizeValue.font = t.font(-0.5)
        sizeValue.textColor = t.text
        labelsCheck.isOn = t.toolbarLabels
        labelsCheck.sizeToFit()
        resetBtn.sizeToFit()
        doneBtn.sizeToFit()
        content.needsDisplay = true
        preview.needsDisplay = true
        scroll.appearance = t.appearance
        tabBar.sizeToFit()
        tabBar.needsDisplay = true
        general.applyTheme(); wireless.applyTheme(); timelapse.applyTheme(); keys.applyTheme()
        relayoutTabs()
    }

    private func layout() {
        let W: CGFloat = max(560, scroll.contentSize.width)
        let rowH = max(26, textSize("Ag", Theme.shared.font(-0.5)).height + 10)
        var y: CGFloat = 20
        var li = 0, si = 0
        func sectionRow() {
            let l = sectionLabels[si]; si += 1
            l.sizeToFit()
            l.frame = NSRect(x: 24, y: y, width: W - 48, height: l.frame.height)
            y += l.frame.height + 8
        }
        func labelRow(_ control: NSView, width: CGFloat, extra: NSTextField? = nil) {
            let l = labels[li]; li += 1
            l.sizeToFit()
            l.frame = NSRect(x: 36, y: y + (rowH - l.frame.height) / 2, width: 200, height: l.frame.height)
            control.frame = NSRect(x: 250, y: y + (rowH - min(rowH, control.frame.height > 0 ? control.frame.height : 24)) / 2,
                                   width: width, height: min(rowH, 26))
            if let e = extra {
                e.sizeToFit()
                e.frame = NSRect(x: 250 + width + 12, y: y + (rowH - e.frame.height) / 2, width: 60, height: e.frame.height)
            }
            y += rowH + 4
        }
        sectionRow()
        labelRow(presetPopup, width: 260)
        for (_, w) in wells { labelRow(w, width: 54) }
        y += 10
        sectionRow()
        labelRow(fontPopup, width: 260)
        labelRow(sizeSlider, width: 200, extra: sizeValue)
        y += 10
        sectionRow()
        labelsCheck.setFrameOrigin(NSPoint(x: 36, y: y))
        y += labelsCheck.frame.height + 14
        sectionRow()
        preview.frame = NSRect(x: 24, y: y, width: W - 48, height: 96)
        y += 96 + 20
        resetBtn.setFrameOrigin(NSPoint(x: 24, y: y))
        doneBtn.setFrameSize(NSSize(width: max(80, doneBtn.frame.width + 20), height: resetBtn.frame.height))
        doneBtn.setFrameOrigin(NSPoint(x: W - 24 - doneBtn.frame.width, y: y))
        y += resetBtn.frame.height + 20
        appearanceView.frame = NSRect(x: 0, y: 0, width: W, height: y)
    }

    // MARK: actions

    @objc private func presetChosen(_ sender: NSPopUpButton) {
        let i = sender.indexOfSelectedItem
        if i >= 0 && i < Palette.presets.count { Theme.shared.apply(preset: Palette.presets[i]) }
    }

    @objc private func colorChanged(_ sender: NSColorWell) {
        guard let key = sender.identifier?.rawValue else { return }
        Theme.shared.setColor(key, sender.color)
    }

    @objc private func fontChosen(_ sender: NSPopUpButton) {
        let i = sender.indexOfSelectedItem
        Theme.shared.setFontFamily(i <= 0 ? "" : (sender.titleOfSelectedItem ?? ""))
    }

    @objc private func sizeChanged(_ sender: NSSlider) {
        let v = CGFloat(sender.doubleValue.rounded())
        if v != Theme.shared.fontSize { Theme.shared.setFontSize(v) }
    }

    func windowWillClose(_ notification: Notification) {
        keys.disappear()
        if NSColorPanel.sharedColorPanelExists { NSColorPanel.shared.close() }
    }
}

/// A small sample of the shooting window in the current theme.
final class SettingsPreview: FlippedView {
    override func draw(_ dirtyRect: NSRect) {
        let t = Theme.shared
        let outer = NSBezierPath(roundedRect: bounds.insetBy(dx: 0.5, dy: 0.5), xRadius: 6, yRadius: 6)
        t.stage.setFill()
        outer.fill()
        // a "photo"
        let photo = NSRect(x: 14, y: 12, width: 110, height: 72)
        NSColor(white: 0.45, alpha: 1).setFill()
        NSBezierPath(rect: photo).fill()
        t.afBox.setStroke()
        let af = NSBezierPath(rect: NSRect(x: photo.midX - 8, y: photo.midY - 8, width: 16, height: 16))
        af.lineWidth = 2
        af.stroke()
        // a bar with text and buttons
        let bar = NSRect(x: 140, y: 12, width: bounds.width - 154, height: 72)
        let bp = NSBezierPath(roundedRect: bar, xRadius: 5, yRadius: 5)
        t.panel.setFill()
        bp.fill()
        t.border.setStroke()
        bp.lineWidth = 1
        bp.stroke()
        drawText("Ready · NIKON D810", in: NSRect(x: bar.minX + 12, y: bar.minY + 6, width: bar.width - 24, height: 22),
                 font: t.font(-0.5), color: t.text, align: .left)
        drawText("Session folder · timing", in: NSRect(x: bar.minX + 12, y: bar.minY + 26, width: bar.width - 24, height: 18),
                 font: t.font(-1.5), color: t.dim, align: .left)
        let iconSide: CGFloat = 18
        var x = bar.minX + 12
        for (ic, on) in [(Icon.liveView, false), (Icon.focus, true), (Icon.raw, false)] {
            let r = NSRect(x: x, y: bar.maxY - iconSide - 8, width: iconSide, height: iconSide)
            Icons.draw(ic, in: r, color: on ? t.accent : t.dim)
            x += iconSide + 14
        }
        for n in 1...4 {
            Icons.draw(.starFilled, in: NSRect(x: x + CGFloat(n - 1) * 15, y: bar.maxY - 22, width: 13, height: 13),
                       color: n <= 3 ? t.star : t.border)
        }
        t.border.setStroke()
        outer.lineWidth = 1
        outer.stroke()
    }
}
