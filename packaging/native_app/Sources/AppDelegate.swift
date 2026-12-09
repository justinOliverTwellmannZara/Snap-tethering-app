// CameraTether as a normal Mac app: Dock icon, menus, Cmd-Q, reopen from the
// Dock, keeps the Mac awake while tethering, and quits cleanly (the engine
// closes the camera and copies queued RAWs first).

import AppKit

final class AppDelegate: NSObject, NSApplicationDelegate {
    let service = ServiceManager()
    var shooting: ShootingController?
    var settingsWindow: SettingsWindowController?
    private var quittingApp = false
    private var activity: NSObjectProtocol?

    // MARK: launch

    func applicationDidFinishLaunching(_ notification: Notification) {
        buildMenu()
        if localPortOpen(ServiceConnection.httpPort) && !service.handleLeftoverService(alert: alert) {
            quittingApp = true
            NSApp.terminate(nil)
            return
        }
        // keep the Mac awake while tethering (shooting from the camera body
        // isn't "user activity" as far as macOS is concerned)
        activity = ProcessInfo.processInfo.beginActivity(
            options: [.userInitiated, .idleSystemSleepDisabled, .suddenTerminationDisabled, .automaticTerminationDisabled],
            reason: "Tethered shooting")

        service.onExit = { [weak self] code, signalled in self?.serviceExited(code, signalled) }
        if !service.start() {
            _ = alert("Snap could not start", "The camera service could not be launched.", "Quit", nil, true)
            quittingApp = true
            NSApp.terminate(nil)
            return
        }
        let s = ShootingController()
        s.onQuitRequested = { NSApp.terminate(nil) }
        s.onShowSettings = { [weak self] in self?.showSettings(nil) }
        shooting = s
        s.updateVersionText()
        s.showWindow()
        // Build check (screenshots on the build Mac): SNAP_SHOW=settings:<tab> or wireless.
        if let show = ProcessInfo.processInfo.environment["SNAP_SHOW"] {
            DispatchQueue.main.asyncAfter(deadline: .now() + 4) { [weak self] in
                if show == "wireless" { s.setWirelessMode(true) }
                if show.hasPrefix("settings:") {
                    self?.showSettings(nil)
                    self?.settingsWindow?.selectTab(String(show.dropFirst("settings:".count)))
                }
            }
        }
        s.startConnection()
        NSApp.activate(ignoringOtherApps: true)
    }

    // MARK: quit

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        if !service.isRunning { return .terminateNow }
        if quittingApp { return .terminateCancel }          // already on the way out
        quittingApp = true
        shooting?.nativeQuitting()
        // QUIT in the window already told the engine to stop: don't interrupt its RAW copies
        let alreadyStopping = shooting?.engineQuitRequested ?? false
        service.requestStop(sendInterrupt: !alreadyStopping)
        return .terminateLater
    }

    func applicationWillTerminate(_ notification: Notification) {
        shooting?.saveWindowFrame()
    }

    private func serviceExited(_ code: Int32, _ signalled: Bool) {
        if quittingApp {
            NSApp.reply(toApplicationShouldTerminate: true)
            return
        }
        if code == 0 && !signalled {
            // QUIT pressed in the window: the engine has closed the camera and copied the RAWs -- just go
            service.log("service finished (QUIT pressed in the window)")
            quittingApp = true
            NSApp.terminate(nil)
            return
        }
        let tail = service.readLogTail()
        quittingApp = true
        let shown: Int
        if code == 3 && !signalled {
            shown = alert("Camera library not found",
                          "Snap needs the Python and camera library (gphoto2) and couldn't find them on this Mac.\n\nDetails from the log:\n\(tail)",
                          "Quit", "Show Full Log", true)
        } else {
            let c = signalled ? Int(128 + code) : Int(code)
            shown = alert("Snap stopped unexpectedly",
                          "The camera service exited (code \(c)). RAW files that had not been copied yet are still on the camera's card.\n\nEnd of the log:\n\(tail)",
                          "Quit", "Show Full Log", true)
        }
        if shown == 1 { service.showLog() }
        NSApp.terminate(nil)
    }

    // MARK: Dock

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        openShootingWindow(nil)
        return false
    }

    func applicationDockMenu(_ sender: NSApplication) -> NSMenu? {
        let m = NSMenu()
        let i = NSMenuItem(title: "Open Shooting Window", action: #selector(openShootingWindow(_:)), keyEquivalent: "")
        i.target = self
        m.addItem(i)
        return m
    }

    // MARK: menu actions

    @objc func openShootingWindow(_ sender: Any?) {
        guard service.isRunning, !quittingApp, let s = shooting else { return }
        s.showWindow()
        NSApp.activate(ignoringOtherApps: true)
    }

    @objc func openInBrowser(_ sender: Any?) {
        guard service.isRunning, !quittingApp, let u = URL(string: ServiceConnection.httpBase) else { return }
        NSWorkspace.shared.open(u)
    }

    @objc func showLog(_ sender: Any?) { service.showLog() }

    @objc func reconnectWindow(_ sender: Any?) { shooting?.reconnect() }

    @objc func toggleFullScreenWindow(_ sender: Any?) { shooting?.toggleFullscreen() }

    @objc func chooseOverlay(_ sender: Any?) { shooting?.chooseOverlay() }
    @objc func removeOverlay(_ sender: Any?) { shooting?.removeOverlay() }
    @objc func toggleOverlay(_ sender: Any?) {
        guard let s = shooting else { return }
        if s.overlayImage == nil { s.chooseOverlay() } else { s.setOverlayOn(!s.overlayOn) }
    }
    @objc func overlayOpacity(_ sender: NSMenuItem) { shooting?.setOverlayOpacity(Double(sender.tag) / 100) }

    @objc func toggleReference(_ sender: Any?) { if let s = shooting { s.setReferenceOn(!s.referenceOn) } }
    @objc func pinReference(_ sender: Any?) { shooting?.pinCurrentAsReference() }
    @objc func chooseReference(_ sender: Any?) { shooting?.chooseReference() }
    @objc func swapReference(_ sender: Any?) { shooting?.swapReferenceSide() }
    @objc func bracketSettings(_ sender: Any?) { shooting?.showBracketPanel(true) }
    @objc func toggleBracket(_ sender: Any?) { if let s = shooting { s.setBracketArmed(!s.bracketArmed) } }
    @objc func toggleTimeLapse(_ sender: Any?) { if let s = shooting { s.setTimeLapseMode(!s.tlOn) } }
    @objc func timeLapseReview(_ sender: Any?) { shooting?.openTimeLapseReview() }
    @objc func toggleWireless(_ sender: Any?) { if let s = shooting { s.setWirelessMode(!s.wlOn) } }
    @objc func toggleWirelessPin(_ sender: Any?) { if let s = shooting { s.setWirelessPinned(!s.wlPinned) } }
    func openWirelessSettings() {
        showSettings(nil)
        settingsWindow?.selectTab("wireless")
    }

    @objc func showSettings(_ sender: Any?) {
        if settingsWindow == nil { settingsWindow = SettingsWindowController() }
        settingsWindow?.show()
    }

    // MARK: alerts (0 = first button, 1 = second)

    func alert(_ title: String, _ text: String, _ b1: String, _ b2: String?, _ critical: Bool) -> Int {
        let a = NSAlert()
        a.messageText = title
        a.informativeText = text
        if critical { a.alertStyle = .critical }
        a.addButton(withTitle: b1)
        if let b2 = b2 { a.addButton(withTitle: b2) }
        NSApp.activate(ignoringOtherApps: true)
        let r = a.runModal()
        return r == NSApplication.ModalResponse.alertSecondButtonReturn ? 1 : 0
    }

    // MARK: menu bar

    private func item(_ menu: NSMenu, _ title: String, _ action: Selector?, _ key: String,
                      target: AnyObject? = nil, mods: NSEvent.ModifierFlags = [.command]) {
        let i = NSMenuItem(title: title, action: action, keyEquivalent: key)
        i.keyEquivalentModifierMask = mods
        if let t = target { i.target = t }
        menu.addItem(i)
    }

    private func buildMenu() {
        let bar = NSMenu()

        let appItem = NSMenuItem()
        bar.addItem(appItem)
        let app = NSMenu(title: "Snap")
        item(app, "About Snap", #selector(NSApplication.orderFrontStandardAboutPanel(_:)), "")
        app.addItem(NSMenuItem.separator())
        item(app, "Settings…", #selector(showSettings(_:)), ",", target: self)
        app.addItem(NSMenuItem.separator())
        item(app, "Open Shooting Window", #selector(openShootingWindow(_:)), "o", target: self)
        item(app, "Open in Browser Instead", #selector(openInBrowser(_:)), "b", target: self)
        item(app, "Show Log", #selector(showLog(_:)), "l", target: self)
        app.addItem(NSMenuItem.separator())
        item(app, "Hide Snap", #selector(NSApplication.hide(_:)), "h")
        item(app, "Hide Others", #selector(NSApplication.hideOtherApplications(_:)), "h", mods: [.command, .option])
        item(app, "Show All", #selector(NSApplication.unhideAllApplications(_:)), "")
        app.addItem(NSMenuItem.separator())
        item(app, "Quit Snap", #selector(NSApplication.terminate(_:)), "q")
        appItem.submenu = app

        // Edit: makes Cmd-C / Cmd-V / Cmd-A work in the settings fields
        let editItem = NSMenuItem()
        bar.addItem(editItem)
        let edit = NSMenu(title: "Edit")
        item(edit, "Undo", Selector(("undo:")), "z")
        item(edit, "Redo", Selector(("redo:")), "Z")
        edit.addItem(NSMenuItem.separator())
        item(edit, "Cut", #selector(NSText.cut(_:)), "x")
        item(edit, "Copy", #selector(NSText.copy(_:)), "c")
        item(edit, "Paste", #selector(NSText.paste(_:)), "v")
        item(edit, "Select All", #selector(NSText.selectAll(_:)), "a")
        editItem.submenu = edit

        let viewItem = NSMenuItem()
        bar.addItem(viewItem)
        let view = NSMenu(title: "View")
        item(view, "Reconnect Window", #selector(reconnectWindow(_:)), "r", target: self)
        item(view, "Enter Full Screen", #selector(toggleFullScreenWindow(_:)), "f", target: self, mods: [.command, .control])
        view.addItem(NSMenuItem.separator())
        item(view, "Choose Overlay…", #selector(chooseOverlay(_:)), "o", target: self, mods: [.command, .shift])
        item(view, "Show / Hide Overlay  (O)", #selector(toggleOverlay(_:)), "", target: self)
        item(view, "Remove Overlay", #selector(removeOverlay(_:)), "", target: self)
        let opItem = NSMenuItem(title: "Overlay Opacity", action: nil, keyEquivalent: "")
        let op = NSMenu(title: "Overlay Opacity")
        for pct in [100, 75, 50, 25] {
            let i = NSMenuItem(title: "\(pct)%", action: #selector(overlayOpacity(_:)), keyEquivalent: "")
            i.target = self
            i.tag = pct
            op.addItem(i)
        }
        opItem.submenu = op
        view.addItem(opItem)
        view.addItem(NSMenuItem.separator())
        item(view, "Reference Mode", #selector(toggleReference(_:)), "r", target: self, mods: [.command, .option])
        item(view, "Use Shot on Screen as Reference  (P)", #selector(pinReference(_:)), "", target: self)
        item(view, "Choose Reference Picture…", #selector(chooseReference(_:)), "", target: self)
        item(view, "Swap Reference Side", #selector(swapReference(_:)), "", target: self)
        view.addItem(NSMenuItem.separator())
        item(view, "Bracket Settings…", #selector(bracketSettings(_:)), "", target: self)
        item(view, "Bracket On / Off  (B)", #selector(toggleBracket(_:)), "", target: self)
        view.addItem(NSMenuItem.separator())
        item(view, "TimeLapse Mode  (T)", #selector(toggleTimeLapse(_:)), "t", target: self, mods: [.command, .option])
        item(view, "TimeLapse Review & Export…", #selector(timeLapseReview(_:)), "e", target: self, mods: [.command, .option])
        view.addItem(NSMenuItem.separator())
        item(view, "Wireless Mode (InstaTether)  (W)", #selector(toggleWireless(_:)), "i", target: self, mods: [.command, .option])
        item(view, "Pin / Tuck Away the Wireless Pane", #selector(toggleWirelessPin(_:)), "", target: self)
        viewItem.submenu = view

        let winItem = NSMenuItem()
        bar.addItem(winItem)
        let win = NSMenu(title: "Window")
        item(win, "Minimize", #selector(NSWindow.performMiniaturize(_:)), "m")
        item(win, "Zoom", #selector(NSWindow.performZoom(_:)), "")
        winItem.submenu = win
        NSApp.windowsMenu = win

        NSApp.mainMenu = bar
    }
}
