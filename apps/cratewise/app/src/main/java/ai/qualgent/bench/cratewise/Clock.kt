package ai.qualgent.bench.cratewise

import java.time.DayOfWeek
import java.time.Instant
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.ZoneId
import java.time.ZoneOffset
import java.time.format.DateTimeFormatter
import java.time.temporal.ChronoUnit
import java.util.Locale

/** The only source of time in the app. It follows the clock and the zone of the phone. */
object Clock {
    private val DAY = DateTimeFormatter.ofPattern("d MMM yyyy", Locale.US)
    private val WEEKDAY = DateTimeFormatter.ofPattern("EEE d MMM yyyy", Locale.US)
    private val MONTH = DateTimeFormatter.ofPattern("MMMM", Locale.US)

    /** Only the JVM tests replace it. */
    internal var source: () -> Long = System::currentTimeMillis

    fun nowMillis(): Long = source()

    fun today(): LocalDate = dateOf(nowMillis())

    fun millis(at: LocalDateTime): Long =
        at.atZone(ZoneId.systemDefault()).toInstant().toEpochMilli()

    fun dateOf(millis: Long): LocalDate =
        Instant.ofEpochMilli(millis).atZone(ZoneId.systemDefault()).toLocalDate()

    fun utcDateOf(millis: Long): LocalDate =
        Instant.ofEpochMilli(millis).atZone(ZoneOffset.UTC).toLocalDate()

    fun day(date: LocalDate): String = DAY.format(date)

    fun weekday(date: LocalDate): String = WEEKDAY.format(date)

    fun month(date: LocalDate): String = MONTH.format(date)

    fun daysUntil(date: LocalDate): Int = ChronoUnit.DAYS.between(today(), date).toInt()

    /** The date that is [count] working days (Monday to Friday) after [from]. */
    fun addWorkingDays(from: LocalDate, count: Int): LocalDate {
        var date = from
        var left = count
        while (left > 0) {
            date = date.plusDays(1)
            if (date.dayOfWeek != DayOfWeek.SATURDAY && date.dayOfWeek != DayOfWeek.SUNDAY) left--
        }
        return date
    }

    /** "today", "1 day ago", "12 days ago". */
    fun ago(date: LocalDate): String = when (val days = -daysUntil(date)) {
        0 -> "today"
        1 -> "1 day ago"
        else -> "$days days ago"
    }
}
