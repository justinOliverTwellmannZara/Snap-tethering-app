// Starts and stops the camera engine (Resources/run_service.sh -> Python
// native_service), the job the old C launcher did:
//   - log in ~/Library/Logs/CameraTether/CameraTether.log (previous run kept
//     as CameraTether.previous.log)
//   - the engine's stdin is a "lifeline" pipe we never write to: if this app
//     is force-quit, the engine sees it close and shuts down cleanly by itself
//   - Quit: Ctrl+C (SIGINT) to the engine -- it closes the camera and finishes
//     copying queued RAWs -- then up to 75 s before forcing it
//   - an engine left running from before (ports busy) is found and, if you
//     agree, stopped cleanly before starting fresh

import AppKit

final class ServiceManager {
    static let quitGraceSec = 75.0

    let resources: String
    let logDir: String
    let logPath: String

    private(set) var process: Process?
    private var lifeline: Pipe?
    private var logHandle: FileHandle?
    var isRunning: Bool { return process?.isRunning ?? false }

    /// Called on the main queue when the engine exits: (exit code, was it a signal).
    var onExit: ((Int32, Bool) -> Void)?

    init() {
        resources = Bundle.main.resourcePath ?? (Bundle.main.bundlePath + "/Contents/Resources")
        let lib = NSHomeDirectory() + "/Library/Logs"
        logDir = lib + "/Snap"
        logPath = logDir + "/Snap.log"
        let fm = FileManager.default
        try? fm.createDirectory(atPath: logDir, withIntermediateDirectories: true, attributes: nil)
        let prev = logDir + "/Snap.previous.log"
        try? fm.removeItem(atPath: prev)
        try? fm.moveItem(atPath: logPath, toPath: prev)
        _ = fm.createFile(atPath: logPath, contents: nil, attributes: nil)
    }

    func log(_ msg: String) {
        guard let h = FileHandle(forWritingAtPath: logPath) else { return }
        h.seekToEndOfFile()
        h.write(("[app] " + msg + "\n").data(using: .utf8) ?? Data())
        h.closeFile()
    }

    // MARK: start

    func start() -> Bool {
        let script = resources + "/run_service.sh"
        guard FileManager.default.fileExists(atPath: script) else {
            log("run_service.sh missing at \(script)")
            return false
        }
        var env = ProcessInfo.processInfo.environment
        for k in Array(env.keys) where k.hasPrefix("CAMERATETHER_") { env[k] = nil }
        env["CAMERATETHER_WATCH_PARENT"] = "1"
        env["CAMERATETHER_EXIFTOOL"] = resources + "/exiftool/exiftool"
        env["CAMERATETHER_RESOURCES"] = resources

        let p = Process()
        p.launchPath = "/bin/bash"
        p.arguments = [script]
        p.environment = env
        p.currentDirectoryPath = resources
        let pipe = Pipe()
        p.standardInput = pipe                      // the lifeline (never written to)
        // only the engine may hold the read end; our write end must not leak into it
        _ = fcntl(pipe.fileHandleForWriting.fileDescriptor, F_SETFD, FD_CLOEXEC)
        if let h = FileHandle(forWritingAtPath: logPath) {
            h.seekToEndOfFile()
            p.standardOutput = h
            p.standardError = h
            logHandle = h
        }
        p.terminationHandler = { [weak self] proc in
            let code = proc.terminationStatus
            let signalled = proc.terminationReason == .uncaughtSignal
            DispatchQueue.main.async {
                guard let me = self else { return }
                me.process = nil
                me.lifeline = nil
                me.logHandle?.closeFile()
                me.logHandle = nil
                me.onExit?(code, signalled)
            }
        }
        p.launch()
        process = p
        lifeline = pipe
        // our copy of the read end isn't needed; the write end stays open until we exit
        pipe.fileHandleForReading.closeFile()
        log("service started (pid \(p.processIdentifier))")
        return true
    }

    // MARK: stop

    /// Ctrl+C to the engine; SIGTERM then SIGKILL if it hasn't gone after the grace time.
    func requestStop(sendInterrupt: Bool) {
        guard let p = process, p.isRunning else { return }
        if sendInterrupt {
            log("quit requested -- asking the service to stop (finishing RAW copies)")
            p.interrupt()
        } else {
            log("quit requested -- the service is already shutting down")
        }
        let pid = p.processIdentifier
        DispatchQueue.global().async { [weak self] in
            let deadline = Date().addingTimeInterval(ServiceManager.quitGraceSec)
            while Date() < deadline {
                if !(self?.isRunningPid(pid) ?? false) { return }
                usleep(100_000)
            }
            self?.log("service did not stop in time -- sending SIGTERM")
            kill(pid, SIGTERM)
            for _ in 0..<50 {
                if !(self?.isRunningPid(pid) ?? false) { return }
                usleep(100_000)
            }
            kill(pid, SIGKILL)
        }
    }

    private func isRunningPid(_ pid: Int32) -> Bool {
        return kill(pid, 0) == 0
    }

    // MARK: helpers

    static func run(_ path: String, _ args: [String]) -> String {
        let p = Process()
        p.launchPath = path
        p.arguments = args
        let out = Pipe()
        p.standardOutput = out
        p.standardError = FileHandle.nullDevice
        p.standardInput = FileHandle.nullDevice
        guard FileManager.default.isExecutableFile(atPath: path) else { return "" }
        p.launch()
        let data = out.fileHandleForReading.readDataToEndOfFile()
        p.waitUntilExit()
        return (String(data: data, encoding: .utf8) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
    }

    func readLogTail(_ maxBytes: Int = 1400) -> String {
        guard let h = FileHandle(forReadingAtPath: logPath) else { return "" }
        let size = h.seekToEndOfFile()
        let start = size > UInt64(maxBytes) ? size - UInt64(maxBytes) : 0
        h.seek(toFileOffset: start)
        let data = h.readDataToEndOfFile()
        h.closeFile()
        return String(decoding: data, as: UTF8.self)
    }

    func showLog() {
        NSWorkspace.shared.openFile(logPath, withApplication: "TextEdit")
    }

    // MARK: a camera engine already running

    /// Something already listens on CameraTether's port -- almost always an
    /// engine left running (the old Terminal launcher, or another copy of the
    /// app). Say what it is and offer to stop it. True = ports free, start normally.
    func handleLeftoverService(alert: (String, String, String, String?, Bool) -> Int) -> Bool {
        let pids = ServiceManager.run("/usr/sbin/lsof", ["-nP", "-iTCP:8765-8766", "-sTCP:LISTEN", "-t"])
        let pidList = pids.split(separator: "\n").compactMap { Int32(String($0).trimmingCharacters(in: .whitespaces)) }
        guard let first = pidList.first, first > 0 else {
            _ = alert("Snap is already running",
                      "Another program is already using Snap's port (8766), and macOS won't say which. Restarting the Mac will clear it.",
                      "Open Its Window", nil, false)
            if let u = URL(string: ServiceConnection.httpBase) { NSWorkspace.shared.open(u) }
            return false
        }
        let cmd = ServiceManager.run("/bin/ps", ["-o", "command=", "-p", String(first)])
        let ppid = Int(ServiceManager.run("/bin/ps", ["-o", "ppid=", "-p", String(first)])) ?? 0
        let parent = ppid > 1 ? ServiceManager.run("/bin/ps", ["-o", "command=", "-p", String(ppid)]) : ""
        let who = parent.contains("Snap.app") || parent.contains("CameraTether.app")
            ? "It belongs to another copy of the Snap app that is still open (for example one opened straight from the disk image)."
            : "It was probably started by an old Terminal launcher and kept running after its window closed."
        let text = "A Snap camera service is already running in the background, so this one can't start.\n\n" +
            "\(who)\n\nProcess \(first): \(cmd.isEmpty ? "(unknown)" : cmd)\n\n" +
            "Stopping it closes its camera connection properly and finishes any RAW copies first."
        if alert("Snap is already running in the background", text, "Stop It and Start Fresh", "Quit", false) != 0 {
            return false
        }
        // Ctrl+C first (clean shutdown), then harder
        for sig in [SIGINT, SIGTERM, SIGKILL] {
            for pid in pidList { kill(pid, sig) }
            let waitTenths = sig == SIGINT ? 200 : (sig == SIGTERM ? 50 : 30)
            for _ in 0..<waitTenths {
                if !localPortOpen(ServiceConnection.httpPort) { break }
                usleep(100_000)
            }
            if !localPortOpen(ServiceConnection.httpPort) { break }
        }
        if localPortOpen(ServiceConnection.httpPort) {
            _ = alert("Snap couldn't stop the other service", "Restart the Mac, then open Snap again.", "Quit", nil, true)
            return false
        }
        log("stopped a leftover camera service that was holding the port")
        usleep(500_000)        // let the camera's USB session close
        return true
    }
}
