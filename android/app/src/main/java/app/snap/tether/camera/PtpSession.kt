package app.snap.tether.camera

import java.io.IOException
import java.io.OutputStream
import java.util.concurrent.locks.ReentrantLock
import kotlin.concurrent.withLock

/** The raw pipe to the camera (USB bulk endpoints, or a simulated camera in tests). */
interface PtpIo {
    /** Largest USB packet (512 on USB 2.0 high speed): data that ends exactly on it is followed by an empty packet. */
    val maxPacket: Int

    /** Writes [len] bytes; returns the number written, or -1. */
    fun send(b: ByteArray, off: Int, len: Int, timeoutMs: Int): Int

    /** Reads up to [len] bytes; returns the number read (0 = an empty packet), or -1 on timeout / error. */
    fun recv(b: ByteArray, off: Int, len: Int, timeoutMs: Int): Int

    /** After an error: clear stalls / reset the PTP pipe if the link allows. */
    fun recover() {}
    fun close() {}
}

/**
 * PTP transactions over a [PtpIo]: command, optional data phase (either way), response.
 * One at a time (the camera only understands one); safe to call from any thread.
 */
class PtpSession(private val io: PtpIo, private val log: (String) -> Unit = {}) {
    private val lock = ReentrantLock()
    private var tid = 0L
    var sessionOpen = false
        private set

    class Response(val code: Int, val params: LongArray, val data: ByteArray?) {
        val ok get() = code == Ptp.RC_OK
        fun param(i: Int) = params.getOrElse(i) { 0 }
    }

    /** Receives a big data phase piece by piece (files go straight to storage). */
    interface Sink {
        fun begin(total: Long) {}
        fun write(b: ByteArray, off: Int, len: Int)
    }

    class StreamSink(private val out: OutputStream, private val progress: (Long, Long) -> Unit = { _, _ -> }) : Sink {
        private var total = 0L
        private var done = 0L
        override fun begin(total: Long) { this.total = total }
        override fun write(b: ByteArray, off: Int, len: Int) { out.write(b, off, len); done += len; progress(done, total) }
    }

    private val buf = ByteArray(512 * 1024)

    fun openSession() {
        lock.withLock {
            tid = 0
            val r = transact(Ptp.OpenSession, longArrayOf(1))
            if (r.code != Ptp.RC_OK && r.code != Ptp.RC_SessionAlreadyOpened) throw PtpError(r.code, Ptp.OpenSession)
            sessionOpen = true
        }
    }

    fun closeSession() {
        lock.withLock {
            if (sessionOpen) runCatching { transact(Ptp.CloseSession, LongArray(0), timeoutMs = 2000) }
            sessionOpen = false
        }
    }

    /** One transaction; [out] = data sent to the camera, [sink] = where incoming data goes (else kept in memory). */
    fun transact(
        op: Int,
        params: LongArray = LongArray(0),
        out: ByteArray? = null,
        sink: Sink? = null,
        timeoutMs: Int = 10_000,
    ): Response = lock.withLock {
        val t = if (op == Ptp.OpenSession || op == Ptp.GetDeviceInfo) 0L else ++tid
        try {
            sendContainer(1, op, t, params, null)
            if (out != null) sendContainer(2, op, t, LongArray(0), out)
            return@withLock readPhases(op, sink, timeoutMs)
        } catch (e: IOException) {
            log("USB: ${Ptp.hex(op)} failed (${e.message}) — recovering the link")
            runCatching { io.recover() }
            throw e
        }
    }

    /** As [transact], but a non-OK answer throws. */
    fun call(op: Int, vararg p: Long, out: ByteArray? = null, sink: Sink? = null, timeoutMs: Int = 10_000): Response {
        val r = transact(op, p, out, sink, timeoutMs)
        if (!r.ok) throw PtpError(r.code, op)
        return r
    }

    private fun sendContainer(type: Int, code: Int, t: Long, params: LongArray, payload: ByteArray?) {
        val len = 12 + (if (type == 1) 4 * params.size else payload?.size ?: 0)
        val w = PtpWriter().u32(len.toLong()).u16(type).u16(code).u32(t)
        if (type == 1) params.forEach { w.u32(it) }
        val head = w.bytes()
        val all = if (payload != null) head + payload else head
        var off = 0
        while (off < all.size) {
            val n = io.send(all, off, minOf(all.size - off, 256 * 1024), 5000)
            if (n <= 0) throw IOException("write failed")
            off += n
        }
        if (type == 2 && all.size % io.maxPacket == 0) io.send(all, 0, 0, 1000)   // the empty packet that ends it
    }

    /** Reads the data phase (if any) and the response. */
    private fun readPhases(op: Int, sink: Sink?, timeoutMs: Int): Response {
        var n = recvNonEmpty(timeoutMs)
        if (n < 12) throw IOException("short packet ($n bytes)")
        var r = PtpReader(buf)
        var len = r.u32(); var type = r.u16(); val code = r.u16(); r.u32()
        var data: ByteArray? = null
        if (type == 2) {
            val total = len - 12
            val mem = if (sink == null) java.io.ByteArrayOutputStream(total.coerceIn(0, 64L shl 20).toInt()) else null
            sink?.begin(total)
            fun put(b: ByteArray, off: Int, l: Int) { if (sink != null) sink.write(b, off, l) else mem!!.write(b, off, l) }
            var have = (n - 12).toLong().coerceAtMost(total)
            put(buf, 12, have.toInt())
            var surplus = n - 12 - have.toInt()                // a response packed right after the data
            while (have < total) {
                val want = minOf(total - have, buf.size.toLong()).toInt()
                val req = if (want > io.maxPacket) want - want % io.maxPacket else want
                val got = io.recv(buf, 0, maxOf(req, io.maxPacket).coerceAtMost(buf.size), timeoutMs)
                if (got < 0) throw IOException("read timed out after ${have} of $total bytes")
                if (got == 0) continue
                val use = minOf(got.toLong(), total - have).toInt()
                put(buf, 0, use)
                have += use
                if (got > use) { surplus = got - use; System.arraycopy(buf, use, buf, 0, surplus) }
            }
            data = mem?.toByteArray()
            if (surplus >= 12) {
                n = surplus
            } else {
                n = recvNonEmpty(timeoutMs)
            }
            if (n < 12) throw IOException("no response after data")
            r = PtpReader(buf)
            len = r.u32(); type = r.u16()
            val rcode = r.u16(); r.u32()
            if (type != 3) throw IOException("expected a response, got container type $type")
            val ps = LongArray(((len - 12) / 4).toInt().coerceIn(0, 5)) { r.u32() }
            return Response(rcode, ps, data ?: ByteArray(0))
        }
        if (type != 3) throw IOException("unexpected container type $type for ${Ptp.hex(op)}")
        val ps = LongArray(((len - 12) / 4).toInt().coerceIn(0, 5)) { r.u32() }
        return Response(code, ps, null)
    }

    /** The next packet that isn't an empty end-of-transfer packet. */
    private fun recvNonEmpty(timeoutMs: Int): Int {
        repeat(3) {
            val n = io.recv(buf, 0, buf.size, timeoutMs)
            if (n < 0) throw IOException("read timed out")
            if (n > 0) return n
        }
        throw IOException("only empty packets")
    }
}
