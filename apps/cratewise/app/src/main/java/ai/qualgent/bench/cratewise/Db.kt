package ai.qualgent.bench.cratewise

import android.content.Context
import android.database.Cursor
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper

class Db(context: Context) : SQLiteOpenHelper(context, "cratewise.db", null, 1) {

    init {
        setWriteAheadLoggingEnabled(false)
    }

    override fun onCreate(db: SQLiteDatabase) {
        TABLES.forEach { db.execSQL(it) }
        Seed.fill(db)
    }

    override fun onUpgrade(db: SQLiteDatabase, oldVersion: Int, newVersion: Int) = Unit

    private companion object {
        val TABLES = listOf(
            "CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT, email TEXT, role TEXT, active INTEGER, " +
                "phone TEXT, limit_cents INTEGER, order_updates INTEGER, invoice_reminders INTEGER)",
            "CREATE TABLE products (id INTEGER PRIMARY KEY, sku TEXT, family TEXT, name TEXT, category TEXT, " +
                "price_cents INTEGER, previous_price_cents INTEGER, price_changed_on TEXT, stock INTEGER, " +
                "reorder_level INTEGER, description TEXT, added_on TEXT)",
            "CREATE TABLE addresses (id INTEGER PRIMARY KEY, label TEXT, street TEXT, city TEXT, phone TEXT, " +
                "is_default INTEGER, deleted INTEGER)",
            "CREATE TABLE cart_items (user_id INTEGER, product_id INTEGER, price_cents INTEGER, quantity INTEGER, " +
                "position INTEGER, PRIMARY KEY (user_id, product_id))",
            "CREATE TABLE drafts (user_id INTEGER PRIMARY KEY, address_id INTEGER, shipping TEXT, " +
                "shipping_cents INTEGER, terms_days INTEGER, po_number TEXT, note TEXT, coupon TEXT)",
            "CREATE TABLE orders (id INTEGER PRIMARY KEY, user_id INTEGER, status TEXT, placed_at INTEGER, " +
                "arrives_on TEXT, address_id INTEGER, address_label TEXT, address_text TEXT, shipping TEXT, " +
                "terms_days INTEGER, po_number TEXT, note TEXT, coupon TEXT, items_cents INTEGER, " +
                "volume_cents INTEGER, coupon_cents INTEGER, shipping_cents INTEGER, tax_cents INTEGER, " +
                "total_cents INTEGER, refunded_cents INTEGER)",
            "CREATE TABLE order_lines (order_id INTEGER, product_id INTEGER, name TEXT, price_cents INTEGER, " +
                "quantity INTEGER, position INTEGER, refunded INTEGER)",
            "CREATE TABLE invoices (order_id INTEGER PRIMARY KEY, due_on TEXT, paid INTEGER)",
            "CREATE TABLE saved_items (user_id INTEGER, product_id INTEGER, position INTEGER, " +
                "PRIMARY KEY (user_id, product_id))",
            "CREATE TABLE messages (id INTEGER PRIMARY KEY, email TEXT, title TEXT, body TEXT, sent_at INTEGER)",
            "CREATE TABLE codes (email TEXT PRIMARY KEY, code TEXT, sent_at INTEGER, wrong INTEGER, serial INTEGER)",
            "CREATE TABLE accounts (user_id INTEGER PRIMARY KEY, signed_in INTEGER)",
            "CREATE TABLE activity (id INTEGER PRIMARY KEY, user_id INTEGER, text TEXT, at INTEGER)",
        )
    }
}

fun SQLiteDatabase.exec(sql: String, vararg args: Any?) = execSQL(sql, args)

fun <T> SQLiteDatabase.list(sql: String, vararg args: Any?, row: (Cursor) -> T): List<T> =
    rawQuery(sql, args.map { it.toString() }.toTypedArray()).use { c ->
        val out = ArrayList<T>()
        while (c.moveToNext()) out.add(row(c))
        out
    }

fun SQLiteDatabase.long(sql: String, vararg args: Any?): Long =
    list(sql, *args) { if (it.isNull(0)) 0L else it.getLong(0) }.firstOrNull() ?: 0L

fun Cursor.text(name: String): String = getString(getColumnIndexOrThrow(name)) ?: ""
fun Cursor.long(name: String): Long = getLong(getColumnIndexOrThrow(name))
fun Cursor.int(name: String): Int = getInt(getColumnIndexOrThrow(name))
fun Cursor.flag(name: String): Boolean = int(name) == 1
