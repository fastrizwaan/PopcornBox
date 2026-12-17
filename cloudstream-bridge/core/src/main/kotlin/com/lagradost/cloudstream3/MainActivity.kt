package com.lagradost.cloudstream3

import android.content.Context
import com.lagradost.cloudstream3.utils.Event

open class MainActivity {
    companion object {
        const val TAG = "MAINACT"
        const val ANIMATED_OUTLINE: Boolean = false
        var lastError: String? = null
        val afterPluginsLoadedEvent = Event<Boolean>()

        fun setLastError(context: Context) {}
    }
}
