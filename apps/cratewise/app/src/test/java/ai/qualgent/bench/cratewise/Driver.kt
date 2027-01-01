package ai.qualgent.bench.cratewise

import android.app.Activity
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Rect
import android.os.Looper
import android.view.View
import android.view.ViewGroup
import android.widget.EditText
import android.widget.ScrollView
import android.widget.TextView
import org.json.JSONArray
import org.json.JSONObject
import org.robolectric.Robolectric
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.android.controller.ActivityController
import java.io.File
import java.time.LocalDateTime
import java.util.TimeZone

/**
 * Runs a route of a test case on the JVM: the same steps and anchors as the replayer on a device.
 * It sees what fits on a screen of the emulator's size. A swipe scrolls by a fixed distance,
 * without the fling of a device, and there is no keyboard.
 */
class Driver(private val flags: List<String>) {
    val screens = ArrayList<List<String>>()
    private lateinit var controller: ActivityController<MainActivity>
    private var focused: EditText? = null
    private var typedLast = false

    private val activity: Activity get() = controller.get()

    /** Steps (from 1) after which [run] saves a picture, and where. */
    var pictures: Map<Int, File> = emptyMap()

    fun run(steps: JSONArray) {
        TimeZone.setDefault(TimeZone.getTimeZone("America/Chicago"))
        val start = Clock.millis(LocalDateTime.of(2026, 9, 16, 10, 0))
        Clock.source = { start }
        RuntimeEnvironment.getApplication().deleteDatabase("cratewise.db")
        SANDBOX.deleteRecursively()
        File(SANDBOX, "files").mkdirs()
        File(SANDBOX, "files/qgb_flags.txt").writeText(flags.joinToString("\n"))
        start()
        for (i in 0 until steps.length()) {
            val step = steps.get(i)
            try {
                if (step is JSONObject) act(step) else if (step == "relaunch") start()
            } catch (e: Exception) {
                throw IllegalStateException("step ${i + 1} $step: $e; screen ${texts()}", e)
            }
            screens += texts()
            pictures[i + 1]?.let { file ->
                val view = activity.window.decorView
                val bitmap = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888)
                view.draw(Canvas(bitmap))
                file.outputStream().use { bitmap.compress(Bitmap.CompressFormat.PNG, 100, it) }
            }
        }
    }

    fun fired(): List<String> = File(SANDBOX, "files/.qgb/fired").list()?.sorted() ?: emptyList()

    /** A new process: no saved state of the activity, and the flags are read again. */
    private fun start() {
        QgbFlags::class.java.getDeclaredField("cache").apply { isAccessible = true }.set(null, null)
        Store.open(RuntimeEnvironment.getApplication())
        controller = Robolectric.buildActivity(MainActivity::class.java).setup()
    }

    private fun act(step: JSONObject) {
        val key = step.keys().asSequence().first { it != "row" }
        val value = step.getString(key)
        when (key) {
            "tap" -> tap(value, step.optString("row"))
            "type" -> (focused ?: error("no field has the focus")).setText(value)
            // Back right after typing closes the keyboard, and the screen stays.
            "press" -> if (value == "back" && !typedLast) activity.onBackPressed()
            "rotate" -> controller.recreate()
            "swipe" -> all().filterIsInstance<ScrollView>().first().let {
                it.scrollBy(0, if (value == "up") SWIPE else -SWIPE)
            }
            else -> error("unknown action $key")
        }
        typedLast = key == "type"
    }

    private fun all(view: View = activity.window.decorView): Sequence<View> = sequence {
        if (view.visibility == View.VISIBLE) {
            yield(view)
            if (view is ViewGroup) for (i in 0 until view.childCount) yieldAll(all(view.getChildAt(i)))
        }
    }

    /** On the screen with at least one pixel: a parent that scrolled it away clips it. */
    private fun shown(): Sequence<View> {
        shadowOf(Looper.getMainLooper()).idle()
        return all().filter { it.getGlobalVisibleRect(Rect()) }
    }

    private fun label(view: View): List<String> = listOfNotNull(
        (view as? TextView)?.let { it.text.toString().ifEmpty { it.hint?.toString() } }, view.contentDescription?.toString(),
    ).filter { it.isNotEmpty() }

    private fun texts(): List<String> = shown().flatMap { label(it) }.distinct().toList()

    /** The order of `replay._candidates`: exact and clickable, clickable with the text in it, exact, resource id. */
    private fun tap(anchor: String, row: String) {
        check(row.isEmpty()) { "rows are not supported here" }
        val best = shown().mapNotNull { v ->
            val labels = label(v).map { it.lowercase() }
            val want = anchor.lowercase()
            val id = if (v.id == View.NO_ID) "" else runCatching { v.resources.getResourceEntryName(v.id) }.getOrDefault("")
            when {
                want in labels -> if (v.isClickable) 0 else 2
                v.isClickable && labels.any { want in it } -> 1
                id == want -> 4
                else -> null
            }?.let { it to v }
        }.minByOrNull { it.first }?.second ?: error("no element matches '$anchor'")
        if (best is EditText) {
            best.requestFocus()
            focused = best
            return
        }
        var target: View? = best
        while (target != null && !target.isClickable) target = target.parent as? View
        (target ?: error("'$anchor' is not in a button")).performClick()
    }

    companion object {
        val SANDBOX = File(System.getProperty("qgb.sandbox")!!)
        const val SWIPE = 1500
    }
}
