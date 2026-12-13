package app.snap.tether.store

import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/** Session folder names, file names and shareable reports (same rules as the Mac version). */
object Names {
    const val DEFAULT_PATTERN = "Snap Session {date} {time}"

    /** "{date} {time} {job}" -> "Snap Session 2026-12-12 175800"; anything a folder can't hold is replaced. */
    fun sessionName(pattern: String, job: String, now: Date = Date()): String {
        val p = pattern.trim().ifEmpty { DEFAULT_PATTERN }
        val date = SimpleDateFormat("yyyy-MM-dd", Locale.US).format(now)
        val time = SimpleDateFormat("HHmmss", Locale.US).format(now)
        var s = p.replace("{date}", date).replace("{time}", time).replace("{job}", job.trim())
        s = clean(s).replace(Regex("\\s+"), " ").trim(' ', '-', '_', '.')
        if (s.isEmpty()) s = "Snap Session $date $time"
        return s.take(120)                                       // a name already used gets " 2" (SessionStore)
    }

    /** "JOB" -> "JOB_" (a separator is added unless the prefix ends with one). */
    fun withPrefix(prefix: String, name: String): String {
        var p = clean(prefix.trim())
        if (p.isEmpty() || name.startsWith(p)) return name
        if (p.last() !in "_- .") p += "_"
        return p + name
    }

    /** DSC_0001.JPG, then DSC_0001_2.JPG ... when the session already has that name. */
    fun unique(name: String, taken: (String) -> Boolean): String {
        if (!taken(name)) return name
        val dot = name.lastIndexOf('.')
        val base = if (dot > 0) name.substring(0, dot) else name
        val ext = if (dot > 0) name.substring(dot) else ""
        var n = 2
        while (taken("${base}_$n$ext")) n++
        return "${base}_$n$ext"
    }

    fun clean(s: String): String = s.replace(Regex("[/\\\\:*?\"<>|\\u0000-\\u001F]"), "-")

    private val SCRUB = listOf(
        Regex("content://\\S+") to "[path]",
        Regex("(/storage|/sdcard|/data|/mnt)(/[^/\\n'\"]+)*/[^/\\n'\"(),;\\]]*?(?=\\s*[(),;'\"\\]]|\\s*$|\\s(?:and|in|to|from|for|->|failed|ok)\\b)",
            RegexOption.MULTILINE) to "[path]",
        Regex("Snap Session [0-9-]+ [0-9]{6}[^\\s'\",)\\]]*") to "[folder name]",
        Regex("[^\\s/\\\\'\"\\[\\]()]+\\.(?i:jpe?g|nef|nrw|cr2|cr3|arw|dng|tiff?|png|heic|mov|mp4|xmp)\\b") to "[file name]",
    )

    /** Text that may be shared: no file or folder names ([folders] = names to hide as well). */
    fun scrub(text: String, folders: Collection<String> = emptyList()): String {
        var t = text
        for (f in folders.filter { it.length >= 3 }.sortedByDescending { it.length }) t = t.replace(f, "[folder name]")
        for ((re, rep) in SCRUB) t = re.replace(t, rep)
        return t
    }
}
