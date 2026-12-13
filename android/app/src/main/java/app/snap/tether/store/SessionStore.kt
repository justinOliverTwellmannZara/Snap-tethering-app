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
import java.nio.ByteBuffer

data class Shot(
    val id: Long,
    val name: String,          // as saved
    val uri: String,
    val time: Long,
    val rating: Int = 0,
    val xmpOffset: Int = -1,   // where its XMP packet is, once it has one
)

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

    /** Saves a received JPEG into the session folder. */
    suspend fun save(bytes: ByteArray, deviceName: String): Shot = withContext(Dispatchers.IO) {
        lock.withLock {
            val sess = _session.value
            val taken = sess.shots.map { it.name.lowercase() }.toSet()
            val name = Names.unique(Names.withPrefix(settings.now.prefix, deviceName)) { it.lowercase() in taken }
            val cr = ctx.contentResolver
            val values = ContentValues().apply {
                put(MediaStore.Images.Media.DISPLAY_NAME, name)
                put(MediaStore.Images.Media.MIME_TYPE, "image/jpeg")
                put(MediaStore.Images.Media.RELATIVE_PATH, sess.relativePath)
                put(MediaStore.Images.Media.IS_PENDING, 1)
            }
            val coll = MediaStore.Images.Media.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY)
            val uri = cr.insert(coll, values) ?: error("the tablet refused to create the file")
            try {
                cr.openOutputStream(uri, "w")!!.use { it.write(bytes) }
                cr.update(uri, ContentValues().apply { put(MediaStore.Images.Media.IS_PENDING, 0) }, null, null)
            } catch (e: Exception) {
                runCatching { cr.delete(uri, null, null) }
                throw e
            }
            // the tablet may have adjusted the name
            val saved = runCatching {
                cr.query(uri, arrayOf(MediaStore.Images.Media.DISPLAY_NAME), null, null, null)?.use {
                    if (it.moveToFirst()) it.getString(0) else null
                }
            }.getOrNull() ?: name
            val shot = Shot(System.nanoTime(), saved, uri.toString(), System.currentTimeMillis())
            val next = sess.copy(shots = sess.shots + shot)
            _session.value = next
            persist(next)
            shot
        }
    }

    /** Stars into the file (XMP) and the session list. */
    suspend fun setRating(id: Long, rating: Int) = withContext(Dispatchers.IO) {
        lock.withLock {
            val sess = _session.value
            val shot = sess.shots.firstOrNull { it.id == id } ?: return@withLock
            val r = rating.coerceIn(0, 4)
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
            val next = sess.copy(shots = sess.shots.map { if (it.id == id) it.copy(rating = r, xmpOffset = offset) else it })
            _session.value = next
            persist(next)
        }
    }

    /** Shots whose files were deleted elsewhere (Gallery, Files) leave the list. */
    suspend fun dropMissing() = withContext(Dispatchers.IO) {
        lock.withLock {
            val sess = _session.value
            val cr = ctx.contentResolver
            val keep = sess.shots.filter { s ->
                runCatching { cr.openFileDescriptor(Uri.parse(s.uri), "r")?.use { true } ?: false }.getOrDefault(false)
            }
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
                    .put("rating", it.rating).put("xmp", it.xmpOffset))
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
                j.optInt("rating"), j.optInt("xmp", -1))
        })
    }.getOrNull()
}
