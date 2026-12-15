package app.snap.tether.camera

import org.json.JSONObject
import java.util.Locale
import kotlin.math.abs
import kotlin.math.roundToLong

/**
 * Nikon camera settings: which ones a body has, what they're called and how their
 * values read -- from assets/nikon_settings.json (made from libgphoto2's settings
 * table by tools/gen_nikon_settings.py), chosen per model as libgphoto2 does.
 */
class NikonSettings(json: String) {
    class Row(val value: Long, val label: String, val nikonOnly: Boolean)
    class Table(val bits: String, val rows: List<Row>)
    class Def(
        val label: String, val name: String, val code: Int, val dtype: String, val kind: String,
        val readonly: Boolean, val table: Table?, val section: String, val sectionLabel: String,
    )

    private class Menu(val section: String, val label: String, val product: Int, val defs: List<Def>)

    private val menus: List<Menu>

    init {
        val o = JSONObject(json)
        val tj = o.getJSONObject("tables")
        val tables = HashMap<String, Table>()
        for (k in tj.keys()) {
            val t = tj.getJSONObject(k)
            val rows = t.getJSONArray("rows")
            tables[k] = Table(t.getString("bits"), List(rows.length()) {
                val r = rows.getJSONArray(it)
                Row(r.getLong(0), r.getString(1), r.getInt(2) == 1)
            })
        }
        val ma = o.getJSONArray("menus")
        menus = List(ma.length()) { i ->
            val m = ma.getJSONObject(i)
            val ea = m.getJSONArray("entries")
            val section = m.getString("section"); val sl = m.getString("label")
            Menu(section, sl, m.getInt("product"), List(ea.length()) { j ->
                val e = ea.getJSONObject(j)
                Def(e.getString("label"), e.getString("name"), e.getInt("code"), e.getString("dtype"), e.getString("kind"),
                    e.optBoolean("readonly"), e.optString("table").takeIf { it.isNotEmpty() }?.let { tables[it] }, section, sl)
            })
        }
    }

    /** The definitions that apply to this body, in libgphoto2's order (first match per name). */
    fun candidates(usbProduct: Int): List<Def> =
        menus.filter { it.product == 0 || it.product == usbProduct }.flatMap { it.defs }

    // ------------------------------------------------------------------ values

    class Choice(val value: Any, val label: String)

    /** How a setting reads on this camera right now. */
    class View(
        val def: Def,
        val desc: PropDesc,
        val current: String,
        val choices: List<Choice>,              // empty = free value (range / text) or read-only
        val range: ClosedFloatingPointRange<Double>?,
        val step: Double,
    ) {
        val writable get() = desc.writable && !def.readonly
        fun indexOfCurrent() = choices.indexOfFirst { it.label == current }
    }

    /** null when the camera's description doesn't match this definition (libgphoto2 then tries the next). */
    fun view(def: Def, d: PropDesc): View? {
        val dt = Ptp.dtypeName(d.type)
        if (def.dtype != "any" && def.dtype != dt) return null
        val en = d.enumValues
        fun num(v: Any) = (v as? Number)?.toLong() ?: 0L
        fun choicesOf(f: (Long) -> String): List<Choice> = en?.map { Choice(it, f(num(it))) } ?: emptyList()
        return when (def.kind) {
            "table" -> {
                val t = def.table ?: return null
                fun lab(v: Long) = t.rows.firstOrNull { it.value == v }?.label ?: "Unknown value %04x".format(v)
                val ch = when {
                    en != null -> choicesOf(::lab)
                    d.range != null -> rangeValues(d.range).map { Choice(it, lab(it)) }
                    else -> t.rows.map { Choice(it.value, it.label) }
                }
                View(def, d, lab(num(d.current)), ch, null, 0.0)
            }
            "fnumber" -> {
                fun f(v: Long) = "f/" + g(v / 100.0)
                if (en != null) View(def, d, f(num(d.current)), choicesOf(::f), null, 0.0)
                else d.range?.let { r -> View(def, d, f(num(d.current)), rangeValues(r).map { Choice(it, f(it)) }, null, 0.0) }
                    ?: View(def, d, f(num(d.current)), emptyList(), null, 0.0)
            }
            "exptime" -> View(def, d, expTime(num(d.current)), choicesOf(::expTime), null, 0.0)
            "nikonshutter" -> View(def, d, nikonShutter(num(d.current)), choicesOf(::nikonShutter), null, 0.0)
            "expcomp" -> View(def, d, ev(num(d.current) / 1000.0), choicesOf { ev(it / 1000.0) }, null, 0.0)
            "flashcomp" -> rangeView(def, d) { ev(it / 6.0) }
            "onoff8" -> View(def, d, if (num(d.current) != 0L) "On" else "Off",
                listOf(Choice(0L, "Off"), Choice(1L, "On")), null, 0.0)
            "offon8" -> View(def, d, if (num(d.current) == 0L) "On" else "Off",
                listOf(Choice(0L, "On"), Choice(1L, "Off")), null, 0.0)
            "battery" -> View(def, d, battery(d), emptyList(), null, 0.0)
            "milliseconds" -> rangeOrEnum(def, d) { "${it} ms" }
            "focallength" -> View(def, d, g(num(d.current) / 100.0) + " mm", emptyList(), null, 0.0)
            "hex" -> View(def, d, "0x%08x".format(num(d.current)), emptyList(), null, 0.0)
            "str", "strenum" -> View(def, d, d.current.toString(),
                en?.map { Choice(it, it.toString()) } ?: emptyList(), null, 0.0)
            "int", "range" -> rangeOrEnum(def, d) { it.toString() }
            else -> null
        }
    }

    /** A setting libgphoto2 has no name for: raw numbers, as Snap for Mac lists them. */
    fun rawView(d: PropDesc): View {
        val def = Def(RAW_NAMES[d.code] ?: "Property %04X".format(d.code), "%04x".format(d.code), d.code, Ptp.dtypeName(d.type), "raw",
            false, null, "other", "Other camera properties")
        val en = d.enumValues
        return View(def, d, d.current.toString(), en?.map { Choice(it, it.toString()) } ?: emptyList(),
            d.range?.let { it.first.toDouble()..it.second.toDouble() }, d.range?.third?.toDouble() ?: 1.0)
    }

    private fun rangeOrEnum(def: Def, d: PropDesc, f: (Long) -> String): View {
        val cur = (d.current as? Number)?.toLong() ?: 0L
        d.enumValues?.let { en -> return View(def, d, f(cur), en.map { Choice(it, f((it as Number).toLong())) }, null, 0.0) }
        val r = d.range ?: return View(def, d, f(cur), emptyList(), null, 0.0)
        val vals = rangeValues(r)
        return if (vals.size <= 400) View(def, d, f(cur), vals.map { Choice(it, f(it)) }, null, 0.0)
        else View(def, d, f(cur), emptyList(), r.first.toDouble()..r.second.toDouble(), r.third.toDouble())
    }

    private fun rangeView(def: Def, d: PropDesc, f: (Long) -> String): View {
        val cur = (d.current as? Number)?.toLong() ?: 0L
        val r = d.range ?: return View(def, d, f(cur), emptyList(), null, 0.0)
        return View(def, d, f(cur), rangeValues(r).map { Choice(it, f(it)) }, null, 0.0)
    }

    private fun rangeValues(r: Triple<Long, Long, Long>): List<Long> {
        val step = if (r.third <= 0) 1 else r.third
        val out = ArrayList<Long>()
        var v = r.first
        while (v <= r.second && out.size < 2000) { out.add(v); v += step }
        return out
    }

    companion object {
        /** Settings libgphoto2 has no name for, that Snap knows anyway. */
        val RAW_NAMES = mapOf(0xD01E to "Color Temperature (K)")

        fun g(v: Double): String {
            val s = String.format(Locale.US, "%.2f", v).trimEnd('0').trimEnd('.')
            return if (s == "-0") "0" else s
        }

        fun ev(v: Double): String = when {
            abs(v) < 0.0005 -> "0"
            v > 0 -> "+" + String.format(Locale.US, "%.1f", v)
            else -> String.format(Locale.US, "%.1f", v)
        }

        /** PTP ExposureTime: 1/10000 s units; Nikon: 0xFFFFFFFF Bulb, 0xFFFFFFFD Time. */
        fun expTime(v: Long): String = when (v) {
            0xFFFFFFFFL -> "Bulb"
            0xFFFFFFFDL -> "Time"
            0xFFFFFFFEL -> "x 200"
            else -> {
                val s = v / 10000.0
                if (s >= 0.3) g(s) + "\"" else "1/" + (1.0 / s).roundToLong()
            }
        }

        /** Nikon's own shutter value: numerator << 16 | denominator. */
        fun nikonShutter(v: Long): String = when (v) {
            0xFFFFFFFFL -> "Bulb"
            0xFFFFFFFDL -> "Time"
            0xFFFFFFFEL -> "x 200"
            else -> {
                val x = (v shr 16) and 0xFFFF; val y = v and 0xFFFF
                when {
                    y == 1L -> "$x\""
                    x == 1L -> "1/$y"
                    y == 0L -> "$x"
                    else -> g(x.toDouble() / y) + "\""
                }
            }
        }

        fun battery(d: PropDesc): String {
            val cur = (d.current as? Number)?.toLong() ?: return "?"
            d.enumValues?.let { en ->
                val hi = en.maxOfOrNull { (it as Number).toLong() } ?: 0
                return "${cur * (if (hi == 3L) 33 else 1)}%"
            }
            d.range?.let { (a, b, _) -> if (b - a + 1 != 0L) return "${(cur - a + 1) * 100 / (b - a + 1)}%" }
            return "$cur%"
        }

        /** Battery as a number (for warnings), or null. */
        fun batteryPercent(d: PropDesc): Int? = battery(d).removeSuffix("%").toIntOrNull()
    }
}
