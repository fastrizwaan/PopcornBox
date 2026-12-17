package android.widget

import android.content.Context
import seyir.core.SeyirLog

open class Toast(private val message: String) {
    open fun show() {
        if (message.isNotBlank()) SeyirLog.d("Toast", message)
    }

    companion object {
        const val LENGTH_SHORT = 0
        const val LENGTH_LONG = 1

        @JvmStatic
        fun makeText(context: Context?, text: CharSequence?, duration: Int): Toast =
            Toast(text?.toString().orEmpty())
    }
}
