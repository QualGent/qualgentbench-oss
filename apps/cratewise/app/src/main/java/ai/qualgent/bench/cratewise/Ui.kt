package ai.qualgent.bench.cratewise

import android.content.Context
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.os.Bundle
import android.text.Editable
import android.text.InputType
import android.text.TextWatcher
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.view.inputmethod.EditorInfo
import android.widget.Button
import android.widget.CheckBox
import android.widget.EditText
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.RadioButton
import android.widget.Switch
import android.widget.TextView

const val GREEN = 0xFF2F5D50.toInt()
const val GRAY = 0xFF55605C.toInt()
const val RED = 0xFFB3261E.toInt()
const val PAID = 0xFF1E7A3C.toInt()
const val CARD = 0xFFF3F5F2.toInt()

/** Small building blocks: each call adds one element at the end of [root]. */
class Ui(val context: Context, val root: LinearLayout, private val state: Bundle) {

    fun dp(value: Int): Int =
        TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, value.toFloat(), context.resources.displayMetrics).toInt()

    private fun params(width: Int = MATCH_PARENT, weight: Float = 0f, top: Int = 0) =
        LinearLayout.LayoutParams(width, WRAP_CONTENT, weight).apply { topMargin = dp(top) }

    fun text(value: String, size: Float = 14f, color: Int = Color.BLACK, bold: Boolean = false, top: Int = 2): TextView =
        TextView(context).apply {
            text = value
            textSize = size
            setTextColor(color)
            if (bold) setTypeface(typeface, Typeface.BOLD)
            root.addView(this, params(top = top))
        }

    /** A picture beside other elements. It has no text and no description. */
    fun picture(drawable: Int, sizeDp: Int) {
        ImageView(context).apply {
            setImageResource(drawable)
            importantForAccessibility = View.IMPORTANT_FOR_ACCESSIBILITY_NO
            root.addView(this, LinearLayout.LayoutParams(dp(sizeDp), dp(sizeDp)).apply { marginEnd = dp(10) })
        }
    }

    /** A picture on the left and the elements of [content] under each other on its right. */
    fun illustrated(drawable: Int, sizeDp: Int, content: Ui.() -> Unit) {
        val line = LinearLayout(context)
        line.gravity = Gravity.CENTER_VERTICAL
        Ui(context, line, state).picture(drawable, sizeDp)
        val column = LinearLayout(context).apply { orientation = LinearLayout.VERTICAL }
        Ui(context, column, state).content()
        line.addView(column, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        root.addView(line, params())
    }

    fun heading(value: String) = text(value, 16f, GREEN, bold = true, top = 12)

    fun hint(value: String) = text(value, 13f, GRAY)

    fun error(value: String?) {
        if (!value.isNullOrEmpty()) text(value, 14f, RED, top = 6)
    }

    fun notice(value: String?) {
        if (!value.isNullOrEmpty()) text(value, 14f, GREEN, bold = true, top = 6)
    }

    /** One text, so that a value never stands without its label. */
    fun row(label: String, value: String, bold: Boolean = false, color: Int = Color.BLACK): TextView =
        text("$label: $value", color = color, bold = bold, top = 3)

    /** Two texts of a list row: one on the left, one on the right. */
    fun pair(label: String, value: String, bold: Boolean = false) {
        val line = LinearLayout(context)
        line.addView(TextView(context).apply {
            text = label
            textSize = 14f
            setTextColor(GRAY)
        }, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        line.addView(TextView(context).apply {
            text = value
            textSize = 14f
            gravity = Gravity.END
            setTextColor(Color.BLACK)
            if (bold) setTypeface(typeface, Typeface.BOLD)
        }, LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT))
        root.addView(line, params(top = 3))
    }

    /** A card with its own content. With [onClick] the whole card is a button. */
    fun card(onClick: (() -> Unit)? = null, content: Ui.() -> Unit) {
        val box = LinearLayout(context).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(12), dp(7), dp(12), dp(8))
            background = GradientDrawable().apply {
                setColor(CARD)
                cornerRadius = dp(8).toFloat()
            }
        }
        if (onClick != null) box.setOnClickListener { onClick() }
        Ui(context, box, state).content()
        root.addView(box, params(top = 7))
    }

    /** Elements beside each other, each as wide as its content. */
    fun beside(content: Ui.() -> Unit) {
        val line = LinearLayout(context)
        line.gravity = Gravity.CENTER_VERTICAL
        Ui(context, line, state).content()
        for (i in 0 until line.childCount) {
            line.getChildAt(i).layoutParams = LinearLayout.LayoutParams(
                if (line.getChildAt(i) is EditText) 0 else WRAP_CONTENT, WRAP_CONTENT,
                if (line.getChildAt(i) is EditText) 1f else 0f,
            ).apply { marginEnd = dp(6) }
        }
        root.addView(line, params(top = 4))
    }

    fun button(label: String, id: Int = View.NO_ID, description: String? = null, icon: Int = 0, onClick: () -> Unit): Button =
        Button(context).apply {
            text = label
            isAllCaps = false
            textSize = 14f
            minWidth = 0
            minimumWidth = dp(44)
            minHeight = 0
            minimumHeight = dp(42)
            this.id = id
            if (description != null) contentDescription = description
            if (icon != 0) {
                setCompoundDrawablesRelativeWithIntrinsicBounds(icon, 0, 0, 0)
                compoundDrawablePadding = dp(6)
            }
            setOnClickListener { onClick() }
            root.addView(this, params(top = 4))
        }

    /** The content of a field is kept in the state of the screen under [key]. */
    fun field(label: String, key: String, id: Int, initial: String = "", type: Int = InputType.TYPE_CLASS_TEXT, hint: String = "", onChange: (String) -> Unit = {}) {
        if (label.isNotEmpty()) text(label, 13f, GRAY, top = 8)
        if (!state.containsKey(key)) state.putString(key, initial)
        EditText(context).apply {
            this.id = id
            textSize = 15f
            setSingleLine()
            if (hint.isNotEmpty()) this.hint = hint
            inputType = type or if (type == InputType.TYPE_CLASS_TEXT) InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS else 0
            imeOptions = EditorInfo.IME_ACTION_DONE or EditorInfo.IME_FLAG_NO_EXTRACT_UI
            // The screen keeps its own state; the system must not restore a second copy.
            isSaveEnabled = false
            setText(state.getString(key))
            setSelection(text.length)
            addTextChangedListener(object : TextWatcher {
                override fun beforeTextChanged(s: CharSequence?, start: Int, count: Int, after: Int) = Unit
                override fun onTextChanged(s: CharSequence?, start: Int, before: Int, count: Int) = Unit
                override fun afterTextChanged(s: Editable) {
                    state.putString(key, s.toString())
                    onChange(s.toString())
                }
            })
            root.addView(this, params())
        }
    }

    fun option(label: String, checked: Boolean, onClick: () -> Unit) {
        RadioButton(context).apply {
            text = label
            textSize = 15f
            isChecked = checked
            isSaveEnabled = false
            setOnClickListener { onClick() }
            root.addView(this, params(top = 2))
        }
    }

    fun switch(label: String, id: Int, checked: Boolean, onChange: (Boolean) -> Unit) {
        Switch(context).apply {
            this.id = id
            text = "$label: ${if (checked) "On" else "Off"}"
            textSize = 15f
            isChecked = checked
            isSaveEnabled = false
            setOnClickListener { onChange(isChecked) }
            root.addView(this, params(top = 8))
        }
    }

    fun check(label: String, id: Int, checked: Boolean, onChange: (Boolean) -> Unit) {
        CheckBox(context).apply {
            this.id = id
            text = label
            isChecked = checked
            isSaveEnabled = false
            setOnClickListener { onChange(isChecked) }
            root.addView(this, params())
        }
    }
}
