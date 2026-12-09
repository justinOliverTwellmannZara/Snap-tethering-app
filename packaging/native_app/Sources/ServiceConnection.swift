// The live connection to the camera engine (native_service), unchanged from
// what the browser window used:
//   GET http://127.0.0.1:8766/service.json  -> {"wsPort": 8765}
//   ws://127.0.0.1:<wsPort>                  JSON commands out, JSON events in
// Retries every 0.7 s until the engine is up; reconnects 1.5 s after a drop.
//
// Platform-neutral: also built on Linux for the protocol tests.

import Foundation

final class ServiceConnection {
    static let httpPort = 8766
    static let httpBase = "http://127.0.0.1:8766"

    var onOpen: (() -> Void)?
    var onClose: (() -> Void)?
    var onEvent: ((JSONDict) -> Void)?

    private(set) var isOpen = false
    private(set) var wsPort: Int = 8765
    private var ws: WebSocketClient?
    private var stopped = false
    private let retry = Delay()
    private let session: URLSession

    init() {
        #if os(Linux)
        let cfg = URLSessionConfiguration.default      // (protocol tests only)
        #else
        let cfg = URLSessionConfiguration.ephemeral
        #endif
        cfg.requestCachePolicy = .reloadIgnoringLocalCacheData
        cfg.timeoutIntervalForRequest = 3
        cfg.timeoutIntervalForResource = 5
        session = URLSession(configuration: cfg)
    }

    func start() {
        stopped = false
        connect()
    }

    /// Drop the connection and connect again (View > Reconnect).
    func reconnect() {
        let old = ws
        ws = nil
        let wasOpen = isOpen
        isOpen = false
        old?.close()
        if wasOpen { onClose?() }
        retry.cancel()
        connect()
    }

    func stop() {
        stopped = true
        retry.cancel()
        ws?.close()
        ws = nil
        isOpen = false
    }

    @discardableResult
    func send(_ obj: JSONDict) -> Bool {
        guard isOpen, let ws = ws, let text = J.encode(obj) else { return false }
        return ws.send(text: text)
    }

    private func connect() {
        if stopped { return }
        guard let url = URL(string: ServiceConnection.httpBase + "/service.json") else { return }
        let task = session.dataTask(with: url) { [weak self] data, response, _ in
            DispatchQueue.main.async {
                guard let me = self, !me.stopped, me.ws == nil else { return }
                let code = (response as? HTTPURLResponse)?.statusCode ?? 0
                if code == 200, let data = data,
                   let obj = (try? JSONSerialization.jsonObject(with: data, options: [])) as? JSONDict,
                   let port = J.int(obj["wsPort"]) {
                    me.wsPort = port
                    me.openSocket()
                } else {
                    me.retry.schedule(0.7) { [weak me] in me?.connect() }
                }
            }
        }
        task.resume()
    }

    private func openSocket() {
        let client = WebSocketClient(port: wsPort)
        ws = client
        client.onEvent = { [weak self, weak client] e in
            guard let me = self, let client = client, me.ws === client else { return }
            switch e {
            case .open:
                me.isOpen = true
                me.onOpen?()
            case .message(let d):
                me.onEvent?(d)
            case .closed:
                let wasOpen = me.isOpen
                me.isOpen = false
                me.ws = nil
                if wasOpen { me.onClose?() }
                if !me.stopped {
                    me.retry.schedule(wasOpen ? 1.5 : 0.7) { [weak me] in me?.connect() }
                }
            }
        }
        client.start()
    }
}
