// Photos from the engine's local web server, decoded off the main thread:
//   /capture/<id>/preview.jpg   upright ~2000 px (fit view)
//   /capture/<id>/full.jpg      the camera's original JPEG (100% / 200%, focus check)
//   ?raw=1                      the same, rendered from the RAW (RAW VIEW, slow)
//   /capture/<id>/focus.json    where the camera focused
// The original JPEG carries the camera's EXIF orientation; it is decoded
// upright here (as the browser did), so focus boxes line up.

import AppKit
import ImageIO

final class Picture {
    let image: CGImage
    let url: String
    var w: CGFloat { return CGFloat(image.width) }
    var h: CGFloat { return CGFloat(image.height) }
    init(_ image: CGImage, url: String) {
        self.image = image
        self.url = url
    }
}

enum ImageDecode {
    /// Decodes JPEG bytes upright (EXIF orientation applied), fully, now.
    static func upright(_ data: Data) -> CGImage? {
        guard let src = CGImageSourceCreateWithData(data as CFData, nil) else { return nil }
        var maxSide = 0
        if let props = CGImageSourceCopyPropertiesAtIndex(src, 0, nil) as? [String: Any] {
            let w = J.int(props[kCGImagePropertyPixelWidth as String]) ?? 0
            let h = J.int(props[kCGImagePropertyPixelHeight as String]) ?? 0
            maxSide = max(w, h)
        }
        if maxSide <= 0 {
            return CGImageSourceCreateImageAtIndex(src, 0, nil)
        }
        let opts: [String: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways as String: true,
            kCGImageSourceCreateThumbnailWithTransform as String: true,
            kCGImageSourceThumbnailMaxPixelSize as String: maxSide,
            kCGImageSourceShouldCacheImmediately as String: true,
        ]
        return CGImageSourceCreateThumbnailAtIndex(src, 0, opts as CFDictionary)
    }

    static func nsImage(_ data: Data) -> NSImage? {
        guard let cg = upright(data) else { return nil }
        return NSImage(cgImage: cg, size: NSSize(width: cg.width, height: cg.height))
    }
}

final class ImageLoader {
    static let shared = ImageLoader()

    private let session: URLSession
    private let decodeQueue = DispatchQueue(label: "CameraTether.decode", qos: .userInitiated, attributes: .concurrent)

    private final class Pending {
        var picture: Picture?
        var failed = false
        var waiters: [(Picture?) -> Void] = []
    }
    /// Full-resolution originals, a few kept so arrowing back and forth while
    /// zoomed is instant (most recently used last).
    private var full: [(String, Pending)] = []
    private let fullMax = 4

    private init() {
        let cfg = URLSessionConfiguration.default
        cfg.requestCachePolicy = .useProtocolCachePolicy
        cfg.urlCache = URLCache(memoryCapacity: 64 << 20, diskCapacity: 0, diskPath: nil)
        cfg.timeoutIntervalForRequest = 60
        cfg.timeoutIntervalForResource = 120
        cfg.httpMaximumConnectionsPerHost = 6
        session = URLSession(configuration: cfg)
    }

    static func url(_ path: String) -> URL? { return URL(string: ServiceConnection.httpBase + path) }

    /// Fetch + decode; completion on the main queue (nil = failed / 404).
    func load(_ path: String, completion: @escaping (Picture?) -> Void) {
        guard let u = ImageLoader.url(path) else { completion(nil); return }
        session.dataTask(with: u) { [weak self] data, response, _ in
            let code = (response as? HTTPURLResponse)?.statusCode ?? 0
            guard code == 200, let data = data, let me = self else {
                DispatchQueue.main.async { completion(nil) }
                return
            }
            me.decodeQueue.async {
                let pic = ImageDecode.upright(data).map { Picture($0, url: path) }
                DispatchQueue.main.async { completion(pic) }
            }
        }.resume()
    }

    /// Decode bytes we already have (a new shot's preview sent with its event).
    func decode(_ data: Data, tag: String, completion: @escaping (Picture?) -> Void) {
        decodeQueue.async {
            let pic = ImageDecode.upright(data).map { Picture($0, url: tag) }
            DispatchQueue.main.async { completion(pic) }
        }
    }

    /// The full-resolution original (cached, shared by zoom and the focus checker).
    func loadFull(_ path: String, completion: @escaping (Picture?) -> Void) {
        if let i = full.index(where: { $0.0 == path }) {
            let entry = full.remove(at: i)
            full.append(entry)
            let p = entry.1
            if let pic = p.picture { completion(pic); return }
            if !p.failed { p.waiters.append(completion); return }
        }
        let p = Pending()
        p.waiters.append(completion)
        full.append((path, p))
        while full.count > fullMax { full.removeFirst() }
        load(path) { [weak self] pic in
            p.picture = pic
            p.failed = pic == nil
            if pic == nil, let me = self, let i = me.full.index(where: { $0.1 === p }) { me.full.remove(at: i) }
            let ws = p.waiters
            p.waiters = []
            for w in ws { w(pic) }
        }
    }

    func cachedFull(_ path: String) -> Picture? {
        for (k, p) in full where k == path { return p.picture }
        return nil
    }

    func clearFull() { full = [] }

    /// Raw bytes (to keep a copy of a shot, e.g. as the reference).
    func loadData(_ path: String, completion: @escaping (Data?) -> Void) {
        guard let u = ImageLoader.url(path) else { completion(nil); return }
        session.dataTask(with: u) { data, response, _ in
            let code = (response as? HTTPURLResponse)?.statusCode ?? 0
            DispatchQueue.main.async { completion(code == 200 ? data : nil) }
        }.resume()
    }

    /// JSON from the engine (focus.json).
    func loadJSON(_ path: String, completion: @escaping (JSONDict?) -> Void) {
        guard let u = ImageLoader.url(path) else { completion(nil); return }
        var req = URLRequest(url: u)
        req.cachePolicy = .reloadIgnoringLocalCacheData
        req.timeoutInterval = 40
        session.dataTask(with: req) { data, response, _ in
            let code = (response as? HTTPURLResponse)?.statusCode ?? 0
            var obj: JSONDict? = nil
            if code == 200, let data = data {
                obj = (try? JSONSerialization.jsonObject(with: data, options: [])) as? JSONDict
            }
            DispatchQueue.main.async { completion(obj) }
        }.resume()
    }
}
