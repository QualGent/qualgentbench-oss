package ai.qualgent.bench.cratewise

import java.time.LocalDate
import java.util.Locale

data class Coupon(
    val code: String,
    val percent: Int,
    val amountCents: Long,
    val minimumCents: Long,
    val lastDay: LocalDate,
) {
    val label: String get() = if (percent > 0) "$percent% off" else "${money(amountCents)} off"
}

data class PricedLine(val productId: Long, val name: String, val priceCents: Long, val quantity: Int) {
    val totalCents: Long get() = priceCents * quantity
}

data class Totals(
    val itemsCents: Long,
    val volumeCents: Long,
    val couponCents: Long,
    val shippingCents: Long,
    val taxCents: Long,
) {
    /** What the goods cost after both discounts. Tax and free delivery are decided on it. */
    val goodsCents: Long get() = itemsCents - volumeCents - couponCents
    val totalCents: Long get() = goodsCents + shippingCents + taxCents
}

fun money(cents: Long): String {
    val sign = if (cents < 0) "-" else ""
    val abs = kotlin.math.abs(cents)
    return String.format(Locale.US, "%s$%,d.%02d", sign, abs / 100, abs % 100)
}

/** The price rules. The screen "Price rules" says the same in words. */
object Pricing {
    const val TAX_PERCENT = 8
    const val VOLUME_FROM = 10
    const val VOLUME_PERCENT = 5
    const val STANDARD_CENTS = 800L
    const val EXPRESS_CENTS = 1800L
    const val FREE_FROM_CENTS = 15000L

    const val STANDARD = "Standard"
    const val EXPRESS = "Express"
    const val PICKUP = "Pickup"

    val coupons = listOf(
        Coupon("HARVEST10", 10, 0, 5000, LocalDate.of(2026, 9, 30)),
        Coupon("CREW5", 0, 500, 0, LocalDate.of(2026, 12, 31)),
        Coupon("SUMMER20", 20, 0, 5000, LocalDate.of(2026, 8, 31)),
    )

    fun coupon(code: String): Coupon? = coupons.firstOrNull { it.code == code }

    /** [percent] of [cents], with half a cent rounded up. */
    fun share(cents: Long, percent: Int): Long = (cents * percent + 50) / 100

    fun volumeDiscount(line: PricedLine): Long {
        if (QgbFlags.on("volume-discount-above-ten")) {
            if (line.quantity == VOLUME_FROM) {
                QgbFlags.fired("volume-discount-above-ten")
                return 0
            }
        }
        return if (line.quantity >= VOLUME_FROM) share(line.totalCents, VOLUME_PERCENT) else 0
    }

    fun shippingCents(method: String, goodsCents: Long): Long = when (method) {
        EXPRESS -> EXPRESS_CENTS
        PICKUP -> 0
        else -> if (goodsCents >= FREE_FROM_CENTS) 0 else STANDARD_CENTS
    }

    fun workingDays(method: String): Int = when (method) {
        EXPRESS -> 2
        PICKUP -> 1
        else -> 5
    }

    fun totals(lines: List<PricedLine>, couponCode: String, shipping: String): Totals {
        val items = lines.sumOf { it.totalCents }
        val volume = lines.sumOf { volumeDiscount(it) }
        val afterVolume = items - volume
        val coupon = coupon(couponCode)
        val couponCents = when {
            coupon == null || afterVolume < coupon.minimumCents -> 0
            coupon.percent > 0 -> share(afterVolume, coupon.percent)
            else -> minOf(coupon.amountCents, afterVolume)
        }
        val goods = afterVolume - couponCents
        return Totals(items, volume, couponCents, shippingCents(shipping, goods), share(goods, TAX_PERCENT))
    }
}
