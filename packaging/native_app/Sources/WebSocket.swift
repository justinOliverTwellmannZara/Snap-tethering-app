// Minimal WebSocket client (RFC 6455) for the engine's 127.0.0.1 connection.
//
// macOS 10.13 has no WebSocket API (URLSessionWebSocketTask is 10.15+), so this
// speaks the protocol over a plain TCP socket: one background thread reads and
// decodes frames (and the JSON inside them, so big photo messages never block
// the window); sends are serialised with a lock. Answers the engine's pings,
// so the connection is never dropped for being idle.
//
// Platform-neutral: also built on Linux for the protocol tests.

import Foundation
#if os(Linux)
import Glibc
#else
import Darwin
#endif

// MARK: - plain TCP helpers

/// Connects to 127.0.0.1:port. Returns the socket, or -1.
func tcpConnectLocal(_ port: Int, timeout: Double = 3) -> Int32 {
    #if os(Linux)
    let s = socket(AF_INET, Int32(SOCK_STREAM.rawValue), 0)
    #else
    let s = socket(AF_INET, SOCK_STREAM, 0)
    #endif
    if s < 0 { return -1 }
    #if !os(Linux)
    var one: Int32 = 1
    _ = setsockopt(s, SOL_SOCKET, SO_NOSIGPIPE, &one, socklen_t(MemoryLayout<Int32>.size))
    #endif
    var addr = sockaddr_in()
    #if !os(Linux)
    addr.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
    #endif
    addr.sin_family = sa_family_t(AF_INET)
    addr.sin_port = UInt16(port).bigEndian
    addr.sin_addr.s_addr = inet_addr("127.0.0.1")
    // a short send/receive timeout for the connect + handshake only
    var tv = timeval(tv_sec: Int(timeout), tv_usec: 0)
    _ = setsockopt(s, SOL_SOCKET, SO_SNDTIMEO, &tv, socklen_t(MemoryLayout<timeval>.size))
    let rc = withUnsafePointer(to: &addr) { p -> Int32 in
        p.withMemoryRebound(to: sockaddr.self, capacity: 1) { sp in
            connect(s, sp, socklen_t(MemoryLayout<sockaddr_in>.size))
        }
    }
    if rc != 0 {
        close(s)
        return -1
    }
    return s
}

/// Is something listening on 127.0.0.1:port?
func localPortOpen(_ port: Int) -> Bool {
    let s = tcpConnectLocal(port, timeout: 1)
    if s < 0 { return false }
    close(s)
    return true
}

private func setRecvTimeout(_ s: Int32, _ seconds: Int) {
    var tv = timeval(tv_sec: seconds, tv_usec: 0)
    _ = setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &tv, socklen_t(MemoryLayout<timeval>.size))
}

private func sendAll(_ s: Int32, _ bytes: [UInt8]) -> Bool {
    var off = 0
    while off < bytes.count {
        let n: Int = bytes.withUnsafeBufferPointer { buf -> Int in
            #if os(Linux)
            return send(s, buf.baseAddress! + off, bytes.count - off, Int32(MSG_NOSIGNAL))
            #else
            return send(s, buf.baseAddress! + off, bytes.count - off, 0)
            #endif
        }
        if n <= 0 {
            if n < 0 && errno == EINTR { continue }
            return false
        }
        off += n
    }
    return true
}

private func randomBytes(_ n: Int) -> [UInt8] {
    var out = [UInt8](repeating: 0, count: n)
    for i in 0..<n {
        #if os(Linux)
        out[i] = UInt8(truncatingIfNeeded: random())
        #else
        out[i] = UInt8(truncatingIfNeeded: arc4random())
        #endif
    }
    return out
}

// MARK: - WebSocket client

final class WebSocketClient {
    enum Event {
        case open
        case message(JSONDict)
        case closed(String)
    }

    let port: Int
    /// Called on the main queue.
    var onEvent: ((Event) -> Void)?

    private var fd: Int32 = -1
    private let lock = NSLock()
    private var finished = false
    private var thread: Thread?

    init(port: Int) {
        self.port = port
    }

    func start() {
        let t = Thread { [weak self] in self?.run() }
        t.name = "CameraTether.websocket"
        thread = t
        t.start()
    }

    /// Sends one text message. False if the connection isn't open.
    @discardableResult
    func send(text: String) -> Bool {
        return sendFrame(opcode: 0x1, payload: Array(text.utf8))
    }

    func close() {
        lock.lock()
        let s = fd
        let wasFinished = finished
        finished = true
        lock.unlock()
        if s >= 0 && !wasFinished {
            _ = sendFrameRaw(s, opcode: 0x8, payload: [0x03, 0xE8])   // 1000 = normal closure
            shutdown(s, Int32(SHUT_RDWR))
        }
    }

    // MARK: internals

    private func deliver(_ e: Event) {
        DispatchQueue.main.async { [weak self] in self?.onEvent?(e) }
    }

    private func sendFrame(opcode: UInt8, payload: [UInt8]) -> Bool {
        lock.lock()
        defer { lock.unlock() }
        if fd < 0 || finished { return false }
        return sendFrameRaw(fd, opcode: opcode, payload: payload)
    }

    private func sendFrameRaw(_ s: Int32, opcode: UInt8, payload: [UInt8]) -> Bool {
        var frame: [UInt8] = [0x80 | opcode]
        let n = payload.count
        if n < 126 {
            frame.append(0x80 | UInt8(n))
        } else if n < 65536 {
            frame.append(0x80 | 126)
            frame.append(UInt8((n >> 8) & 0xFF))
            frame.append(UInt8(n & 0xFF))
        } else {
            frame.append(0x80 | 127)
            for i in (0..<8).reversed() { frame.append(UInt8((n >> (8 * i)) & 0xFF)) }
        }
        let mask = randomBytes(4)
        frame.append(contentsOf: mask)
        frame.reserveCapacity(frame.count + n)
        for i in 0..<n { frame.append(payload[i] ^ mask[i & 3]) }
        return sendAll(s, frame)
    }

    private func run() {
        let s = tcpConnectLocal(port)
        if s < 0 {
            lock.lock(); finished = true; lock.unlock()
            deliver(.closed("could not connect"))
            return
        }
        lock.lock()
        if finished {               // close() was called while connecting
            lock.unlock()
            Darwinish.closeSocket(s)
            deliver(.closed("closed"))
            return
        }
        fd = s
        lock.unlock()

        // --- handshake
        setRecvTimeout(s, 5)
        let key = Data(bytes: randomBytes(16)).base64EncodedString()
        let req = "GET / HTTP/1.1\r\nHost: 127.0.0.1:\(port)\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n" +
                  "Sec-WebSocket-Key: \(key)\r\nSec-WebSocket-Version: 13\r\n\r\n"
        if !sendAll(s, Array(req.utf8)) {
            finish(s, "handshake send failed")
            return
        }
        var buf = [UInt8]()
        var chunk = [UInt8](repeating: 0, count: 65536)
        var headerEnd = -1
        while headerEnd < 0 {
            let n = chunk.withUnsafeMutableBufferPointer { p -> Int in recv(s, p.baseAddress!, p.count, 0) }
            if n <= 0 {
                finish(s, "handshake: no answer")
                return
            }
            buf.append(contentsOf: chunk[0..<n])
            if buf.count >= 4 {
                var i = 0
                while i + 3 < buf.count {
                    if buf[i] == 13 && buf[i + 1] == 10 && buf[i + 2] == 13 && buf[i + 3] == 10 { headerEnd = i + 4; break }
                    i += 1
                }
            }
            if buf.count > 65536 && headerEnd < 0 {
                finish(s, "handshake: answer too long")
                return
            }
        }
        let head = String(decoding: buf[0..<headerEnd], as: UTF8.self)
        let statusLine = head.components(separatedBy: "\r\n").first ?? ""
        if !statusLine.contains(" 101") {
            finish(s, "handshake refused: \(statusLine)")
            return
        }
        buf.removeFirst(headerEnd)
        setRecvTimeout(s, 0)        // block from now on (close() shuts the socket down)
        deliver(.open)

        // --- frames
        var pos = 0
        var message = [UInt8]()
        var messageIsText = true
        while true {
            // parse every complete frame in buf[pos...]
            var progressed = true
            while progressed {
                progressed = false
                let avail = buf.count - pos
                if avail < 2 { break }
                let b0 = buf[pos], b1 = buf[pos + 1]
                let fin = (b0 & 0x80) != 0
                let opcode = b0 & 0x0F
                let masked = (b1 & 0x80) != 0
                var len = Int(b1 & 0x7F)
                var hdr = 2
                if len == 126 {
                    if avail < 4 { break }
                    len = (Int(buf[pos + 2]) << 8) | Int(buf[pos + 3])
                    hdr = 4
                } else if len == 127 {
                    if avail < 10 { break }
                    len = 0
                    for i in 0..<8 { len = (len << 8) | Int(buf[pos + 2 + i]) }
                    hdr = 10
                }
                if masked { hdr += 4 }
                if avail < hdr + len { break }
                var payload = Array(buf[(pos + hdr)..<(pos + hdr + len)])
                if masked {
                    let m = Array(buf[(pos + hdr - 4)..<(pos + hdr)])
                    for i in 0..<payload.count { payload[i] ^= m[i & 3] }
                }
                pos += hdr + len
                progressed = true

                switch opcode {
                case 0x0:                                   // continuation
                    message.append(contentsOf: payload)
                    if fin { handleMessage(message, isText: messageIsText); message = [] }
                case 0x1, 0x2:                              // text / binary
                    messageIsText = opcode == 0x1
                    if fin { handleMessage(payload, isText: messageIsText) } else { message = payload }
                case 0x8:                                   // close
                    _ = sendFrame(opcode: 0x8, payload: payload.count >= 2 ? Array(payload[0..<2]) : [])
                    finish(s, "closed by the engine")
                    return
                case 0x9:                                   // ping -> pong
                    _ = sendFrame(opcode: 0xA, payload: payload)
                default:                                    // pong / unknown
                    break
                }
            }
            if pos > 0 && (pos >= buf.count || pos > (1 << 20)) {
                buf.removeFirst(pos)
                pos = 0
            }
            let n = chunk.withUnsafeMutableBufferPointer { p -> Int in recv(s, p.baseAddress!, p.count, 0) }
            if n <= 0 {
                if n < 0 && errno == EINTR { continue }
                finish(s, "connection closed")
                return
            }
            buf.append(contentsOf: chunk[0..<n])
        }
    }

    private func handleMessage(_ bytes: [UInt8], isText: Bool) {
        guard isText else { return }
        let data = Data(bytes: bytes)
        guard let obj = try? JSONSerialization.jsonObject(with: data, options: []),
              let dict = obj as? JSONDict else { return }
        deliver(.message(dict))
    }

    private func finish(_ s: Int32, _ why: String) {
        lock.lock()
        finished = true
        fd = -1
        lock.unlock()
        Darwinish.closeSocket(s)
        deliver(.closed(why))
    }
}

/// `close` is shadowed inside WebSocketClient by its own close(); this reaches the C one.
enum Darwinish {
    static func closeSocket(_ s: Int32) {
        #if os(Linux)
        _ = Glibc.close(s)
        #else
        _ = Darwin.close(s)
        #endif
    }
}
