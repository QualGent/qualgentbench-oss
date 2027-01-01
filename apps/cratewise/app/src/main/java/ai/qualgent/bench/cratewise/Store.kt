package ai.qualgent.bench.cratewise

import android.content.Context
import android.database.Cursor
import android.database.sqlite.SQLiteDatabase
import java.time.LocalDate
import java.time.LocalTime

data class User(
    val id: Long, val name: String, val email: String, val role: String, val active: Boolean,
    val phone: String, val limitCents: Long, val orderUpdates: Boolean, val invoiceReminders: Boolean,
)

data class Product(
    val id: Long, val sku: String, val family: String, val name: String, val category: String,
    val priceCents: Long, val previousPriceCents: Long, val priceChangedOn: String, val stock: Int,
    val reorderLevel: Int, val about: String, val addedOn: LocalDate,
)

data class Address(
    val id: Long, val label: String, val street: String, val city: String, val phone: String, val isDefault: Boolean,
) {
    val text: String get() = "$street, $city"
}

data class Draft(
    val addressId: Long, val shipping: String, val shippingCents: Long, val termsDays: Int,
    val poNumber: String, val note: String, val coupon: String,
)

data class OrderLine(
    val productId: Long, val name: String, val priceCents: Long, val quantity: Int, val refunded: Int,
)

data class Order(
    val id: Long, val userId: Long, val buyer: String, val status: String, val placedAt: Long,
    val arrivesOn: LocalDate, val addressLabel: String, val addressText: String, val shipping: String,
    val termsDays: Int, val poNumber: String, val note: String, val coupon: String, val itemsCents: Long,
    val volumeCents: Long, val couponCents: Long, val shippingCents: Long, val taxCents: Long,
    val totalCents: Long, val refundedCents: Long,
) {
    val number: String get() = "CW-$id"
    val placedOn: LocalDate get() = Clock.dateOf(placedAt)
}

data class Invoice(val order: Order, val dueOn: LocalDate, val paid: Boolean)

data class Message(val title: String, val body: String, val sentAt: Long)

/** All data and all rules of the app. The screens only read from here and call it. */
object Store {
    const val ADMIN = "Admin"
    const val MEMBER = "Member"
    const val VIEWER = "Viewer"

    const val WAITING = "Waiting for approval"
    const val PROCESSING = "Processing"
    const val SHIPPED = "Shipped"
    const val DELIVERED = "Delivered"
    const val CANCELLED = "Cancelled"
    const val REFUNDED = "Refunded"
    val STATUSES = listOf(WAITING, PROCESSING, SHIPPED, DELIVERED, CANCELLED, REFUNDED)

    const val CODE_MINUTES = 10
    const val CODE_TRIES = 3

    private lateinit var db: SQLiteDatabase

    fun open(context: Context) {
        db = Db(context).writableDatabase
        loadCarts()
    }

    private fun <T> change(block: () -> T): T {
        db.beginTransaction()
        try {
            return block().also { db.setTransactionSuccessful() }
        } finally {
            db.endTransaction()
        }
    }

    // ── sign-in ───────────────────────────────────────────────────────────────

    fun signedIn(): User? = user(db.long("SELECT user_id FROM accounts WHERE signed_in=1"))

    fun user(id: Long): User? = users("WHERE id=$id").firstOrNull()

    fun userByEmail(email: String): User? = users("").firstOrNull { it.email.equals(email.trim(), ignoreCase = true) }

    fun team(): List<User> = users("ORDER BY name")

    private fun users(rest: String): List<User> = db.list("SELECT * FROM users $rest") {
        User(
            it.long("id"), it.text("name"), it.text("email"), it.text("role"), it.flag("active"), it.text("phone"),
            it.long("limit_cents"), it.flag("order_updates"), it.flag("invoice_reminders"),
        )
    }

    /** Sends a code to the Messages screen. Returns an error text, or null. */
    fun sendCode(email: String): String? {
        val user = userByEmail(email) ?: return "No account uses this email."
        if (!user.active) return "This account is not active. Ask an admin."
        val serial = db.long("SELECT serial FROM codes WHERE email=?", user.email) + 1
        val code = codeFor(user.id, serial)
        db.exec("REPLACE INTO codes VALUES (?,?,?,0,?)", user.email, code, Clock.nowMillis(), serial)
        message(user.email, "Sign-in code", "Your Cratewise code is $code. It is valid for $CODE_MINUTES minutes.")
        return null
    }

    /** The same account and the same request number always give the same code. */
    private fun codeFor(userId: Long, serial: Long): String =
        (100000 + (userId * 263459 + serial * 318137) % 900000).toString()

    /** Signs in with the last code that was sent. Returns an error text, or null. */
    fun verifyCode(email: String, typed: String): String? {
        val user = userByEmail(email) ?: return "No account uses this email."
        val code = db.list("SELECT * FROM codes WHERE email=?", user.email) {
            Triple(it.text("code"), it.long("sent_at"), it.int("wrong"))
        }.firstOrNull()
        if (code == null || code.first.isEmpty()) return "Ask for a code first."
        if (code.third >= CODE_TRIES) return "Too many wrong codes. Ask for a new code."
        if (Clock.nowMillis() - code.second > CODE_MINUTES * 60_000L) return "This code is too old. Ask for a new code."
        if (typed.trim() != code.first) {
            db.exec("UPDATE codes SET wrong=wrong+1 WHERE email=?", user.email)
            val left = CODE_TRIES - code.third - 1
            return if (left == 0) "Too many wrong codes. Ask for a new code."
            else "Wrong code. You have $left ${if (left == 1) "try" else "tries"} left."
        }
        db.exec("UPDATE codes SET code='' WHERE email=?", user.email)
        switchTo(user.id)
        return null
    }

    fun switchTo(userId: Long) = change {
        db.exec("UPDATE accounts SET signed_in=0")
        db.exec("REPLACE INTO accounts VALUES (?,1)", userId)
    }

    fun signOut() = db.exec("DELETE FROM accounts WHERE signed_in=1")

    /** The accounts that signed in on this phone and did not sign out. */
    fun knownAccounts(): List<User> = users("WHERE active=1 AND id IN (SELECT user_id FROM accounts) ORDER BY name")

    fun messages(email: String): List<Message> =
        db.list("SELECT * FROM messages WHERE email=? ORDER BY id DESC", email) {
            Message(it.text("title"), it.text("body"), it.long("sent_at"))
        }

    private fun message(email: String, title: String, body: String) =
        db.exec("INSERT INTO messages (email,title,body,sent_at) VALUES (?,?,?,?)", email, title, body, Clock.nowMillis())

    // ── account and team ──────────────────────────────────────────────────────

    fun savePhone(userId: Long, phone: String) {
        if (QgbFlags.on("phone-save-stops-updates")) {
            QgbFlags.fired("phone-save-stops-updates")
            db.exec("UPDATE users SET phone=?, order_updates=0 WHERE id=?", phone, userId)
        } else {
            db.exec("UPDATE users SET phone=? WHERE id=?", phone, userId)
        }
    }

    fun setOrderUpdates(userId: Long, on: Boolean) =
        db.exec("UPDATE users SET order_updates=? WHERE id=?", if (on) 1 else 0, userId)

    fun setInvoiceReminders(userId: Long, on: Boolean) =
        db.exec("UPDATE users SET invoice_reminders=? WHERE id=?", if (on) 1 else 0, userId)

    fun setLimit(by: User, member: User, cents: Long) = change {
        if (QgbFlags.on("limit-change-hits-role")) {
            QgbFlags.fired("limit-change-hits-role")
            db.exec("UPDATE users SET limit_cents=? WHERE role=?", cents, member.role)
        } else {
            db.exec("UPDATE users SET limit_cents=? WHERE id=?", cents, member.id)
        }
        log(by, "Set the monthly limit of ${member.name} to ${money(cents)}")
    }

    fun setRole(by: User, member: User, role: String) = change {
        db.exec("UPDATE users SET role=? WHERE id=?", role, member.id)
        log(by, "Made ${member.name} a $role")
    }

    fun setActive(by: User, member: User, active: Boolean) = change {
        db.exec("UPDATE users SET active=? WHERE id=?", if (active) 1 else 0, member.id)
        if (!active) db.exec("DELETE FROM accounts WHERE user_id=?", member.id)
        log(by, if (active) "Activated ${member.name}" else "Deactivated ${member.name}")
    }

    fun invite(by: User, name: String, email: String, role: String, limitCents: Long) = change {
        db.exec(
            "INSERT INTO users (name,email,role,active,phone,limit_cents,order_updates,invoice_reminders) VALUES (?,?,?,1,'',?,1,1)",
            name, email, role, limitCents,
        )
        log(by, "Invited $name as $role")
    }

    private fun log(by: User, text: String) =
        db.exec("INSERT INTO activity (user_id,text,at) VALUES (?,?,?)", by.id, text, Clock.nowMillis())

    /** Newest first: what was done, and by whom. */
    fun activity(): List<Pair<String, String>> =
        db.list("SELECT a.text AS text, u.name AS name FROM activity a JOIN users u ON u.id=a.user_id ORDER BY a.id DESC") {
            it.text("text") to it.text("name")
        }

    // ── products ──────────────────────────────────────────────────────────────

    private fun product(c: Cursor) = Product(
        c.long("id"), c.text("sku"), c.text("family"), c.text("name"), c.text("category"), c.long("price_cents"),
        c.long("previous_price_cents"), c.text("price_changed_on"), c.int("stock"), c.int("reorder_level"),
        c.text("description"), LocalDate.parse(c.text("added_on")),
    )

    fun product(id: Long): Product? = db.list("SELECT * FROM products WHERE id=?", id, row = ::product).firstOrNull()

    fun categories(): List<String> = db.list("SELECT DISTINCT category FROM products ORDER BY category") { it.getString(0) }

    fun products(search: String = "", category: String = "", sort: String = "Name", inStock: Boolean = false): List<Product> {
        val words = search.trim().lowercase().split(Regex("\\s+")).filter { it.isNotEmpty() }
        val found = db.list("SELECT * FROM products ORDER BY id", row = ::product).filter { p ->
            words.all { p.name.lowercase().contains(it) } &&
                (category.isEmpty() || p.category == category) && (!inStock || p.stock > 0)
        }
        return when (sort) {
            "Lowest price" -> found.sortedWith(compareBy({ it.priceCents }, { it.name }))
            "Highest price" -> found.sortedWith(compareBy({ -it.priceCents }, { it.name }))
            else -> found.sortedWith(compareBy({ it.family }, { it.priceCents }))
        }
    }

    fun lowStock(): List<Product> = products().filter { it.stock <= it.reorderLevel }

    fun adjustStock(by: User, product: Product, stock: Int) = change {
        db.exec("UPDATE products SET stock=? WHERE id=?", stock, product.id)
        log(by, "Set the stock of ${product.name} to $stock")
    }

    fun setReorderLevel(by: User, product: Product, level: Int) = change {
        db.exec("UPDATE products SET reorder_level=? WHERE id=?", level, product.id)
        log(by, "Set the reorder level of ${product.name} to $level")
    }

    /** Units of a product in the orders that are not shipped yet. */
    fun openUnits(productId: Long): Int = db.long(
        "SELECT SUM(l.quantity) FROM order_lines l JOIN orders o ON o.id=l.order_id WHERE l.product_id=? AND o.status IN (?,?)",
        productId, WAITING, PROCESSING,
    ).toInt()

    private fun takeStock(line: PricedLine) {
        if (QgbFlags.on("order-takes-stock-of-other-size")) {
            val family = product(line.productId)?.family ?: ""
            if (db.long("SELECT COUNT(*) FROM products WHERE family=?", family) > 1) {
                QgbFlags.fired("order-takes-stock-of-other-size")
                db.exec("UPDATE products SET stock=MAX(0, stock-?) WHERE family=?", line.quantity, family)
                return
            }
        }
        db.exec("UPDATE products SET stock=MAX(0, stock-?) WHERE id=?", line.quantity, line.productId)
    }

    // ── saved list ────────────────────────────────────────────────────────────

    fun saved(userId: Long): List<Product> = db.list(
        "SELECT p.* FROM saved_items s JOIN products p ON p.id=s.product_id WHERE s.user_id=? ORDER BY s.position",
        userId, row = ::product,
    )

    fun isSaved(userId: Long, productId: Long): Boolean =
        db.long("SELECT COUNT(*) FROM saved_items WHERE user_id=? AND product_id=?", userId, productId) > 0

    fun save(userId: Long, productId: Long) = db.exec(
        "INSERT OR IGNORE INTO saved_items SELECT ?,?,COALESCE(MAX(position),0)+1 FROM saved_items WHERE user_id=?",
        userId, productId, userId,
    )

    fun unsave(userId: Long, productId: Long) =
        db.exec("DELETE FROM saved_items WHERE user_id=? AND product_id=?", userId, productId)

    // ── cart ──────────────────────────────────────────────────────────────────

    /** Runs once at each start of the app. */
    private fun loadCarts() {
        if (QgbFlags.on("restart-caps-quantities")) {
            if (db.long("SELECT COUNT(*) FROM cart_items WHERE quantity>9") > 0) {
                QgbFlags.fired("restart-caps-quantities")
                db.exec("UPDATE cart_items SET quantity=9 WHERE quantity>9")
            }
        }
    }

    fun cart(userId: Long): List<PricedLine> = db.list(
        "SELECT c.product_id AS product_id, p.name AS name, c.price_cents AS price_cents, c.quantity AS quantity " +
            "FROM cart_items c JOIN products p ON p.id=c.product_id WHERE c.user_id=? ORDER BY c.position",
        userId,
    ) { PricedLine(it.long("product_id"), it.text("name"), it.long("price_cents"), it.int("quantity")) }

    fun cartLines(userId: Long): Int = cart(userId).size

    fun addToCart(userId: Long, product: Product, quantity: Int, priceCents: Long = product.priceCents) = change {
        val there = db.long("SELECT quantity FROM cart_items WHERE user_id=? AND product_id=?", userId, product.id)
        if (there > 0) {
            setQuantity(userId, product.id, there.toInt() + quantity)
        } else {
            val position = db.long("SELECT MAX(position) FROM cart_items WHERE user_id=?", userId) + 1
            db.exec("INSERT INTO cart_items VALUES (?,?,?,?,?)", userId, product.id, priceCents, quantity, position)
        }
    }

    fun setQuantity(userId: Long, productId: Long, quantity: Int) =
        db.exec("UPDATE cart_items SET quantity=? WHERE user_id=? AND product_id=?", quantity, userId, productId)

    fun removeFromCart(userId: Long, productId: Long) = change {
        val lines = cart(userId)
        db.exec("DELETE FROM cart_items WHERE user_id=? AND product_id=?", userId, productId)
        if (QgbFlags.on("cart-remove-resets-next-line")) {
            val next = lines.getOrNull(lines.indexOfFirst { it.productId == productId } + 1)
            if (next != null && next.quantity > 1) {
                QgbFlags.fired("cart-remove-resets-next-line")
                setQuantity(userId, next.productId, 1)
            }
        }
    }

    // ── checkout ──────────────────────────────────────────────────────────────

    fun draft(userId: Long): Draft {
        db.exec(
            "INSERT OR IGNORE INTO drafts SELECT ?,id,'Standard',-1,14,'','','' FROM addresses WHERE is_default=1 AND deleted=0",
            userId,
        )
        return db.list("SELECT * FROM drafts WHERE user_id=?", userId) {
            Draft(
                it.long("address_id"), it.text("shipping"), it.long("shipping_cents"), it.int("terms_days"),
                it.text("po_number"), it.text("note"), it.text("coupon"),
            )
        }.first()
    }

    fun setDraftAddress(userId: Long, addressId: Long) =
        db.exec("UPDATE drafts SET address_id=? WHERE user_id=?", addressId, userId)

    fun setDraftShipping(userId: Long, method: String) {
        var fixedCents = -1L
        if (QgbFlags.on("pickup-keeps-express-fee")) {
            if (draft(userId).shipping == Pricing.EXPRESS && method == Pricing.PICKUP) {
                QgbFlags.fired("pickup-keeps-express-fee")
                fixedCents = Pricing.EXPRESS_CENTS
            }
        }
        db.exec("UPDATE drafts SET shipping=?, shipping_cents=? WHERE user_id=?", method, fixedCents, userId)
    }

    fun setDraftTerms(userId: Long, days: Int) =
        db.exec("UPDATE drafts SET terms_days=? WHERE user_id=?", days, userId)

    fun setDraftPoNumber(userId: Long, text: String) =
        db.exec("UPDATE drafts SET po_number=? WHERE user_id=?", text, userId)

    fun setDraftNote(userId: Long, text: String) =
        db.exec("UPDATE drafts SET note=? WHERE user_id=?", text, userId)

    /** Returns an error text, or null when the coupon is on the order. */
    fun applyCoupon(userId: Long, typed: String): String? {
        val coupon = Pricing.coupon(typed.trim().uppercase()) ?: return "This coupon does not exist."
        if (Clock.today().isAfter(coupon.lastDay)) return "${coupon.code} ended on ${Clock.day(coupon.lastDay)}."
        val totals = Pricing.totals(cart(userId), "", draft(userId).shipping)
        if (totals.goodsCents < coupon.minimumCents) return "${coupon.code} needs goods of ${money(coupon.minimumCents)} or more."
        if (QgbFlags.on("coupon-clears-note") && draft(userId).note.isNotEmpty()) {
            QgbFlags.fired("coupon-clears-note")
            db.exec("UPDATE drafts SET coupon=?, note='' WHERE user_id=?", coupon.code, userId)
        } else {
            db.exec("UPDATE drafts SET coupon=? WHERE user_id=?", coupon.code, userId)
        }
        return null
    }

    fun removeCoupon(userId: Long) = db.exec("UPDATE drafts SET coupon='' WHERE user_id=?", userId)

    fun totals(userId: Long): Totals {
        val draft = draft(userId)
        val totals = Pricing.totals(cart(userId), draft.coupon, draft.shipping)
        return if (draft.shippingCents >= 0) totals.copy(shippingCents = draft.shippingCents) else totals
    }

    fun arrival(method: String): LocalDate = Clock.addWorkingDays(Clock.today(), Pricing.workingDays(method))

    /** Called when the screen is built again after the phone was turned. */
    fun restoreDraft(userId: Long) {
        if (QgbFlags.on("rotation-resets-shipping")) {
            if (draft(userId).shipping != Pricing.STANDARD) {
                QgbFlags.fired("rotation-resets-shipping")
                db.exec("UPDATE drafts SET shipping='Standard', shipping_cents=-1 WHERE user_id=?", userId)
            }
        }
    }

    /** Makes an order of the cart and returns its id. */
    fun placeOrder(user: User): Long = change {
        val draft = draft(user.id)
        val lines = cart(user.id)
        val totals = totals(user.id)
        val address = address(draft.addressId)!!
        val id = db.long("SELECT MAX(id) FROM orders") + 1
        var poNumber = draft.poNumber
        if (QgbFlags.on("order-drops-po-number-with-note") && poNumber.isNotEmpty() && draft.note.isNotEmpty()) {
            QgbFlags.fired("order-drops-po-number-with-note")
            poNumber = ""
        }
        val overLimit = user.role == MEMBER && spentThisMonth(user.id) + totals.totalCents > user.limitCents
        db.exec(
            "INSERT INTO orders VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)",
            id, user.id, if (overLimit) WAITING else PROCESSING, Clock.nowMillis(), arrival(draft.shipping).toString(),
            address.id, address.label, address.text, draft.shipping, draft.termsDays, poNumber, draft.note,
            if (totals.couponCents > 0) draft.coupon else "", totals.itemsCents, totals.volumeCents,
            totals.couponCents, totals.shippingCents, totals.taxCents, totals.totalCents,
        )
        lines.forEachIndexed { i, line ->
            db.exec("INSERT INTO order_lines VALUES (?,?,?,?,?,?,0)", id, line.productId, line.name, line.priceCents, line.quantity, i + 1)
            takeStock(line)
        }
        if (draft.termsDays > 0) {
            db.exec("INSERT INTO invoices VALUES (?,?,0)", id, Clock.today().plusDays(draft.termsDays.toLong()).toString())
        }
        db.exec("DELETE FROM cart_items WHERE user_id=?", user.id)
        db.exec("DELETE FROM drafts WHERE user_id=?", user.id)
        if (QgbFlags.on("next-order-copies-note") && draft.note.isNotEmpty()) {
            QgbFlags.fired("next-order-copies-note")
            draft(user.id)
            setDraftNote(user.id, draft.note)
        }
        if (user.orderUpdates) message(user.email, "Order CW-$id", "Your order CW-$id of ${money(totals.totalCents)} is placed.")
        log(user, "Placed order CW-$id")
        id
    }

    // ── addresses ─────────────────────────────────────────────────────────────

    fun addresses(): List<Address> = db.list("SELECT * FROM addresses WHERE deleted=0 ORDER BY id") {
        Address(it.long("id"), it.text("label"), it.text("street"), it.text("city"), it.text("phone"), it.flag("is_default"))
    }

    fun address(id: Long): Address? = addresses().firstOrNull { it.id == id } ?: addresses().firstOrNull { it.isDefault }

    fun addAddress(label: String, street: String, city: String, phone: String) = db.exec(
        "INSERT INTO addresses (label,street,city,phone,is_default,deleted) VALUES (?,?,?,?,0,0)", label, street, city, phone,
    )

    fun updateAddress(id: Long, label: String, street: String, city: String, phone: String) = change {
        db.exec("UPDATE addresses SET label=?, street=?, city=?, phone=? WHERE id=?", label, street, city, phone, id)
        if (QgbFlags.on("address-edit-moves-default") && address(id)?.isDefault == false) {
            QgbFlags.fired("address-edit-moves-default")
            makeDefault(id)
        }
    }

    fun makeDefault(id: Long) = db.exec("UPDATE addresses SET is_default=(id=?)", id)

    fun deleteAddress(id: Long) = change {
        db.exec("UPDATE addresses SET deleted=1 WHERE id=?", id)
        if (QgbFlags.on("address-delete-removes-orders")) {
            val gone = "(SELECT id FROM orders WHERE address_id=$id AND status='$DELIVERED')"
            if (db.long("SELECT COUNT(*) FROM $gone") > 0) {
                QgbFlags.fired("address-delete-removes-orders")
                db.exec("DELETE FROM invoices WHERE order_id IN $gone")
                db.exec("DELETE FROM order_lines WHERE order_id IN $gone")
                db.exec("DELETE FROM orders WHERE id IN $gone")
            }
        }
    }

    // ── orders ────────────────────────────────────────────────────────────────

    private const val ORDERS = "SELECT o.*, u.name AS buyer FROM orders o JOIN users u ON u.id=o.user_id"

    private fun order(c: Cursor) = Order(
        c.long("id"), c.long("user_id"), c.text("buyer"), c.text("status"), c.long("placed_at"),
        LocalDate.parse(c.text("arrives_on")), c.text("address_label"), c.text("address_text"), c.text("shipping"),
        c.int("terms_days"), c.text("po_number"), c.text("note"), c.text("coupon"), c.long("items_cents"),
        c.long("volume_cents"), c.long("coupon_cents"), c.long("shipping_cents"), c.long("tax_cents"),
        c.long("total_cents"), c.long("refunded_cents"),
    )

    fun order(id: Long): Order? = db.list("$ORDERS WHERE o.id=?", id, row = ::order).firstOrNull()

    fun lines(orderId: Long): List<OrderLine> =
        db.list("SELECT * FROM order_lines WHERE order_id=? ORDER BY position", orderId) {
            OrderLine(it.long("product_id"), it.text("name"), it.long("price_cents"), it.int("quantity"), it.int("refunded"))
        }

    /** A member sees their own orders. Admins and viewers see the orders of the whole team. */
    fun orders(user: User, status: String = "", search: String = ""): List<Order> {
        var own = user.role == MEMBER
        if (QgbFlags.on("status-filter-shows-team-orders") && own && status.isNotEmpty()) {
            QgbFlags.fired("status-filter-shows-team-orders")
            own = false
        }
        val matching = search.trim().let { if (it.isEmpty()) null else idsMatching(it) }
        return db.list("$ORDERS ORDER BY o.id DESC", row = ::order).filter {
            (!own || it.userId == user.id) && (status.isEmpty() || it.status == status) &&
                (matching == null || it.id in matching)
        }
    }

    /** The orders whose number or one of whose products contains [text]. */
    private fun idsMatching(text: String): Set<Long> {
        val number = text.uppercase().removePrefix("CW-")
        if (QgbFlags.on("order-search-apostrophe-crash")) {
            if ('\'' in text) QgbFlags.fired("order-search-apostrophe-crash")
            return db.list("SELECT DISTINCT order_id FROM order_lines WHERE name LIKE '%$text%' OR order_id LIKE '%$number%'") {
                it.getLong(0)
            }.toSet()
        }
        return db.list("SELECT DISTINCT order_id FROM order_lines WHERE name LIKE ? OR order_id LIKE ?", "%$text%", "%$number%") {
            it.getLong(0)
        }.toSet()
    }

    /** What an order has cost so far: its total without the refunds, or nothing when it was cancelled. */
    private fun cost(order: Order): Long = if (order.status == CANCELLED) 0 else order.totalCents - order.refundedCents

    private fun monthOrders(userId: Long?): List<Order> = db.list(ORDERS, row = ::order).filter {
        (userId == null || it.userId == userId) &&
            it.placedOn.year == Clock.today().year && it.placedOn.month == Clock.today().month
    }

    /** The cost of this month's orders of one person, or of the whole team. */
    fun spentThisMonth(userId: Long? = null): Long = monthOrders(userId).sumOf { cost(it) }

    fun ordersThisMonth(userId: Long?): Int = monthOrders(userId).count { it.status != CANCELLED }

    /** The same amount, for the Home screen. */
    fun spentForHome(userId: Long?): Long {
        if (QgbFlags.on("home-spent-skips-today")) {
            val startOfToday = Clock.millis(Clock.today().atTime(LocalTime.MIDNIGHT))
            val (today, before) = monthOrders(userId).partition { it.placedAt >= startOfToday }
            if (today.isNotEmpty()) QgbFlags.fired("home-spent-skips-today")
            return before.sumOf { cost(it) }
        }
        return spentThisMonth(userId)
    }

    fun mayCancel(user: User, order: Order): Boolean =
        (order.status == PROCESSING || order.status == WAITING) &&
            (user.role == ADMIN || (user.role == MEMBER && order.userId == user.id))

    fun cancelOrder(by: User, order: Order) = change {
        db.exec("UPDATE orders SET status=? WHERE id=?", CANCELLED, order.id)
        db.exec("DELETE FROM invoices WHERE order_id=?", order.id)
        for ((i, line) in lines(order.id).withIndex()) {
            if (QgbFlags.on("cancel-restocks-first-line-only")) {
                if (i > 0) {
                    QgbFlags.fired("cancel-restocks-first-line-only")
                    break
                }
            }
            db.exec("UPDATE products SET stock=stock+? WHERE id=?", line.quantity, line.productId)
        }
        log(by, "Cancelled order ${order.number}")
    }

    fun approveOrder(by: User, order: Order) = change {
        db.exec("UPDATE orders SET status=? WHERE id=?", PROCESSING, order.id)
        log(by, "Approved order ${order.number}")
    }

    fun shipOrder(by: User, order: Order) = change {
        db.exec("UPDATE orders SET status=? WHERE id=?", SHIPPED, order.id)
        log(by, "Shipped order ${order.number}")
    }

    fun deliverOrder(by: User, order: Order) = change {
        db.exec("UPDATE orders SET status=? WHERE id=?", DELIVERED, order.id)
        log(by, "Delivered order ${order.number}")
    }

    /** Money back for [units] (product id to quantity): the goods after discounts, plus their tax. */
    fun refundCents(order: Order, units: Map<Long, Int>): Long {
        val goods = lines(order.id).sumOf { it.priceCents * (units[it.productId] ?: 0) }
        if (order.itemsCents == 0L) return 0
        val paid = order.itemsCents - order.volumeCents - order.couponCents
        val share = (goods * paid * 2 + order.itemsCents) / (order.itemsCents * 2)
        return share + Pricing.share(share, Pricing.TAX_PERCENT)
    }

    fun refund(by: User, order: Order, units: Map<Long, Int>) = change {
        val cents = refundCents(order, units)
        units.forEach { (productId, quantity) ->
            db.exec("UPDATE order_lines SET refunded=refunded+? WHERE order_id=? AND product_id=?", quantity, order.id, productId)
        }
        db.exec("UPDATE orders SET refunded_cents=refunded_cents+? WHERE id=?", cents, order.id)
        if (lines(order.id).all { it.refunded == it.quantity }) {
            db.exec("UPDATE orders SET status=? WHERE id=?", REFUNDED, order.id)
        }
        log(by, "Refunded ${money(cents)} of order ${order.number}")
    }

    /** Puts the products of an old order in the cart, at the prices of today. */
    fun reorder(user: User, order: Order) {
        for (line in lines(order.id)) {
            val product = product(line.productId) ?: continue
            if (QgbFlags.on("reorder-keeps-old-price") && line.priceCents != product.priceCents) {
                QgbFlags.fired("reorder-keeps-old-price")
                addToCart(user.id, product, line.quantity, line.priceCents)
            } else {
                addToCart(user.id, product, line.quantity)
            }
        }
    }

    // ── invoices ──────────────────────────────────────────────────────────────

    fun invoices(user: User, paid: Boolean): List<Invoice> = db.list("SELECT * FROM invoices") {
        Triple(it.long("order_id"), LocalDate.parse(it.text("due_on")), it.flag("paid"))
    }.mapNotNull { (id, due, isPaid) -> order(id)?.let { Invoice(it, due, isPaid) } }
        .filter { it.paid == paid && (user.role != MEMBER || it.order.userId == user.id) }
        .sortedWith(compareBy({ it.dueOn }, { it.order.id }))

    fun invoice(orderId: Long): Invoice? = db.list("SELECT * FROM invoices WHERE order_id=?", orderId) {
        LocalDate.parse(it.text("due_on")) to it.flag("paid")
    }.firstOrNull()?.let { (due, paid) -> Invoice(order(orderId)!!, due, paid) }

    fun markPaid(by: User, invoice: Invoice) = change {
        db.exec("UPDATE invoices SET paid=1 WHERE order_id=?", invoice.order.id)
        if (QgbFlags.on("invoice-paid-pays-same-day")) {
            val others = db.long("SELECT COUNT(*) FROM invoices WHERE due_on=? AND paid=0", invoice.dueOn)
            if (others > 0) {
                QgbFlags.fired("invoice-paid-pays-same-day")
                db.exec("UPDATE invoices SET paid=1 WHERE due_on=?", invoice.dueOn.toString())
            }
        }
        log(by, "Marked the invoice of ${invoice.order.number} as paid")
    }

    /** "Due in 9 days", "Due today", "3 days late". */
    fun dueText(due: LocalDate): String {
        var days = Clock.daysUntil(due)
        if (QgbFlags.on("due-days-off-across-months")) {
            val today = Clock.today()
            if (days > 0 && due.month != today.month) {
                // Every month is counted with 31 days.
                val counted = (due.monthValue - today.monthValue) * 31 + due.dayOfMonth - today.dayOfMonth
                if (counted != days) QgbFlags.fired("due-days-off-across-months")
                days = counted
            }
        }
        return when {
            days == 0 -> "Due today"
            days == 1 -> "Due in 1 day"
            days > 1 -> "Due in $days days"
            days == -1 -> "1 day late"
            else -> "${-days} days late"
        }
    }

    // ── report ────────────────────────────────────────────────────────────────

    class Report(val categories: List<Share>, val products: List<Pair<String, Long>>, val totalCents: Long, val orders: Int)

    class Share(val category: String, val cents: Long, val tenthsOfPercent: Long)

    /** The goods of one month's orders, before coupons, delivery and tax, without cancelled orders. */
    fun report(year: Int, month: Int): Report {
        val all = db.list(ORDERS, row = ::order).filter { it.placedOn.year == year && it.placedOn.monthValue == month }
        val counted = all.filter { it.status != CANCELLED }
        val amounts = HashMap<Long, Long>()
        counted.forEach { o -> lines(o.id).forEach { amounts.merge(it.productId, it.priceCents * it.quantity, Long::plus) } }
        val total = amounts.values.sum()
        var base = total
        if (QgbFlags.on("report-share-counts-cancelled")) {
            val cancelled = (all - counted.toSet()).sumOf { it.itemsCents }
            if (cancelled > 0) QgbFlags.fired("report-share-counts-cancelled")
            base += cancelled
        }
        val shares = amounts.entries.groupBy { product(it.key)!!.category }
            .map { (category, sums) -> category to sums.sumOf { it.value } }
            .sortedByDescending { it.second }
            .map { (category, cents) -> Share(category, cents, if (base == 0L) 0 else (cents * 1000 + base / 2) / base) }
        var top = amounts.entries.map { product(it.key)!!.name to it.value }.sortedWith(compareBy({ -it.second }, { it.first }))
        if (QgbFlags.on("top-products-sorted-as-text") && top.isNotEmpty()) {
            val sorted = top.sortedByDescending { money(it.second) }
            if (sorted != top) QgbFlags.fired("top-products-sorted-as-text")
            top = sorted
        }
        return Report(shares, top.take(5), total, counted.size)
    }
}
