package ai.qualgent.bench.cratewise

import android.database.sqlite.SQLiteDatabase
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.fail
import org.junit.Assume.assumeTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.io.File

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
// 1280 x 2856 pixels at 480 dpi, without the system bars.
@Config(sdk = [34], qualifiers = "w427dp-h880dp-xxhdpi")
class RouteTest {

    private val defects = JSONObject(javaClass.getResource("/defects.json")!!.readText())

    private fun crashes(driver: Driver, steps: JSONArray): String? =
        runCatching { driver.run(steps) }.exceptionOrNull()?.let { "${it.cause ?: it}" }

    /**
     * Each defect shows on its route with its own flag only, and reports itself. A `visual-`
     * defect must leave every text as it is; its picture is proven on a device.
     */
    @Test
    fun everyFlagChangesItsRoute() {
        val problems = ArrayList<String>()
        for (id in defects.keys()) {
            val steps = defects.getJSONArray(id)
            val clean = Driver(emptyList())
            crashes(clean, steps)?.let { problems += "$id: the clean route stops: $it" }
            if (clean.fired().isNotEmpty()) problems += "$id: the clean version fired ${clean.fired()}"
            val seeded = Driver(listOf(id))
            val crash = crashes(seeded, steps)
            if (seeded.fired() != listOf(id)) problems += "$id: fired ${seeded.fired()}"
            if (id.endsWith("-crash") != (crash != null)) problems += "$id: crash $crash"
            val sameTexts = clean.screens == seeded.screens
            if (crash == null && sameTexts != id.startsWith("visual-")) problems += "$id: same texts: $sameTexts"
        }
        if (problems.isNotEmpty()) fail(problems.joinToString("\n"))
    }

    /** Without a flags file every defect is on, as in every app of the benchmark. */
    @Test
    fun theFlagsFileDecides() {
        Driver(listOf("coupon-clears-note")).run(JSONArray())
        assertEquals(listOf(false, true), listOf("volume-discount-above-ten", "coupon-clears-note").map { QgbFlags.on(it) })
        File(Driver.SANDBOX, "files/qgb_flags.txt").delete()
        QgbFlags::class.java.getDeclaredField("cache").apply { isAccessible = true }.set(null, null)
        assertEquals(true, QgbFlags.on("volume-discount-above-ten"))
    }

    /** The price rules with their limits. */
    @Test
    fun priceRules() {
        Driver(emptyList()).run(JSONArray())
        fun totals(quantity: Int, coupon: String, shipping: String) =
            Pricing.totals(listOf(PricedLine(1, "x", 980, quantity)), coupon, shipping)
        assertEquals(0, totals(9, "", "Standard").volumeCents)
        assertEquals(490, totals(10, "", "Standard").volumeCents)
        val t = totals(10, "HARVEST10", "Standard")
        assertEquals(listOf(931L, 800L, 670L, 9849L), listOf(t.couponCents, t.shippingCents, t.taxCents, t.totalCents))
        assertEquals(0, totals(5, "HARVEST10", "Standard").couponCents)
        assertEquals(0, totals(17, "", "Standard").shippingCents)
        assertEquals(800, totals(16, "", "Standard").shippingCents)
        assertNotEquals(totals(2, "", "Express").totalCents, totals(2, "", "Pickup").totalCents)
    }

    /**
     * Development aid: QGB_ROUTES names a JSON file with {name: {flags, steps, query, pictures}}. The result of
     * each run goes to <file>.out, and the pictures of the steps in `pictures` beside it. It checks the routes of test cases without a device.
     */
    @Test
    fun routesFromFile() {
        val path = System.getProperty("qgb.routes")!!
        assumeTrue(path.isNotEmpty())
        val runs = JSONObject(File(path).readText())
        val out = JSONObject()
        for (name in runs.keys()) {
            val run = runs.getJSONObject(name)
            val flags = run.getJSONArray("flags").let { a -> List(a.length()) { a.getString(it) } }
            val driver = Driver(flags)
            run.optJSONArray("pictures")?.let { a ->
                driver.pictures = (0 until a.length()).associate { a.getInt(it) to File("$path.$name.${a.getInt(it)}.png") }
            }
            val crash = crashes(driver, run.getJSONArray("steps"))
            val result = JSONObject().put("error", crash ?: "").put("fired", JSONArray(driver.fired()))
                .put("screens", JSONArray(driver.screens.map { JSONArray(it) }))
            run.optString("query").takeIf { it.isNotEmpty() }?.let { query ->
                val file = RuntimeEnvironment.getApplication().getDatabasePath("cratewise.db")
                SQLiteDatabase.openDatabase(file.path, null, SQLiteDatabase.OPEN_READONLY).use { db ->
                    result.put("value", db.rawQuery(query, null).use { c -> if (c.moveToFirst()) c.getString(0) ?: "" else "" })
                }
            }
            out.put(name, result)
        }
        File("$path.out").writeText(out.toString())
    }
}
