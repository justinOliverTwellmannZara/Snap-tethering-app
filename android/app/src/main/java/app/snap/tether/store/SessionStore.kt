package app.snap.tether.store

import android.content.ContentValues
import android.content.Context
import android.net.Uri
import android.provider.MediaStore
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.io.OutputStream
import app.snap.tether.camera.RawFile
import java.nio.ByteBuffer

/** A RAW still on the camera's card (for COPY RATED RAWS). */
data class CardRef(val handle: Long, val name: String, val size: Long)

data class Shot(
    val id: Long,
    val name: String,          // as saved (or, RAW-only, the RAW's name)
    val uri: String,           // the picture shown: its saved JPEG, or the camera's JPEG from inside the RAW
    val time: Long,
    val rating: Int = 0,
    val xmpOffset: Int = -1,   // where its XMP packet is, once it has one
    val jpegSaved: Boolean = true,  // false: [uri] is only a preview kept by the app (RAW-only shot)
    val rawUri: String? = null,     // its RAW on the tablet
    val rawName: String? = null,
    val rawXmp: Long = -1,
    val card: CardRef? = null,      // its RAW on the camera's card
    val cameraName: String = "",    // the camera's own file name (pairs JPEG + RAW)
) {
    val base get() = cameraName.substringBeforeLast('.').lowercase()
    val hasRawHere get() = rawUri != null
}

data class Session(val folder: String, val created: Long, val shots: List<Shot>) {
    val relativePath: String get() = "Pictures/Snap/$folder/"
}

/**
 * The current session: its folder (Pictures/Snap/<name>/, visible to Gallery, Files
 * and a computer over USB) and its shots with their stars. Kept in the app's own
 * storage so the session carries on after the app is closed.
 */
class SessionStore(private val ctx: Context, private val settings: SettingsStore) {
    private val file = File(ctx.filesDir, "session.json")
    private val pastFile = File(ctx.filesDir, "past_sessions.json")
    private val lock = Mutex()
    private val _session = MutableStateFlow(load() ?: fresh())
    val session: StateFlow<Session> = _session
    val current: Session get() = _session.value

    /** Every session folder name used on this tablet (for unique names and reports). */
    fun pastFolders(): List<String> = runCatching {
        val a = JSONArray(pastFile.readText()); List(a.length()) { a.getString(it) }
    }.getOrDefault(emptyList())

    private fun fresh(): Session {
        val s = settings.now
        val past = pastFolders().toSet()
        var name = Names.sessionName(s.pattern, s.job)
        var n = 2
        val base = name
        while (name in past) name = "$base ${n++}"
        val sess = Session(name, System.currentTimeMillis(), emptyList())
        runCatching { pastFile.writeText(JSONArray((pastFolders() + name).takeLast(500)).toString()) }
        persist(sess)
        return sess
    }

    /** What the next session would be called (Settings preview). */
    fun nextName(): String = Names.sessionName(settings.now.pattern, settings.now.job)

    suspend fun newSession(): Session = lock.withLock {
        val s = fresh()
        _session.value = s
        s
    }

    /** Writes a new file into the session folder; returns its uri and the name it got. */
    private fun create(name: String, mime: String, write: (OutputStream) -> Unit): Pair<Uri, String> {
        val sess = _session.value
        val cr = ctx.contentResolver
        val values = ContentValues().apply {
            put(MediaStore.Images.Media.DISPLAY_NAME, name)
            put(MediaStore.Images.Media.MIME_TYPE, mime)
            put(MediaStore.Images.Media.RELATIVE_PATH, sess.relativePath)
            put(MediaStore.Images.Media.IS_PENDING, 1)
        }
        val coll = MediaStore.Images.Media.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY)
        val uri = cr.insert(coll, values) ?: error("the tablet refused to create the file")
        try {
            cr.openOutputStream(uri, "w")!!.use { write(it) }
            cr.update(uri, ContentValues().apply { put(MediaStore.Images.Media.IS_PENDING, 0) }, null, null)
        } catch (e: Throwable) {
            runCatching { cr.delete(uri, null, null) }
            throw e
        }
        // the tablet may have adjusted the name
        val saved = runCatching {
            cr.query(uri, arrayOf(MediaStore.Images.Media.DISPLAY_NAME), null, null, null)?.use {
                if (it.moveToFirst()) it.getString(0) else null
            }
        }.getOrNull() ?: name
        return uri to saved
    }

    private fun freeName(wanted: String): String {
        val taken = _session.value.shots.flatMap { listOfNotNull(it.name, it.rawName) }.map { it.lowercase() }.toSet()
        return Names.unique(Names.withPrefix(settings.now.prefix, wanted)) { it.lowercase() in taken }
    }

    private fun add(shot: Shot): Shot {
        val next = _session.value.let { it.copy(shots = it.shots + shot) }
        _session.value = next
        persist(next)
        return shot
    }

    /** Saves a received JPEG into the session folder. */
    suspend fun save(bytes: ByteArray, deviceName: String, card: CardRef? = null, raw: Pair<String, String>? = null): Shot = withContext(Dispatchers.IO) {
        lock.withLock {
            val (uri, saved) = create(freeName(deviceName), "image/jpeg") { it.write(bytes) }
            add(Shot(System.nanoTime(), saved, uri.toString(), System.currentTimeMillis(), card = card, cameraName = deviceName,
                rawUri = raw?.first, rawName = raw?.second))
        }
    }

    /** A RAW-only shot shown from the JPEG inside its RAW (kept by the app, not in the folder). */
    suspend fun savePreviewOnly(preview: ByteArray, rawCameraName: String, card: CardRef?): Shot = withContext(Dispatchers.IO) {
        lock.withLock {
            val id = System.nanoTime()
            val dir = File(ctx.filesDir, "previews").apply { mkdirs() }
            val f = File(dir, "$id.jpg")
            f.writeBytes(preview)
            add(Shot(id, Names.withPrefix(settings.now.prefix, rawCameraName), Uri.fromFile(f).toString(),
                System.currentTimeMillis(), jpegSaved = false, card = card, cameraName = rawCameraName))
        }
    }

    /**
     * Saves a RAW into the session folder, next to its JPEG (same name) if [shotId] has one.
     * [write] streams the file. Stars already given go into the RAW too.
     */
    suspend fun saveRaw(shotId: Long?, cameraName: String, write: (OutputStream) -> Unit): Pair<Uri, String> = withContext(Dispatchers.IO) {
        // the name is chosen under the lock; the (slow) copy runs without it, so stars and new shots aren't held up
        val name = lock.withLock {
            val ext = cameraName.substringAfterLast('.', "NEF")
            val shot = shotId?.let { id -> _session.value.shots.firstOrNull { it.id == id } }
            if (shot != null && shot.jpegSaved) {
                val taken = _session.value.shots.mapNotNull { it.rawName?.lowercase() }.toSet()
                Names.unique(shot.name.substringBeforeLast('.') + "." + ext) { it.lowercase() in taken }
            } else freeName(cameraName)
        }
        val res = create(name, "image/x-nikon-nef", write)
        if (shotId != null) lock.withLock {
            val shot = _session.value.shots.firstOrNull { it.id == shotId }
            if (shot != null) {
                var xmp = -1L
                if (shot.rating > 0) xmp = runCatching { writeRawRating(res.first, shot.rating, -1) }.getOrDefault(-1)
                replace(shot.id) { it.copy(rawUri = res.first.toString(), rawName = res.second, rawXmp = xmp) }
            }
        }
        res
    }

    /** Reads the start of a saved file (for the JPEG inside a RAW). */
    fun readPreviewFromRaw(uri: Uri): ByteArray? = runCatching {
        ctx.contentResolver.openFileDescriptor(uri, "r")!!.use { pfd ->
            java.io.FileInputStream(pfd.fileDescriptor).channel.use { ch ->
                val size = ch.size()
                val head = ByteBuffer.allocate(minOf(size, 256 * 1024L).toInt())
                ch.read(head, 0)
                val f = RawFile.findJpeg(head.array(), size) ?: return@use null
                val j = ByteBuffer.allocate(f.length.toInt())
                ch.read(j, f.start)
                RawFile.withOrientation(j.array(), f.orientation)
            }
        }
    }.getOrNull()

    /** Attaches the camera's card copy of a RAW (or anything else) to a shot. */
    suspend fun update(id: Long, change: (Shot) -> Shot) = lock.withLock { replace(id, change) }

    private fun replace(id: Long, change: (Shot) -> Shot) {
        val sess = _session.value
        if (sess.shots.none { it.id == id }) return
        val next = sess.copy(shots = sess.shots.map { if (it.id == id) change(it) else it })
        _session.value = next
        persist(next)
    }

    /** Adds a shot whose RAW was saved first (RAW-only, straight from the camera's memory). */
    suspend fun addRawOnly(preview: ByteArray, rawUri: Uri, rawName: String, cameraName: String): Shot = withContext(Dispatchers.IO) {
        lock.withLock {
            val id = System.nanoTime()
            val dir = File(ctx.filesDir, "previews").apply { mkdirs() }
            val f = File(dir, "$id.jpg")
            f.writeBytes(preview)
            add(Shot(id, rawName, Uri.fromFile(f).toString(), System.currentTimeMillis(), jpegSaved = false,
                rawUri = rawUri.toString(), rawName = rawName, cameraName = cameraName))
        }
    }

    fun shotFor(cameraName: String): Shot? {
        val b = cameraName.substringBeforeLast('.').lowercase()
        return _session.value.shots.lastOrNull { it.base == b && it.cameraName.isNotEmpty() }
    }

    private fun writeRawRating(uri: Uri, rating: Int, known: Long): Long =
        ctx.contentResolver.openFileDescriptor(uri, "rw")!!.use { pfd ->
            // one write channel and one read channel on the same file (a stream's channel only goes one way)
            FileOutputStream(pfd.fileDescriptor).channel.use { w ->
                java.io.FileInputStream(pfd.fileDescriptor).channel.use { r -> RawFile.writeRating(w, rating, known, r) }
            }
        }

    /** Stars into the file (XMP) and the session list. */
    suspend fun setRating(id: Long, rating: Int) = withContext(Dispatchers.IO) {
        lock.withLock {
            val sess = _session.value
            val shot = sess.shots.firstOrNull { it.id == id } ?: return@withLock
            val r = rating.coerceIn(0, 4)
            var rawXmp = shot.rawXmp
            if (shot.rawUri != null) {
                rawXmp = runCatching { writeRawRating(Uri.parse(shot.rawUri), r, shot.rawXmp) }.getOrDefault(shot.rawXmp)
            }
            if (!shot.jpegSaved) {
                replace(id) { it.copy(rating = r, rawXmp = rawXmp) }
                return@withLock
            }
            val uri = Uri.parse(shot.uri)
            val cr = ctx.contentResolver
            var offset = shot.xmpOffset
            if (offset >= 0) {
                cr.openFileDescriptor(uri, "rw")!!.use { pfd ->
                    FileOutputStream(pfd.fileDescriptor).channel.use { ch ->
                        ch.position(offset.toLong())
                        ch.write(ByteBuffer.wrap(Xmp.packet(r)))
                    }
                }
            } else {
                val orig = cr.openInputStream(uri)!!.use { it.readBytes() }
                val found = Xmp.findPacket(orig)
                if (found >= 0) {
                    offset = found
                    cr.openFileDescriptor(uri, "rw")!!.use { pfd ->
                        FileOutputStream(pfd.fileDescriptor).channel.use { ch ->
                            ch.position(offset.toLong()); ch.write(ByteBuffer.wrap(Xmp.packet(r)))
                        }
                    }
                } else {
                    val placed = Xmp.place(orig, r)
                    cr.openOutputStream(uri, "wt")!!.use { it.write(placed.bytes) }
                    offset = placed.offset
                }
            }
            replace(id) { it.copy(rating = r, xmpOffset = offset, rawXmp = rawXmp) }
        }
    }

    /** Shots whose files were deleted elsewhere (Gallery, Files) leave the list. */
    suspend fun dropMissing() = withContext(Dispatchers.IO) {
        lock.withLock {
            val sess = _session.value
            val cr = ctx.contentResolver
            fun exists(u: String) = runCatching { cr.openFileDescriptor(Uri.parse(u), "r")?.use { true } ?: false }.getOrDefault(false)
            val keep = sess.shots.filter { s -> if (s.jpegSaved) exists(s.uri) else (s.rawUri == null || exists(s.rawUri)) && exists(s.uri) }
            if (keep.size != sess.shots.size) {
                val next = sess.copy(shots = keep)
                _session.value = next
                persist(next)
            }
        }
    }

    private fun persist(s: Session) {
        val o = JSONObject()
        o.put("folder", s.folder)
        o.put("created", s.created)
        o.put("shots", JSONArray().apply {
            s.shots.forEach {
                put(JSONObject().put("id", it.id).put("name", it.name).put("uri", it.uri).put("time", it.time)
                    .put("rating", it.rating).put("xmp", it.xmpOffset).put("jpeg", it.jpegSaved)
                    .put("raw", it.rawUri ?: "").put("rawName", it.rawName ?: "").put("rawXmp", it.rawXmp)
                    .put("cam", it.cameraName)
                    .apply { it.card?.let { c -> put("cardH", c.handle).put("cardN", c.name).put("cardS", c.size) } })
            }
        })
        runCatching {
            val tmp = File(file.path + ".part")
            tmp.writeText(o.toString())
            tmp.renameTo(file)
        }
    }

    private fun load(): Session? = runCatching {
        val o = JSONObject(file.readText())
        val a = o.getJSONArray("shots")
        Session(o.getString("folder"), o.getLong("created"), List(a.length()) {
            val j = a.getJSONObject(it)
            Shot(j.getLong("id"), j.getString("name"), j.getString("uri"), j.getLong("time"),
                j.optInt("rating"), j.optInt("xmp", -1), j.optBoolean("jpeg", true),
                j.optString("raw").ifEmpty { null }, j.optString("rawName").ifEmpty { null }, j.optLong("rawXmp", -1),
                if (j.has("cardH")) CardRef(j.getLong("cardH"), j.getString("cardN"), j.getLong("cardS")) else null,
                j.optString("cam"))
        })
    }.getOrNull()
}
