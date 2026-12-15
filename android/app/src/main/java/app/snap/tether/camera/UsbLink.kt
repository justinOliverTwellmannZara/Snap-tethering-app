package app.snap.tether.camera

import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.hardware.usb.UsbConstants
import android.hardware.usb.UsbDevice
import android.hardware.usb.UsbDeviceConnection
import android.hardware.usb.UsbEndpoint
import android.hardware.usb.UsbInterface
import android.hardware.usb.UsbManager
import android.os.Build
import androidx.core.content.ContextCompat
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlin.coroutines.resume

/** A camera on the tablet's USB-C port (USB host): finding it, permission, its PTP endpoints. */
object UsbLink {
    const val NIKON_VENDOR = 0x04B0
    private const val ACTION_PERMISSION = "app.snap.tether.USB_PERMISSION"

    /** A still-image (PTP) interface: class 6 / subclass 1 / protocol 1. */
    private fun ptpInterface(d: UsbDevice): UsbInterface? =
        (0 until d.interfaceCount).map { d.getInterface(it) }.firstOrNull {
            it.interfaceClass == UsbConstants.USB_CLASS_STILL_IMAGE || (d.vendorId == NIKON_VENDOR && it.endpointCount >= 2)
        }

    fun cameras(ctx: Context): List<UsbDevice> {
        val um = ctx.getSystemService(UsbManager::class.java) ?: return emptyList()
        return um.deviceList.values.filter { ptpInterface(it) != null }
            .sortedByDescending { it.vendorId == NIKON_VENDOR }
    }

    fun describe(d: UsbDevice) = "%04x:%04x %s".format(d.vendorId, d.productId, d.productName ?: "")

    suspend fun requestPermission(ctx: Context, d: UsbDevice): Boolean {
        val um = ctx.getSystemService(UsbManager::class.java) ?: return false
        if (um.hasPermission(d)) return true
        return suspendCancellableCoroutine { cont ->
            val rx = object : BroadcastReceiver() {
                override fun onReceive(c: Context, i: Intent) {
                    if (i.action != ACTION_PERMISSION) return
                    runCatching { ctx.unregisterReceiver(this) }
                    if (cont.isActive) cont.resume(i.getBooleanExtra(UsbManager.EXTRA_PERMISSION_GRANTED, false) || um.hasPermission(d))
                }
            }
            ContextCompat.registerReceiver(ctx, rx, IntentFilter(ACTION_PERMISSION), ContextCompat.RECEIVER_NOT_EXPORTED)
            val flags = PendingIntent.FLAG_UPDATE_CURRENT or (if (Build.VERSION.SDK_INT >= 31) PendingIntent.FLAG_MUTABLE else 0)
            val pi = PendingIntent.getBroadcast(ctx, 0, Intent(ACTION_PERMISSION).setPackage(ctx.packageName), flags)
            um.requestPermission(d, pi)
            cont.invokeOnCancellation { runCatching { ctx.unregisterReceiver(rx) } }
        }
    }

    /** Opens the camera's PTP pipe (permission must be granted). */
    fun open(ctx: Context, d: UsbDevice): UsbPtpIo? {
        val um = ctx.getSystemService(UsbManager::class.java) ?: return null
        val intf = ptpInterface(d) ?: return null
        val conn = um.openDevice(d) ?: return null
        if (!conn.claimInterface(intf, true)) { conn.close(); return null }
        var bin: UsbEndpoint? = null; var bout: UsbEndpoint? = null
        for (i in 0 until intf.endpointCount) {
            val e = intf.getEndpoint(i)
            if (e.type == UsbConstants.USB_ENDPOINT_XFER_BULK) {
                if (e.direction == UsbConstants.USB_DIR_IN) bin = e else bout = e
            }
        }
        if (bin == null || bout == null) { conn.releaseInterface(intf); conn.close(); return null }
        return UsbPtpIo(conn, intf, bin, bout)
    }
}

class UsbPtpIo(
    private val conn: UsbDeviceConnection,
    private val intf: UsbInterface,
    private val bin: UsbEndpoint,
    private val bout: UsbEndpoint,
) : PtpIo {
    override val maxPacket: Int = maxOf(bin.maxPacketSize, 64)

    override fun send(b: ByteArray, off: Int, len: Int, timeoutMs: Int): Int =
        conn.bulkTransfer(bout, b, off, len, timeoutMs).let { if (len == 0 && it == 0) 0 else it }

    override fun recv(b: ByteArray, off: Int, len: Int, timeoutMs: Int): Int =
        conn.bulkTransfer(bin, b, off, len, timeoutMs)

    /** PTP's own recovery: clear stalled endpoints, then a Device Reset Request (class request 0x66). */
    override fun recover() {
        fun clearHalt(ep: UsbEndpoint) = conn.controlTransfer(0x02, 0x01, 0, ep.address, null, 0, 1000)
        clearHalt(bin); clearHalt(bout)
        conn.controlTransfer(0x21, 0x66, 0, intf.id, null, 0, 2000)
        // drain anything left in the pipe
        val tmp = ByteArray(64 * 1024)
        repeat(4) { if (conn.bulkTransfer(bin, tmp, 0, tmp.size, 100) <= 0) return }
    }

    override fun close() {
        runCatching { conn.releaseInterface(intf) }
        runCatching { conn.close() }
    }
}
