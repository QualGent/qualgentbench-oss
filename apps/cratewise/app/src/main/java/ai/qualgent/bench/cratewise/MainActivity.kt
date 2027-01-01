package ai.qualgent.bench.cratewise

import android.app.Activity
import android.graphics.Color
import android.os.Bundle
import android.view.Gravity
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.view.inputmethod.InputMethodManager
import android.widget.Button
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView

/** One activity that draws the screen on top of its own back stack. */
class MainActivity : Activity() {

    /** A screen on the back stack: its name, what it was opened with, and what the user did on it. */
    private class Entry(val name: String, val args: Bundle, val state: Bundle)

    private val stack = ArrayList<Entry>()
    private lateinit var scroll: ScrollView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val count = savedInstanceState?.getInt("count") ?: 0
        for (i in 0 until count) {
            stack += Entry(
                savedInstanceState!!.getString("name$i")!!,
                savedInstanceState.getBundle("args$i")!!,
                savedInstanceState.getBundle("state$i")!!,
            )
        }
        if (stack.isEmpty()) {
            stack += entry(if (Store.signedIn() == null) "signin" else "home")
        } else {
            val user = Store.signedIn()
            if (user != null && stack.last().name in CHECKOUT) Store.restoreDraft(user.id)
            if (stack.last().name == "address" && QgbFlags.on("rotation-clears-address-phone")) {
                // The phone field is not part of the saved form.
                if (!stack.last().state.getString("phone").isNullOrEmpty()) {
                    QgbFlags.fired("rotation-clears-address-phone")
                }
                stack.last().state.putString("phone", "")
            }
        }
        render()
    }

    override fun onSaveInstanceState(out: Bundle) {
        super.onSaveInstanceState(out)
        rememberScroll()
        out.putInt("count", stack.size)
        stack.forEachIndexed { i, e ->
            out.putString("name$i", e.name)
            out.putBundle("args$i", e.args)
            out.putBundle("state$i", e.state)
        }
    }

    private fun entry(name: String, vararg args: Pair<String, Any>) = Entry(
        name,
        Bundle().apply {
            args.forEach { (key, value) ->
                when (value) {
                    is Long -> putLong(key, value)
                    is Boolean -> putBoolean(key, value)
                    else -> putString(key, value.toString())
                }
            }
        },
        Bundle(),
    )

    fun open(name: String, vararg args: Pair<String, Any>) {
        rememberScroll()
        stack += entry(name, *args)
        render()
    }

    /** Closes the top screen and opens [name] in its place. */
    fun replace(name: String, vararg args: Pair<String, Any>) {
        stack.removeAt(stack.size - 1)
        open(name, *args)
    }

    /** Starts again from Home, with [name] above it. */
    fun root(name: String, vararg args: Pair<String, Any>) {
        stack.clear()
        if (name != "signin") stack += entry("home")
        if (name != "home") stack += entry(name, *args)
        render()
    }

    fun back() {
        if (stack.size <= 1) {
            finish()
            return
        }
        stack.removeAt(stack.size - 1)
        render()
    }

    @Deprecated("The platform still calls this for the Back key at this target SDK.")
    override fun onBackPressed() = back()

    fun refresh() {
        rememberScroll()
        render()
    }

    private fun rememberScroll() {
        if (::scroll.isInitialized && stack.isNotEmpty()) stack.last().state.putInt("scroll", scroll.scrollY)
    }

    private fun render() {
        currentFocus?.let {
            getSystemService(InputMethodManager::class.java).hideSoftInputFromWindow(it.windowToken, 0)
        }
        val top = stack.last()
        val user = Store.signedIn()
        val page = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        val body = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            // Takes the focus, so that no field opens the keyboard on its own.
            isFocusableInTouchMode = true
        }
        val ui = Ui(this, body, top.state)
        body.setPadding(ui.dp(16), ui.dp(4), ui.dp(16), ui.dp(16))
        scroll = ScrollView(this).apply { addView(body) }

        val screen = screenOf(top.name)
        val title = screen.title(top.args)
        page.addView(titleBar(ui, title, stack.size > 1))
        page.addView(scroll, LinearLayout.LayoutParams(MATCH_PARENT, 0, 1f))
        screen.build(Page(this, ui, top.args, top.state, user))
        if (user != null && top.name != "signin") page.addView(tabs(ui, user))
        if (QgbFlags.on("visual-status-under-title") && top.name == "order") {
            QgbFlags.fired("visual-status-under-title")
            // The page begins behind the title bar and not below it.
            page.getChildAt(0).translationZ = 8f
            scroll.translationY = -ui.dp(32).toFloat()
        }
        setContentView(page)
        body.requestFocus()
        val y = top.state.getInt("scroll")
        if (y > 0) scroll.viewTreeObserver.addOnPreDrawListener(object : android.view.ViewTreeObserver.OnPreDrawListener {
            override fun onPreDraw(): Boolean {
                scroll.viewTreeObserver.removeOnPreDrawListener(this)
                scroll.scrollTo(0, y)
                return false
            }
        })
    }

    private fun titleBar(ui: Ui, title: String, canGoBack: Boolean) = LinearLayout(this).apply {
        gravity = Gravity.CENTER_VERTICAL
        setBackgroundColor(GREEN)
        setPadding(ui.dp(8), ui.dp(4), ui.dp(16), ui.dp(4))
        minimumHeight = ui.dp(48)
        if (canGoBack) {
            addView(TextView(context).apply {
                id = R.id.nav_up
                text = "←"
                contentDescription = "Back"
                textSize = 22f
                setTextColor(Color.WHITE)
                setPadding(ui.dp(8), ui.dp(4), ui.dp(12), ui.dp(4))
                setOnClickListener { back() }
            })
        }
        addView(TextView(context).apply {
            text = title
            textSize = 19f
            setTextColor(Color.WHITE)
            setPadding(ui.dp(8), 0, 0, 0)
        })
    }

    private fun tabs(ui: Ui, user: User) = LinearLayout(this).apply {
        setBackgroundColor(CARD)
        val lines = Store.cartLines(user.id)
        val tabs = listOfNotNull(
            Triple(R.id.tab_home, "Home", "home"),
            Triple(R.id.tab_catalog, "Catalog", "catalog"),
            if (user.role == Store.VIEWER) null else Triple(R.id.tab_cart, if (lines > 0) "Cart ($lines)" else "Cart", "cart"),
            Triple(R.id.tab_orders, "Orders", "orders"),
            Triple(R.id.tab_more, "More", "more"),
        )
        for ((viewId, label, name) in tabs) {
            addView(Button(context, null, android.R.attr.borderlessButtonStyle).apply {
                id = viewId
                text = label
                isAllCaps = false
                textSize = 13f
                minWidth = 0
                minimumWidth = 0
                setPadding(0, 0, 0, 0)
                setOnClickListener { root(name) }
            }, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        }
    }

    private companion object {
        val CHECKOUT = listOf("checkout_address", "checkout_shipping", "checkout_terms", "checkout_review")
    }
}

/** What a screen gets when it is drawn. */
class Page(val act: MainActivity, val ui: Ui, val args: Bundle, val state: Bundle, private val signedIn: User?) {
    val user: User get() = signedIn!!
    val isAdmin: Boolean get() = signedIn?.role == Store.ADMIN
    val seesPrices: Boolean get() = signedIn?.role != Store.VIEWER

    fun value(key: String): String = state.getString(key) ?: ""

    fun set(key: String, value: String) {
        state.putString(key, value)
        act.refresh()
    }

    /** Shows [text] on this screen until the next message. */
    fun say(text: String) = set("notice", text)

    fun fail(text: String?) = set("error", text ?: "")
}

class Screen(val title: (Bundle) -> String, val build: Page.() -> Unit)

fun Screen.build(page: Page) = page.build()
