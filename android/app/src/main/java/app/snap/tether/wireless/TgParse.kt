package app.snap.tether.wireless

/** One shot as TetherGallery lists it. */
data class TgItem(val index: Int, val name: String, val path: String, val like: String)

/** TetherGallery's page and list snippets (same rules as Snap's Mac engine, wireless.py). */
object TgParse {
    private val TAG_RE = Regex("<[a-zA-Z][^>]*>")
    private val ATTR_RE = Regex("""([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*("([^"]*)"|'([^']*)'|([^\s>]+))""")

    fun looksLikeTetherGallery(page: String): Boolean =
        page.contains("cgi-bin/get_images.py") || page.contains("<title>TetherGallery</title>")

    fun looksLikeInstaTether(page: String): Boolean =
        page.contains("socket.io", ignoreCase = true) || page.contains("InstaTether", ignoreCase = true)

    /** The device's snippet(s) -> index to shot. The attributes may sit on different
     *  tags of one shot (box, link, img). */
    fun parseItems(fragment: String?): Map<Int, TgItem> {
        val raw = LinkedHashMap<Int, MutableMap<String, String>>()
        for (tag in TAG_RE.findAll(fragment ?: "")) {
            val attrs = HashMap<String, String>()
            for (m in ATTR_RE.findAll(tag.value)) {
                val v = m.groups[3]?.value ?: m.groups[4]?.value ?: m.groups[5]?.value ?: ""
                attrs[m.groupValues[1].lowercase()] = unescape(v)
            }
            val idx = attrs["indexnumber"]?.toIntOrNull() ?: continue
            if (attrs["indexnumber"]!!.any { !it.isDigit() }) continue
            val d = raw.getOrPut(idx) { HashMap() }
            for (k in listOf("fname", "like", "img_path", "alt")) {
                val v = attrs[k]
                if (!v.isNullOrEmpty() && k !in d) d[k] = v
            }
        }
        val items = LinkedHashMap<Int, TgItem>()
        for ((idx, d) in raw) {
            var path = (d["img_path"] ?: "").trimStart('.', '/')
            val name = d["fname"] ?: d["alt"] ?: path.substringAfterLast('/', path)
            if (name.isEmpty()) continue
            if (path.isEmpty() || path.startsWith("resources/")) path = "images/$name"
            items[idx] = TgItem(idx, name, path, (d["like"] ?: "neutral").lowercase())
        }
        return items
    }

    /** "192.168.8.1", "http://192.168.8.1:8000/", "device.local:5000/x" -> host, port or null. */
    fun parseAddress(text: String): Pair<String, Int?> {
        var t = text.trim()
        if (t.isEmpty()) return "" to null
        t = t.substringAfter("://", t)
        t = t.substringBefore('/').substringBefore('?').substringBefore('#')
        if (t.contains('@')) t = t.substringAfterLast('@')
        if (t.startsWith("[")) {                       // [ipv6]:port
            val host = t.substringAfter('[').substringBefore(']')
            val port = t.substringAfter("]:", "").toIntOrNull()
            return host to port
        }
        val colon = t.lastIndexOf(':')
        if (colon > 0 && t.indexOf(':') == colon) {
            val port = t.substring(colon + 1).toIntOrNull()
            return t.substring(0, colon).trim() to port?.takeIf { it in 1..65535 }
        }
        return t.trim() to null
    }

    fun isJpeg(name: String): Boolean = name.lowercase().let { it.endsWith(".jpg") || it.endsWith(".jpeg") }

    /** A complete JPEG: starts with SOI and ends with EOI (zero padding allowed). */
    fun isCompleteJpeg(b: ByteArray): Boolean {
        if (b.size <= 1000 || b[0] != 0xFF.toByte() || b[1] != 0xD8.toByte()) return false
        var end = b.size
        while (end > 2 && b[end - 1] == 0.toByte()) end--
        return b[end - 2] == 0xFF.toByte() && b[end - 1] == 0xD9.toByte()
    }

    private fun unescape(s: String): String {
        if (!s.contains('&')) return s
        return s.replace("&quot;", "\"").replace("&#39;", "'").replace("&#x27;", "'")
            .replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
    }
}
