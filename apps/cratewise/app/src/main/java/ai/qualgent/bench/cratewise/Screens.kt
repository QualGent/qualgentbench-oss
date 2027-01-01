package ai.qualgent.bench.cratewise

import android.graphics.Color
import android.os.Bundle
import android.text.InputType
import android.widget.LinearLayout
import android.widget.TextView

private fun screen(title: String, build: Page.() -> Unit) = Screen({ title }, build)

private val SCREENS: Map<String, Screen> = mapOf(
    "signin" to screen("Cratewise") { signIn() },
    "inbox" to screen("Messages") { inbox() },
    "home" to screen("Home") { home() },
    "catalog" to screen("Catalog") { catalog() },
    "product" to screen("Product") { product() },
    "saved" to screen("Saved list") { saved() },
    "cart" to screen("Cart") { cart() },
    "checkout_address" to screen("Delivery address") { checkoutAddress() },
    "checkout_shipping" to screen("Shipping") { checkoutShipping() },
    "checkout_terms" to screen("Payment and reference") { checkoutTerms() },
    "checkout_review" to screen("Review order") { checkoutReview() },
    "confirmation" to screen("Order placed") { confirmation() },
    "orders" to screen("Orders") { orders() },
    "order" to Screen({ "Order CW-${it.getLong("id")}" }) { order() },
    "cancel" to screen("Cancel order") { cancel() },
    "refund" to screen("Refund") { refund() },
    "receipt" to screen("Receipt") { receipt() },
    "invoices" to screen("Invoices") { invoices() },
    "addresses" to screen("Addresses") { addresses() },
    "address" to Screen({ if (it.getLong("id") > 0) "Edit address" else "New address" }) { address() },
    "address_delete" to screen("Delete address") { addressDelete() },
    "team" to screen("Team") { team() },
    "member" to screen("Team member") { member() },
    "invite" to screen("Invite") { invite() },
    "report" to screen("Spending report") { report() },
    "activity" to screen("Activity") { activity() },
    "account" to screen("Account") { account() },
    "rules" to screen("Price rules") { rules() },
    "more" to screen("More") { more() },
)

fun screenOf(name: String): Screen = SCREENS.getValue(name)

private const val PAGE_SIZE = 12
private const val NUMBER = InputType.TYPE_CLASS_NUMBER
private const val HIDDEN_PRICE = "hidden for viewers"

private fun count(number: Int, noun: String) = if (number == 1) "1 $noun" else "$number ${noun}s"

private fun units(number: Int) = count(number, "unit")

private fun stockText(p: Product) = "${p.stock} in stock, ${Store.openUnits(p.id)} in open orders"

// ── sign-in ───────────────────────────────────────────────────────────────────

private fun Page.signIn() = with(ui) {
    heading("Sign in")
    hint("Cratewise sends a one-time code to your messages.")
    field("Email", "email", R.id.field_email, type = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_EMAIL_ADDRESS)
    val sent = state.getString("sent")
    button(if (sent == null) "Send code" else "Send a new code") {
        val problem = Store.sendCode(value("email"))
        if (problem == null) {
            state.putString("sent", value("email").trim())
            state.putString("code", "")
        }
        fail(problem)
    }
    if (sent != null) {
        hint("A code was sent to $sent. It is valid for ${Store.CODE_MINUTES} minutes.")
        button("Open messages") { act.open("inbox", "email" to sent) }
        field("Code", "code", R.id.field_code, type = NUMBER)
        button("Sign in") {
            val problem = Store.verifyCode(sent, value("code"))
            if (problem == null) act.root("home") else fail(problem)
        }
    }
    error(value("error"))
}

private fun Page.inbox() = with(ui) {
    val messages = Store.messages(args.getString("email")!!)
    if (messages.isEmpty()) hint("No messages.")
    messages.forEach {
        card {
            text(it.title, bold = true)
            text(it.body)
        }
    }
}

// ── home and menu ─────────────────────────────────────────────────────────────

private fun Page.home() = with(ui) {
    text("Hello, ${user.name}", 18f, bold = true, top = 8)
    hint("${user.role} · ${Clock.weekday(Clock.today())}")
    val month = Clock.month(Clock.today())
    if (seesPrices) {
        val who = if (isAdmin) null else user.id
        card {
            text("${count(Store.ordersThisMonth(who), "order")} in $month, ${money(Store.spentForHome(who))}", bold = true)
            if (!isAdmin) row("Your monthly limit", money(user.limitCents))
        }
        val due = Store.invoices(user, paid = false)
        card(onClick = { act.open("invoices") }) {
            row("Unpaid invoices", "${due.size}", bold = true)
            row("Amount", money(due.sumOf { it.order.totalCents }))
            val late = due.count { Clock.daysUntil(it.dueOn) < 0 }
            if (late > 0) row("Late", "$late")
        }
    }
    val open = Store.orders(user)
    card(onClick = { act.root("orders") }) {
        Store.STATUSES.take(3).forEach { status -> row(status, "${open.count { it.status == status }}") }
    }
    if (isAdmin) {
        card(onClick = { act.open("catalog", "low" to true) }) {
            row("Products with low stock", "${Store.lowStock().size}", bold = true)
        }
    }
}

private fun Page.more() = with(ui) {
    if (user.role != Store.VIEWER) {
        button("Saved list") { act.open("saved") }
        button("Invoices") { act.open("invoices") }
        button("Addresses") { act.open("addresses") }
    }
    if (isAdmin) {
        button("Team") { act.open("team") }
        button("Spending report") { act.open("report") }
        button("Activity") { act.open("activity") }
    }
    button("Price rules") { act.open("rules") }
    button("Messages") { act.open("inbox", "email" to user.email) }
    button("Account") { act.open("account") }
}

private fun Page.rules() = with(ui) {
    heading("Discounts")
    text("A line of ${Pricing.VOLUME_FROM} units or more gets ${Pricing.VOLUME_PERCENT}% off.")
    Pricing.coupons.filter { !Clock.today().isAfter(it.lastDay) }.forEach {
        val minimum = if (it.minimumCents > 0) " for goods of ${money(it.minimumCents)} or more" else ""
        text("${it.code}: ${it.label}$minimum, until ${Clock.day(it.lastDay)}.")
    }
    heading("Tax")
    text("Tax is ${Pricing.TAX_PERCENT}% of the goods after all discounts. Delivery has no tax.")
    heading("Delivery")
    text("Standard: ${money(Pricing.STANDARD_CENTS)}, 5 working days. Free for goods of ${money(Pricing.FREE_FROM_CENTS)} or more after discounts.")
    text("Express: ${money(Pricing.EXPRESS_CENTS)}, 2 working days.")
    text("Pickup: free, 1 working day.")
    heading("Roles")
    text("Admin: sees and manages everything.")
    text("Member: orders up to a monthly limit, and sees only their own orders and invoices.")
    text("Viewer: sees products, stock and orders, but no prices. A viewer changes nothing.")
}

private fun Page.account() = with(ui) {
    text(user.name, 18f, bold = true, top = 8)
    row("Email", user.email)
    row("Role", user.role)
    heading("Contact")
    field("Phone", "phone", R.id.field_phone, user.phone, InputType.TYPE_CLASS_PHONE)
    button("Save phone") {
        Store.savePhone(user.id, value("phone").trim())
        say("The phone number is saved.")
    }
    notice(value("notice"))
    heading("Messages")
    switch("Order updates", R.id.switch_order_updates, user.orderUpdates) {
        Store.setOrderUpdates(user.id, it)
        set("notice", "")
    }
    switch("Invoice reminders", R.id.switch_invoice_reminders, user.invoiceReminders) {
        Store.setInvoiceReminders(user.id, it)
        set("notice", "")
    }
    heading("Accounts on this phone")
    Store.knownAccounts().filter { it.id != user.id }.forEach { other ->
        button("Switch to ${other.name}") {
            Store.switchTo(other.id)
            act.root("home")
        }
    }
    button("Use another account") { act.root("signin") }
    button("Sign out") {
        Store.signOut()
        act.root("signin")
    }
}

// ── catalog ───────────────────────────────────────────────────────────────────

private fun picture(category: String): Int = when (category) {
    "Coffee" -> R.drawable.pic_coffee
    "Tea" -> R.drawable.pic_tea
    "Dairy" -> R.drawable.pic_dairy
    "Baking" -> R.drawable.pic_baking
    "Paper goods" -> R.drawable.pic_paper
    else -> R.drawable.pic_cleaning
}

/** The picture that a list row shows. */
private fun listPicture(category: String): Int {
    if (QgbFlags.on("visual-milk-picture-is-coffee") && category == "Dairy") {
        QgbFlags.fired("visual-milk-picture-is-coffee")
        return R.drawable.pic_coffee
    }
    return picture(category)
}

/** The price that a list row shows. */
private fun listPrice(product: Product): Long {
    if (QgbFlags.on("catalog-shows-previous-price") && product.previousPriceCents != product.priceCents) {
        QgbFlags.fired("catalog-shows-previous-price")
        return product.previousPriceCents
    }
    return product.priceCents
}

private fun Page.catalog() = with(ui) {
    val low = args.getBoolean("low")
    val category = value("category")
    val sort = value("sort").ifEmpty { "Name" }
    val inStock = state.getBoolean("in_stock")
    if (!low) {
        beside {
            field("", "typed", R.id.field_search, hint = "Product")
            button("Search", R.id.button_search) {
                state.putInt("shown", PAGE_SIZE)
                set("search", value("typed"))
            }
        }
        beside {
            button(if (category.isEmpty()) "All categories" else category) { set("menu", if (value("menu") == "category") "" else "category") }
            button("Sort: $sort") { set("menu", if (value("menu") == "sort") "" else "sort") }
        }
        if (value("menu") == "category") {
            (listOf("") + Store.categories()).forEach { name ->
                option(if (name.isEmpty()) "Every category" else name, name == category) {
                    state.putString("menu", "")
                    state.putInt("shown", PAGE_SIZE)
                    set("category", name)
                }
            }
        }
        if (value("menu") == "sort") {
            listOf("Name", "Lowest price", "Highest price").filter { seesPrices || it == "Name" }.forEach { name ->
                option(name, name == sort) {
                    state.putString("menu", "")
                    set("sort", name)
                }
            }
        }
        check("Only products in stock", R.id.check_in_stock, inStock) {
            state.putBoolean("in_stock", it)
            act.refresh()
        }
    }
    val found = if (low) Store.lowStock() else Store.products(value("search"), category, sort, inStock)
    val shown = found.take(maxOf(PAGE_SIZE, state.getInt("shown")))
    hint(if (found.isEmpty()) "No products match." else "Showing ${shown.size} of ${found.size}")
    shown.forEach { p ->
        card(onClick = { act.open("product", "id" to p.id) }) {
            illustrated(listPicture(p.category), 44) {
                text(p.name, 15f, bold = true)
                row("Price", if (seesPrices) money(listPrice(p)) else HIDDEN_PRICE)
                text(stockText(p))
            }
        }
    }
    if (shown.size < found.size) {
        button("Show more") {
            val target = shown.size + PAGE_SIZE
            var count = shown.size
            if (QgbFlags.on("show-more-hangs-on-last-page") && target > found.size) {
                QgbFlags.fired("show-more-hangs-on-last-page")
                // Waits for a full page, and the last page is never full.
                while (count < target) count = minOf(count + 1, found.size)
            }
            count = minOf(target, found.size)
            state.putInt("shown", count)
            act.refresh()
        }
    }
}

private fun Page.product() = with(ui) {
    val p = Store.product(args.getLong("id"))!!
    illustrated(picture(p.category), 40) {
        text(p.name, 18f, bold = true, top = 8)
        hint("${p.sku} · ${p.category}")
    }
    text(p.about)
    when {
        seesPrices -> {
            row("Price", money(p.priceCents), bold = true)
            row("${Pricing.VOLUME_FROM} units or more", "${Pricing.VOLUME_PERCENT}% off")
            if (p.priceChangedOn.isNotEmpty()) hint("New price since ${Clock.day(java.time.LocalDate.parse(p.priceChangedOn))}")
        }
        QgbFlags.on("viewer-sees-product-price") -> {
            QgbFlags.fired("viewer-sees-product-price")
            row("Price", money(p.priceCents), bold = true)
        }
        else -> row("Price", HIDDEN_PRICE)
    }
    text(stockText(p))
    row("In the catalog since", Clock.day(p.addedOn))
    if (user.role != Store.VIEWER) {
        field("Quantity", "quantity", R.id.field_quantity, "1", NUMBER)
        button("Add to cart") {
            val quantity = value("quantity").toIntOrNull() ?: 0
            val inCart = Store.cart(user.id).firstOrNull { it.productId == p.id }?.quantity ?: 0
            when {
                quantity < 1 -> fail("Type a quantity of 1 or more.")
                inCart + quantity > p.stock -> fail("Only ${units(p.stock)} in stock.")
                else -> {
                    Store.addToCart(user.id, p, quantity)
                    state.putString("error", "")
                    say("Added to the cart: $quantity")
                }
            }
        }
        error(value("error"))
        notice(value("notice"))
        if (Store.isSaved(user.id, p.id)) button("Remove from saved list") {
            Store.unsave(user.id, p.id)
            say("Removed from the saved list.")
        } else button("Save to list") {
            Store.save(user.id, p.id)
            say("Saved to the list.")
        }
    }
    if (isAdmin) {
        heading("Stock control")
        row("Reorder level", units(p.reorderLevel))
        hint("The product has low stock at this level or below it.")
        field("New stock", "stock", R.id.field_stock, "", NUMBER)
        button("Save stock") {
            value("stock").toIntOrNull()?.let {
                Store.adjustStock(user, p, it)
                say("The stock is saved.")
            }
        }
        field("New reorder level", "level", R.id.field_reorder_level, "", NUMBER)
        button("Save reorder level") {
            value("level").toIntOrNull()?.let {
                Store.setReorderLevel(user, p, it)
                say("The reorder level is saved.")
            }
        }
    }
}

private fun Page.saved() = with(ui) {
    val saved = Store.saved(user.id)
    hint(if (saved.size == 1) "1 saved product" else "${saved.size} saved products")
    saved.forEach { p ->
        card(onClick = { act.open("product", "id" to p.id) }) {
            text(p.name, 15f, bold = true)
            row("Price", money(p.priceCents))
            text(stockText(p))
            beside {
                button("Add one", description = "Add one ${p.name}") { Store.addToCart(user.id, p, 1); act.refresh() }
                button("Remove", description = "Remove ${p.name}") { Store.unsave(user.id, p.id); act.refresh() }
            }
        }
    }
}

// ── cart and checkout ─────────────────────────────────────────────────────────

private fun Page.cart() = with(ui) {
    val lines = Store.cart(user.id)
    if (lines.isEmpty()) {
        hint("The cart is empty.")
        return@with
    }
    lines.forEach { line ->
        card {
            val name = text(line.name, 15f, bold = true)
            if (QgbFlags.on("visual-cart-name-cut") && line.name.length > 20) {
                QgbFlags.fired("visual-cart-name-cut")
                name.setSingleLine()
                name.ellipsize = null
                name.layoutParams.width = dp(112)
            }
            row("${line.quantity} at ${money(line.priceCents)} each", money(line.totalCents))
            beside {
                button("−", description = "One less ${line.name}") {
                    if (line.quantity > 1) Store.setQuantity(user.id, line.productId, line.quantity - 1)
                    act.refresh()
                }
                button("+", description = "One more ${line.name}") {
                    val stock = Store.product(line.productId)?.stock ?: 0
                    if (line.quantity < stock) Store.setQuantity(user.id, line.productId, line.quantity + 1)
                    act.refresh()
                }
                button("Remove", description = "Remove ${line.name}") {
                    Store.removeFromCart(user.id, line.productId)
                    act.refresh()
                }
            }
        }
    }
    val totals = Pricing.totals(lines, "", Pricing.PICKUP)
    card {
        row("Items", money(totals.itemsCents))
        row("Volume discount", money(-totals.volumeCents))
        row("Goods", money(totals.goodsCents), bold = true)
    }
    button("Check out") { act.open("checkout_address") }
}

private fun Page.checkoutAddress() = with(ui) {
    hint("Step 1 of 4")
    val draft = Store.draft(user.id)
    Store.addresses().forEach { a ->
        option(a.label, a.id == draft.addressId) {
            Store.setDraftAddress(user.id, a.id)
            act.refresh()
        }
        hint(a.text)
        if (a.isDefault) hint("Default address")
    }
    field("Note for the driver (optional)", "note", R.id.field_note, draft.note) { Store.setDraftNote(user.id, it.trim()) }
    button("Next: shipping") { act.open("checkout_shipping") }
}

private fun Page.checkoutShipping() = with(ui) {
    hint("Step 2 of 4")
    val draft = Store.draft(user.id)
    val goods = Pricing.totals(Store.cart(user.id), draft.coupon, Pricing.PICKUP).goodsCents
    listOf(Pricing.STANDARD, Pricing.EXPRESS, Pricing.PICKUP).forEach { method ->
        val cents = Pricing.shippingCents(method, goods)
        option(method, method == draft.shipping) {
            Store.setDraftShipping(user.id, method)
            act.refresh()
        }
        hint("${if (cents == 0L) "Free" else money(cents)}, ${count(Pricing.workingDays(method), "working day")}: ${Clock.weekday(Store.arrival(method))}")
    }
    button("Next: payment") { act.open("checkout_terms") }
}

private fun terms(days: Int) = if (days == 0) "Pay on delivery" else "Invoice, $days days"

private fun Page.checkoutTerms() = with(ui) {
    hint("Step 3 of 4")
    val draft = Store.draft(user.id)
    listOf(14, 30, 0).forEach { days ->
        option(terms(days), days == draft.termsDays) {
            Store.setDraftTerms(user.id, days)
            act.refresh()
        }
    }
    field("PO number (optional)", "po", R.id.field_po_number, draft.poNumber) { Store.setDraftPoNumber(user.id, it.trim()) }
    heading("Coupon")
    if (draft.coupon.isEmpty()) {
        beside {
            field("", "coupon", R.id.field_coupon, hint = "Coupon code")
            button("Apply coupon") { fail(Store.applyCoupon(user.id, value("coupon"))) }
        }
        error(value("error"))
    } else {
        text("${draft.coupon} is applied.")
        button("Remove coupon") { Store.removeCoupon(user.id); act.refresh() }
    }
    button("Next: review") { act.open("checkout_review") }
}

private fun Ui.amounts(t: Totals, coupon: String, shipping: String, taxCents: Long = t.taxCents): TextView {
    row("Items", money(t.itemsCents))
    row("Volume discount", money(-t.volumeCents))
    row(if (t.couponCents > 0) "Coupon $coupon" else "Coupon", money(-t.couponCents))
    row("Shipping ($shipping)", money(t.shippingCents))
    row("Tax (${Pricing.TAX_PERCENT}%)", money(taxCents))
    return row("Total", money(t.totalCents), bold = true)
}

private fun Page.checkoutReview() = with(ui) {
    hint("Step 4 of 4")
    val draft = Store.draft(user.id)
    val lines = Store.cart(user.id)
    val totals = Store.totals(user.id)
    val address = Store.address(draft.addressId)!!
    card {
        lines.forEach { row("${it.quantity} × ${it.name}", money(it.totalCents)) }
    }
    card {
        row("Deliver to", address.label)
        row("Arrives", Clock.weekday(Store.arrival(draft.shipping)))
        row("Payment", terms(draft.termsDays))
        row("PO number", draft.poNumber.ifEmpty { "none" })
        row("Note for ${address.label}", draft.note.ifEmpty { "none" })
    }
    card {
        var tax = totals.taxCents
        if (QgbFlags.on("review-tax-before-coupon") && totals.couponCents > 0) {
            QgbFlags.fired("review-tax-before-coupon")
            tax = Pricing.share(totals.goodsCents + totals.couponCents, Pricing.TAX_PERCENT)
        }
        val total = amounts(totals, draft.coupon, draft.shipping, tax)
        if (QgbFlags.on("visual-total-over-tax") && totals.couponCents > 0) {
            QgbFlags.fired("visual-total-over-tax")
            (total.layoutParams as LinearLayout.LayoutParams).topMargin = -dp(14)
        }
    }
    val place = button("Place order") {
        val id = Store.placeOrder(user)
        act.root("confirmation", "id" to id)
    }
    if (QgbFlags.on("visual-place-order-looks-off")) {
        QgbFlags.fired("visual-place-order-looks-off")
        place.setTextColor(0xFFBDBDBD.toInt())
        place.background.mutate().alpha = 60
    }
}

private fun Page.confirmation() = with(ui) {
    val o = Store.order(args.getLong("id"))!!
    text("Thank you, ${user.name}", 18f, bold = true, top = 8)
    var addressLabel = o.addressLabel
    val default = Store.addresses().firstOrNull { it.isDefault }?.label ?: addressLabel
    if (QgbFlags.on("confirmation-shows-default-address") && default != addressLabel) {
        QgbFlags.fired("confirmation-shows-default-address")
        addressLabel = default
    }
    var arrives = o.arrivesOn
    if (QgbFlags.on("confirmation-arrival-counts-weekend")) {
        arrives = o.placedOn.plusDays(Pricing.workingDays(o.shipping).toLong())
        if (arrives != o.arrivesOn) QgbFlags.fired("confirmation-arrival-counts-weekend")
    }
    card {
        row("Order", o.number, bold = true)
        row("Status", o.status)
        val total = row("Total", money(o.totalCents))
        if (QgbFlags.on("visual-total-cut-off")) {
            QgbFlags.fired("visual-total-cut-off")
            total.setSingleLine()
            total.ellipsize = null
            total.layoutParams.width = dp(58)
        }
    }
    card {
        text("${o.shipping} delivery to $addressLabel")
        text("Arrives ${Clock.weekday(arrives)}")
    }
    if (o.status == Store.WAITING) hint("The order is over your monthly limit. An admin must approve it.")
    button("View order") { act.open("order", "id" to o.id) }
}

// ── orders ────────────────────────────────────────────────────────────────────

/** The number of units that a list row shows. */
private fun listUnits(order: Order): Int {
    val lines = Store.lines(order.id)
    if (QgbFlags.on("order-list-counts-two-lines") && lines.size > 2) {
        QgbFlags.fired("order-list-counts-two-lines")
        return lines.take(2).sumOf { it.quantity }
    }
    return lines.sumOf { it.quantity }
}

private fun Page.orders() = with(ui) {
    val status = value("status")
    beside {
        field("", "typed", R.id.field_search, hint = "Order number or product")
        button("Search", R.id.button_search) {
            state.putInt("shown", PAGE_SIZE)
            set("search", value("typed"))
        }
    }
    button(if (status.isEmpty()) "Status: all" else "Status: $status") { set("menu", if (value("menu").isEmpty()) "status" else "") }
    if (value("menu") == "status") {
        (listOf("") + Store.STATUSES).forEach { name ->
            option(name.ifEmpty { "Any status" }, name == status) {
                state.putString("menu", "")
                state.putInt("shown", PAGE_SIZE)
                set("status", name)
            }
        }
    }
    val found = Store.orders(user, status, value("search"))
    val shown = found.take(maxOf(PAGE_SIZE, state.getInt("shown")))
    hint(if (found.isEmpty()) "No orders match." else "Showing ${shown.size} of ${found.size}")
    shown.forEach { o ->
        card(onClick = { act.open("order", "id" to o.id) }) {
            pair(o.number, o.status, bold = true)
            pair(o.buyer, Clock.day(o.placedOn))
            text(units(listUnits(o)) + if (seesPrices) ", ${money(o.totalCents)}" else "")
        }
    }
    if (shown.size < found.size) button("Show more") {
        state.putInt("shown", shown.size + PAGE_SIZE)
        act.refresh()
    }
}

private fun Page.order() = with(ui) {
    val o = Store.order(args.getLong("id"))
    if (o == null) {
        hint("This order does not exist.")
        return@with
    }
    val lines = Store.lines(o.id)
    notice(value("notice"))
    card {
        row("Status", statusText(o), bold = true)
        row("Placed", "${Clock.day(o.placedOn)}, ${Clock.ago(o.placedOn)}")
        row("Buyer", o.buyer)
        if (o.status != Store.CANCELLED) row(if (o.status == Store.DELIVERED) "Arrived" else "Arrives", Clock.weekday(o.arrivesOn))
        row("Deliver to", o.addressLabel)
        row("Payment", terms(o.termsDays))
        Store.invoice(o.id)?.let { row("Invoice", if (it.paid) "Paid" else "${Store.dueText(it.dueOn)}, ${Clock.day(it.dueOn)}") }
        row("PO number", o.poNumber.ifEmpty { "none" })
        var noteColor = Color.BLACK
        if (QgbFlags.on("visual-note-in-background-colour") && o.note.isNotEmpty()) {
            QgbFlags.fired("visual-note-in-background-colour")
            noteColor = CARD
        }
        row("Note for ${o.addressLabel}", o.note.ifEmpty { "none" }, color = noteColor)
    }
    card {
        lines.forEach { text("${it.name} × ${it.quantity}" + if (seesPrices) ": ${money(it.priceCents * it.quantity)}" else "") }
        row("Units", units(lines.sumOf { it.quantity }))
    }
    if (seesPrices) card {
        amounts(Totals(o.itemsCents, o.volumeCents, o.couponCents, o.shippingCents, o.taxCents), o.coupon, o.shipping)
        if (o.refundedCents > 0) row("Refunded", money(o.refundedCents))
    }
    if (seesPrices) button("Receipt") { act.open("receipt", "id" to o.id) }
    if (user.role != Store.VIEWER) {
        button("Order again") {
            Store.reorder(user, o)
            say("The products are in the cart, at the prices of today.")
        }
    }
    if (isAdmin && o.status == Store.WAITING) button("Approve order") { Store.approveOrder(user, o); say("The order is approved.") }
    if (isAdmin && o.status == Store.PROCESSING) button("Mark as shipped") { Store.shipOrder(user, o); say("The order is shipped.") }
    if (isAdmin && o.status == Store.SHIPPED) button("Mark as delivered") { Store.deliverOrder(user, o); say("The order is delivered.") }
    if (isAdmin && o.status == Store.DELIVERED) button("Refund products") { act.open("refund", "id" to o.id) }
    if (Store.mayCancel(user, o)) button("Cancel order") { act.open("cancel", "id" to o.id) }
}

private fun statusText(order: Order): String {
    if (QgbFlags.on("cancelled-order-says-refunded") && order.status == Store.CANCELLED) {
        QgbFlags.fired("cancelled-order-says-refunded")
        return Store.REFUNDED
    }
    return order.status
}

private fun Page.cancel() = with(ui) {
    val o = Store.order(args.getLong("id"))!!
    text("Cancel order ${o.number} of ${o.buyer}?", 16f, top = 8)
    hint("All its products go back into stock, and its invoice is removed.")
    button("Yes, cancel it") {
        Store.cancelOrder(user, o)
        act.back()
    }
    button("Keep the order") { act.back() }
}

private fun Page.refund() = with(ui) {
    val o = Store.order(args.getLong("id"))!!
    hint("Choose the units that come back. The buyer gets what was paid for them, with tax.")
    val units = HashMap<Long, Int>()
    Store.lines(o.id).forEach { line ->
        val key = "units${line.productId}"
        val count = state.getInt(key)
        units[line.productId] = count
        card {
            text(line.name, 15f, bold = true)
            pair("${line.quantity - line.refunded} of ${line.quantity} can come back", "Chosen: $count")
            beside {
                button("−", description = "One less ${line.name}") { state.putInt(key, maxOf(0, count - 1)); act.refresh() }
                button("+", description = "One more ${line.name}") { state.putInt(key, minOf(line.quantity - line.refunded, count + 1)); act.refresh() }
                button("All", description = "All ${line.name}") { state.putInt(key, line.quantity - line.refunded); act.refresh() }
            }
        }
    }
    card { row("Money back", money(Store.refundCents(o, units)), bold = true) }
    button("Refund") {
        if (units.values.sum() > 0) {
            Store.refund(user, o, units)
            act.back()
        } else {
            fail("Choose at least one unit.")
        }
    }
    error(value("error"))
}

private fun Page.receipt() = with(ui) {
    val o = Store.order(args.getLong("id"))!!
    text("Receipt ${o.number}", 18f, bold = true, top = 8)
    var placed = o.placedOn
    if (QgbFlags.on("receipt-date-in-utc") && Clock.utcDateOf(o.placedAt) != placed) {
        QgbFlags.fired("receipt-date-in-utc")
        placed = Clock.utcDateOf(o.placedAt)
    }
    card {
        row("Order date", Clock.day(placed))
        row("Buyer", o.buyer)
        row("Delivered to", o.addressLabel)
        row("Address", o.addressText)
        row("PO number", o.poNumber.ifEmpty { "none" })
    }
    card { Store.lines(o.id).forEach { row("${it.name} × ${it.quantity}", money(it.priceCents * it.quantity)) } }
    card { amounts(Totals(o.itemsCents, o.volumeCents, o.couponCents, o.shippingCents, o.taxCents), o.coupon, o.shipping) }
}

private fun Page.invoices() = with(ui) {
    val paid = state.getBoolean("paid")
    beside {
        button(if (paid) "Show unpaid" else "Show paid") { state.putBoolean("paid", !paid); act.refresh() }
    }
    val found = Store.invoices(user, paid)
    card {
        row(if (paid) "Paid" else "Unpaid", count(found.size, "invoice"))
        row("Sum", money(found.sumOf { it.order.totalCents }), bold = true)
    }
    found.forEach { invoice ->
        card(onClick = { act.open("order", "id" to invoice.order.id) }) {
            row(invoice.order.number, money(invoice.order.totalCents), bold = true)
            text(invoice.order.buyer)
            var color = if (paid) PAID else if (Clock.daysUntil(invoice.dueOn) < 0) RED else Color.BLACK
            if (QgbFlags.on("visual-paid-in-red") && paid) {
                QgbFlags.fired("visual-paid-in-red")
                color = RED
            }
            text("${if (paid) "Paid, was due" else "${Store.dueText(invoice.dueOn)},"} ${Clock.day(invoice.dueOn)}", color = color)
            if (isAdmin && !paid) beside {
                button("Mark as paid", description = "Mark ${invoice.order.number} as paid") { Store.markPaid(user, invoice); act.refresh() }
            }
        }
    }
}

// ── addresses ─────────────────────────────────────────────────────────────────

private fun Page.addresses() = with(ui) {
    Store.addresses().forEach { a ->
        card(onClick = { act.open("address", "id" to a.id) }) {
            pair(a.label, if (a.isDefault) "Default" else "", bold = true)
            text(a.text)
            if (a.phone.isEmpty()) text("No phone") else row("Phone", a.phone)
        }
    }
    button("New address") { act.open("address", "id" to 0L) }
}

private fun Page.address() = with(ui) {
    val id = args.getLong("id")
    val a = Store.addresses().firstOrNull { it.id == id }
    field("Name", "label", R.id.field_label, a?.label ?: "")
    field("Street", "street", R.id.field_street, a?.street ?: "")
    field("City", "city", R.id.field_city, a?.city ?: "")
    field("Phone", "phone", R.id.field_phone, a?.phone ?: "")
    error(value("error"))
    var icon = R.drawable.ic_check
    if (QgbFlags.on("visual-save-has-trash-icon")) {
        QgbFlags.fired("visual-save-has-trash-icon")
        icon = R.drawable.ic_trash
    }
    button("Save address", icon = icon) {
        val (label, street, city, phone) = listOf("label", "street", "city", "phone").map { value(it).trim() }
        if (label.isEmpty() || street.isEmpty() || city.isEmpty()) {
            fail("A name, a street and a city are needed.")
        } else {
            if (a == null) Store.addAddress(label, street, city, phone) else Store.updateAddress(id, label, street, city, phone)
            act.back()
        }
    }
    if (a != null && !a.isDefault) {
        button("Make default") { Store.makeDefault(id); act.back() }
        button("Delete address", icon = R.drawable.ic_trash) { act.replace("address_delete", "id" to id) }
    }
}

private fun Page.addressDelete() = with(ui) {
    val a = Store.addresses().first { it.id == args.getLong("id") }
    text("Delete the address ${a.label}?", 16f, top = 8)
    hint("Nobody can choose it for a new order. Orders that were sent to it stay as they are.")
    button("Yes, delete it") { Store.deleteAddress(a.id); act.back() }
    button("Keep the address") { act.back() }
}

// ── team, report, activity ────────────────────────────────────────────────────

private fun Page.team() = with(ui) {
    Store.team().forEach { u ->
        card(onClick = { act.open("member", "id" to u.id) }) {
            pair(u.name, if (u.active) u.role else "Not active", bold = true)
            if (u.role == Store.MEMBER) row("Monthly limit", money(u.limitCents))
            if (u.role != Store.VIEWER) row("Spent in ${Clock.month(Clock.today())}", money(Store.spentThisMonth(u.id)))
        }
    }
    button("Invite a person") { act.open("invite") }
}

private fun Page.member() = with(ui) {
    val u = Store.user(args.getLong("id"))!!
    text(u.name, 18f, bold = true, top = 8)
    row("Email", u.email)
    row("Phone", u.phone.ifEmpty { "None" })
    row("State", if (u.active) "Active" else "Not active")
    notice(value("notice"))
    if (u.id == user.id) return@with
    heading("Role")
    listOf(Store.ADMIN, Store.MEMBER, Store.VIEWER).forEach { role ->
        option(role, u.role == role) { Store.setRole(user, u, role); say("The role is saved.") }
    }
    if (u.role == Store.MEMBER) {
        field("Monthly limit in dollars", "limit", R.id.field_limit, "${u.limitCents / 100}", NUMBER)
        button("Save limit") {
            value("limit").toLongOrNull()?.let { Store.setLimit(user, u, it * 100) }
            say("The limit is saved.")
        }
    }
    button(if (u.active) "Deactivate" else "Activate") {
        Store.setActive(user, u, !u.active)
        say(if (u.active) "${u.name} cannot sign in now." else "${u.name} can sign in again.")
    }
}

private fun Page.invite() = with(ui) {
    field("Full name", "name", R.id.field_name)
    field("Email", "email", R.id.field_email)
    val role = value("role").ifEmpty { Store.MEMBER }
    listOf(Store.MEMBER, Store.VIEWER).forEach { r -> option(r, r == role) { set("role", r) } }
    if (role == Store.MEMBER) field("Monthly limit in dollars", "limit", R.id.field_limit, "500", NUMBER)
    error(value("error"))
    button("Send invitation") {
        val email = value("email").trim()
        when {
            value("name").isBlank() || !email.contains("@") -> fail("A name and an email are needed.")
            Store.userByEmail(email) != null -> fail("This email is already in the team.")
            else -> {
                Store.invite(user, value("name").trim(), email, role, if (role == Store.MEMBER) (value("limit").toLongOrNull() ?: 0) * 100 else 0)
                act.back()
            }
        }
    }
}

private fun Page.report() = with(ui) {
    val last = state.getBoolean("last")
    val day = if (last) Clock.today().withDayOfMonth(1).minusDays(1) else Clock.today()
    beside {
        button(if (last) "Show this month" else "Show last month") { state.putBoolean("last", !last); act.refresh() }
    }
    val report = Store.report(day.year, day.monthValue)
    heading("${Clock.month(day)} ${day.year}")
    hint("Goods before discounts, delivery and tax. Cancelled orders do not count.")
    card {
        row("Orders", "${report.orders}")
        row("Goods", money(report.totalCents), bold = true)
    }
    heading("By category")
    card {
        report.categories.forEach {
            row(it.category, "${money(it.cents)}, ${it.tenthsOfPercent / 10}.${it.tenthsOfPercent % 10}%")
        }
    }
    heading("Top 5 products")
    card { report.products.forEachIndexed { i, (name, cents) -> row("${i + 1}. $name", money(cents)) } }
}

private fun Page.activity() = with(ui) {
    val entries = Store.activity()
    if (entries.isEmpty()) hint("Nothing has happened yet.")
    entries.forEach { (what, who) -> card { text(what); hint("By $who") } }
}
