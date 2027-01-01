package ai.qualgent.bench.cratewise

import android.database.sqlite.SQLiteDatabase
import java.time.LocalDate
import java.time.LocalDateTime

/** The data of a new installation: always the same people, products and orders. */
object Seed {
    private class P(
        val family: String, val size: String, val category: String, val cents: Long, val stock: Int,
        val reorder: Int, val was: Long = cents, val about: String = "",
    )

    private const val COFFEE = "Coffee"
    private const val TEA = "Tea"
    private const val DAIRY = "Dairy"
    private const val BAKING = "Baking"
    private const val PAPER = "Paper goods"
    private const val CLEANING = "Cleaning"

    private val products = listOf(
        P("House Blend Coffee", "250 g", COFFEE, 845, 64, 20, about = "Medium roast, whole beans."),
        P("House Blend Coffee", "1 kg", COFFEE, 2960, 38, 12, about = "Medium roast, whole beans."),
        P("Dark Roast Coffee", "250 g", COFFEE, 890, 52, 20, about = "Dark roast, whole beans."),
        P("Dark Roast Coffee", "1 kg", COFFEE, 3120, 9, 12, about = "Dark roast, whole beans."),
        P("Decaf Coffee", "250 g", COFFEE, 975, 27, 10, was = 925, about = "Medium roast, ground."),
        P("Filter Coffee", "500 g", COFFEE, 1380, 41, 15, about = "Light roast, ground."),
        P("Cold Brew Concentrate", "1 l", COFFEE, 1645, 18, 8, about = "Mix one part with seven parts of water."),
        P("Earl Grey Tea", "50 bags", TEA, 620, 46, 15, about = "Black tea with bergamot."),
        P("Green Tea", "50 bags", TEA, 655, 33, 15, was = 595, about = "Steamed green tea."),
        P("Chamomile Tea", "50 bags", TEA, 590, 12, 12, about = "Without caffeine."),
        P("Chai Spice Mix", "500 g", TEA, 1125, 22, 8, about = "Cinnamon, cardamom, ginger and clove."),
        P("Oat Milk", "1 l", DAIRY, 285, 140, 40, about = "Barista type, foams when hot."),
        P("Oat Milk", "6 x 1 l", DAIRY, 1595, 36, 12, about = "Barista type, foams when hot."),
        P("Whole Milk", "2 l", DAIRY, 340, 75, 30, about = "Keep cold."),
        P("Cream", "1 l", DAIRY, 515, 24, 10, was = 475, about = "Keep cold."),
        P("Butter", "500 g", DAIRY, 695, 31, 12, about = "Unsalted."),
        P("Yogurt", "1 kg", DAIRY, 460, 7, 10, about = "Plain."),
        P("Bread Flour", "5 kg", BAKING, 1240, 48, 15, about = "Strong white flour."),
        P("Rye Flour", "5 kg", BAKING, 1365, 19, 10, about = "Whole grain."),
        P("Baker's Yeast", "500 g", BAKING, 735, 26, 10, about = "Dry yeast."),
        P("Cane Sugar", "2 kg", BAKING, 480, 57, 20, about = "Fine crystals."),
        P("Brown Sugar", "2 kg", BAKING, 525, 34, 20, about = "Dark and moist."),
        P("Cocoa Powder", "1 kg", BAKING, 1890, 15, 6, about = "Unsweetened."),
        P("Vanilla Extract", "250 ml", BAKING, 2235, 11, 5, about = "From whole pods."),
        P("Sea Salt", "1 kg", BAKING, 265, 62, 20, about = "Fine."),
        P("Paper Cups", "100 pieces", PAPER, 980, 88, 30, about = "For hot drinks, 250 ml."),
        P("Cup Lids", "100 pieces", PAPER, 560, 92, 30, about = "Fit the 250 ml cups."),
        P("Napkins", "500 pieces", PAPER, 745, 54, 20, about = "White, two layers."),
        P("Paper Bags", "250 pieces", PAPER, 1175, 29, 12, about = "Brown, without handles."),
        P("Cake Boxes", "50 pieces", PAPER, 1420, 16, 10, about = "White, 20 cm."),
        P("Paper Towels", "12 rolls", PAPER, 1660, 23, 10, was = 1540, about = "Two layers."),
        P("Receipt Rolls", "20 rolls", PAPER, 1290, 20, 8, about = "80 mm wide."),
        P("Dish Soap", "5 l", CLEANING, 1315, 28, 10, about = "For hand washing."),
        P("Surface Cleaner", "1 l", CLEANING, 425, 45, 15, about = "Spray bottle."),
        P("Descaler", "1 l", CLEANING, 1150, 14, 6, about = "For coffee machines."),
        P("Cleaning Cloths", "20 pieces", CLEANING, 870, 37, 12, about = "Microfiber."),
        P("Gloves", "100 pieces", CLEANING, 1085, 5, 15, was = 995, about = "Size M."),
        P("Bin Liners", "50 pieces", CLEANING, 790, 42, 15, about = "60 liters."),
    )

    private class O(
        val user: Long, val at: String, val status: String, val address: Int, val shipping: String,
        val terms: Int, val lines: List<Pair<Int, Int>>, val coupon: String = "", val po: String = "",
        val note: String = "", val paid: Boolean = false, val old: Boolean = false,
    )

    private const val DONE = Store.DELIVERED
    private const val SENT = Store.SHIPPED
    private const val OPEN = Store.PROCESSING
    private const val OFF = Store.CANCELLED

    // Lines are product id to quantity. `old` = the order was made before the latest price changes.
    private val orders = listOf(
        O(1, "2026-07-21T09:12", DONE, 1, "Standard", 30, listOf(2 to 6, 26 to 4), paid = true, old = true),
        O(2, "2026-07-24T14:40", DONE, 2, "Standard", 14, listOf(12 to 24, 27 to 3), paid = true, old = true),
        O(5, "2026-07-29T11:05", DONE, 4, "Express", 14, listOf(18 to 3, 20 to 2), paid = true, old = true),
        O(3, "2026-08-03T10:31", DONE, 3, "Standard", 30, listOf(18 to 8, 21 to 5), po = "NG-204", paid = true, old = true),
        O(6, "2026-08-05T16:22", DONE, 4, "Pickup", 0, listOf(33 to 2, 36 to 1), old = true),
        O(2, "2026-08-07T08:55", DONE, 2, "Standard", 14, listOf(1 to 12, 8 to 4), paid = true, old = true),
        O(1, "2026-08-11T13:18", DONE, 1, "Express", 30, listOf(7 to 4, 35 to 2), po = "NG-211", paid = true, old = true),
        O(5, "2026-08-13T20:47", DONE, 3, "Standard", 14, listOf(23 to 3, 30 to 4), paid = true, old = true),
        O(3, "2026-08-18T09:40", OFF, 1, "Standard", 14, listOf(31 to 8), old = true),
        O(2, "2026-08-20T15:02", DONE, 2, "Standard", 30, listOf(13 to 5, 26 to 6), po = "RK-118", old = true, paid = true),
        O(1, "2026-08-24T10:09", DONE, 4, "Standard", 30, listOf(4 to 2, 34 to 5), note = "Ring the bell at the gate.", paid = true),
        O(5, "2026-08-27T12:36", DONE, 3, "Express", 14, listOf(18 to 10, 19 to 4), po = "HB-77", paid = true),
        O(3, "2026-08-31T21:15", DONE, 1, "Standard", 30, listOf(9 to 3, 11 to 2), po = "NG-219", paid = true),
        O(2, "2026-09-01T09:20", DONE, 2, "Standard", 14, listOf(12 to 30, 14 to 6), paid = true),
        O(5, "2026-09-02T11:48", OFF, 3, "Standard", 14, listOf(24 to 4, 18 to 5)),
        O(1, "2026-09-02T17:30", DONE, 1, "Standard", 30, listOf(1 to 10, 3 to 8), coupon = "HARVEST10", po = "NG-223"),
        O(3, "2026-09-03T10:05", DONE, 3, "Standard", 14, listOf(20 to 3, 22 to 5), po = "HB-79"),
        O(2, "2026-09-04T19:55", DONE, 2, "Express", 14, listOf(7 to 2, 26 to 3), note = "Leave at the side door."),
        O(5, "2026-09-04T14:10", DONE, 3, "Standard", 14, listOf(16 to 6, 15 to 4)),
        O(1, "2026-09-07T08:42", DONE, 1, "Pickup", 0, listOf(33 to 1, 34 to 3)),
        O(3, "2026-09-09T13:27", SENT, 1, "Standard", 14, listOf(5 to 2, 10 to 3), paid = true),
        O(2, "2026-09-09T16:03", SENT, 2, "Standard", 30, listOf(13 to 5, 2 to 3), po = "RK-121"),
        O(5, "2026-09-10T20:35", SENT, 3, "Standard", 14, listOf(18 to 6, 23 to 2), po = "HB-81", paid = true),
        O(1, "2026-09-11T09:50", SENT, 1, "Standard", 14, listOf(4 to 3, 31 to 2), paid = true),
        O(3, "2026-09-14T12:12", OPEN, 1, "Standard", 30, listOf(28 to 4, 30 to 2), po = "NG-227"),
        O(2, "2026-09-14T20:30", OPEN, 2, "Standard", 14, listOf(8 to 6, 21 to 2), note = "Call before delivery.", paid = true),
        O(5, "2026-09-15T10:44", OPEN, 3, "Standard", 30, listOf(18 to 4, 20 to 3, 24 to 1), po = "HB-82", paid = true),
        O(2, "2026-09-15T15:26", OPEN, 2, "Express", 14, listOf(1 to 5, 12 to 12), paid = true),
    )

    fun fill(db: SQLiteDatabase) {
        user(db, 1, "Dana Reyes", "dana@northgate.example", Store.ADMIN, "555-0101", 0)
        user(db, 2, "Marco Bell", "marco@northgate.example", Store.MEMBER, "555-0102", 150000)
        user(db, 3, "Priya Shah", "priya@northgate.example", Store.MEMBER, "555-0103", 90000)
        user(db, 4, "Tomas Lind", "tomas@northgate.example", Store.VIEWER, "555-0104", 0)
        user(db, 5, "Grace Okafor", "grace@northgate.example", Store.MEMBER, "555-0105", 120000)
        user(db, 6, "Leo Hart", "leo@northgate.example", Store.MEMBER, "555-0106", 60000, active = 0)

        address(db, 1, "Main Café", "12 Harbor Street", "Northgate", "555-0140 ext. 2", 1)
        address(db, 2, "Riverside Kiosk", "4 Mill Lane", "Easton", "555-0141 ext. 3", 0)
        address(db, 3, "Hilltop Bakery", "88 Summit Road", "Westbrook", "555-0142 ext. 4", 0)
        address(db, 4, "Old Depot", "3 Canal Yard", "Easton", "555-0143 ext. 5", 0)

        products.forEachIndexed { i, p ->
            db.exec(
                "INSERT INTO products VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                i + 1L, "CW-P${101 + i}", p.family, "${p.family} ${p.size}", p.category, p.cents, p.was,
                if (p.was != p.cents) "2026-08-21" else "", p.stock, p.reorder, p.about,
                LocalDate.of(2026, 1 + i % 6, 3 + i % 20).toString(),
            )
        }
        orders.sortedBy { it.at }.forEachIndexed { i, o -> order(db, 1021L + i, o) }
        listOf(2, 26, 12).forEachIndexed { i, p -> db.exec("INSERT INTO saved_items VALUES (1,?,?)", p, i + 1) }
        listOf(1, 13, 27, 29).forEachIndexed { i, p -> db.exec("INSERT INTO saved_items VALUES (2,?,?)", p, i + 1) }
        listOf(18, 20, 22).forEachIndexed { i, p -> db.exec("INSERT INTO saved_items VALUES (3,?,?)", p, i + 1) }
    }

    private fun user(
        db: SQLiteDatabase, id: Long, name: String, email: String, role: String, phone: String,
        limit: Long, active: Int = 1,
    ) = db.exec("INSERT INTO users VALUES (?,?,?,?,?,?,?,1,1)", id, name, email, role, active, phone, limit)

    private fun address(
        db: SQLiteDatabase, id: Long, label: String, street: String, city: String, phone: String, default: Int,
    ) = db.exec("INSERT INTO addresses VALUES (?,?,?,?,?,?,0)", id, label, street, city, phone, default)

    private fun order(db: SQLiteDatabase, id: Long, o: O) {
        val lines = o.lines.map { (number, quantity) ->
            val p = products[number - 1]
            PricedLine(number.toLong(), "${p.family} ${p.size}", if (o.old) p.was else p.cents, quantity)
        }
        val at = LocalDateTime.parse(o.at)
        val volume = lines.sumOf { if (it.quantity >= Pricing.VOLUME_FROM) Pricing.share(it.totalCents, Pricing.VOLUME_PERCENT) else 0 }
        val items = lines.sumOf { it.totalCents }
        val coupon = Pricing.coupon(o.coupon)?.let { Pricing.share(items - volume, it.percent) } ?: 0
        val goods = items - volume - coupon
        val shipping = Pricing.shippingCents(o.shipping, goods)
        val tax = Pricing.share(goods, Pricing.TAX_PERCENT)
        val label = listOf("Main Café", "Riverside Kiosk", "Hilltop Bakery", "Old Depot")[o.address - 1]
        val text = listOf("12 Harbor Street, Northgate", "4 Mill Lane, Easton", "88 Summit Road, Westbrook", "3 Canal Yard, Easton")[o.address - 1]
        db.exec(
            "INSERT INTO orders VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)",
            id, o.user, o.status, Clock.millis(at),
            Clock.addWorkingDays(at.toLocalDate(), Pricing.workingDays(o.shipping)).toString(),
            o.address, label, text, o.shipping, o.terms, o.po, o.note, o.coupon,
            items, volume, coupon, shipping, tax, goods + shipping + tax,
        )
        lines.forEachIndexed { i, l ->
            db.exec("INSERT INTO order_lines VALUES (?,?,?,?,?,?,0)", id, l.productId, l.name, l.priceCents, l.quantity, i + 1)
        }
        if (o.terms > 0 && o.status != OFF) {
            db.exec("INSERT INTO invoices VALUES (?,?,?)", id, at.toLocalDate().plusDays(o.terms.toLong()).toString(), if (o.paid) 1 else 0)
        }
    }
}
