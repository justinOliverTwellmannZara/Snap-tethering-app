// The shots of the current session, as the engine reports them
// (file_manager.Capture.to_dict). Platform-neutral.

import Foundation

final class CaptureItem {
    let id: String
    var baseName = ""
    var capturedAt: Double = 0
    var hasJpeg = false
    var hasRaw = false
    var rating = 0
    var rawPending = false      // RAW still on the card, copied once shooting pauses
    var previewFromRaw = false  // RAW-only shot: camera JPEG from inside the RAW
    var rawOnCard = false       // its RAW is on the card, not (yet) on the computer
    var thumbData: Data?        // small JPEG for the filmstrip

    init(id: String) { self.id = id }

    convenience init(_ d: JSONDict) {
        self.init(id: J.str(d["captureId"]) ?? "")
        update(d)
    }

    func update(_ d: JSONDict) {
        baseName = J.str(d["baseName"]) ?? baseName
        capturedAt = J.num(d["capturedAt"]) ?? capturedAt
        hasJpeg = J.bool(d["hasJpeg"])
        hasRaw = J.bool(d["hasRaw"])
        rating = J.int(d["rating"]) ?? 0
        rawPending = J.bool(d["rawPending"])
        previewFromRaw = J.bool(d["previewFromRaw"])
        rawOnCard = J.bool(d["rawOnCard"])
    }
}

final class Gallery {
    private(set) var items: [String: CaptureItem] = [:]
    /// Oldest first (left of the filmstrip), newest last.
    private(set) var ordered: [CaptureItem] = []

    var count: Int { return ordered.count }
    func get(_ id: String?) -> CaptureItem? { return id == nil ? nil : items[id!] }
    func has(_ id: String) -> Bool { return items[id] != nil }

    func clear() {
        items = [:]
        ordered = []
    }

    /// Insert or update; returns (item, isNew).
    @discardableResult
    func upsert(_ d: JSONDict, thumb: Data? = nil) -> (CaptureItem, Bool) {
        let id = J.str(d["captureId"]) ?? ""
        if let existing = items[id] {
            let oldAt = existing.capturedAt
            existing.update(d)
            if let t = thumb { existing.thumbData = t }
            if existing.capturedAt != oldAt { resort() }
            return (existing, false)
        }
        let item = CaptureItem(d)
        if let t = thumb { item.thumbData = t }
        items[id] = item
        // a new shot almost always goes at the end
        var i = ordered.count
        while i > 0 && ordered[i - 1].capturedAt > item.capturedAt { i -= 1 }
        ordered.insert(item, at: i)
        return (item, true)
    }

    private func resort() {
        ordered.sort { $0.capturedAt < $1.capturedAt }
    }

    /// Shots with a JPEG at or above the star filter, oldest first.
    func filtered(minRating: Int) -> [CaptureItem] {
        return ordered.filter { $0.rating >= minRating && $0.hasJpeg }
    }

    /// Rated shots whose RAW is still only on the card (COPY RATED RAWS count).
    var ratedOnCardCount: Int {
        var n = 0
        for i in ordered where i.rating > 0 && i.rawOnCard && !i.rawPending { n += 1 }
        return n
    }
}
