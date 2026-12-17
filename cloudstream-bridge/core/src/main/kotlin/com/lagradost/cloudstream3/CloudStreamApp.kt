package com.lagradost.cloudstream3

import android.app.Activity
import android.content.Context
import com.lagradost.cloudstream3.utils.DataStore.getKey
import com.lagradost.cloudstream3.utils.DataStore.getKeys
import com.lagradost.cloudstream3.utils.DataStore.removeKey
import com.lagradost.cloudstream3.utils.DataStore.removeKeys
import com.lagradost.cloudstream3.utils.DataStore.setKey
import seyir.core.SeyirLog

open class CloudStreamApp {
    companion object {
        private var _context: Context? = android.app.Application()
        var context: Context?
            get() = _context
            set(value) { _context = value }

        fun Context.getActivity(): Activity? = this as? Activity

        fun <T : Any> getKeyClass(path: String, valueType: Class<T>): T? = context?.getKey(path, valueType)
        fun <T : Any> setKeyClass(path: String, value: T) { context?.setKey(path, value) }
        fun <T> setKey(path: String, value: T) { context?.setKey(path, value) }
        fun <T> setKey(folder: String, path: String, value: T) { context?.setKey(folder, path, value) }
        fun getKeys(folder: String): List<String>? = context?.getKeys(folder)
        fun removeKey(folder: String, path: String) { context?.removeKey(folder, path) }
        fun removeKey(path: String) { context?.removeKey(path) }
        fun removeKeys(folder: String): Int? = context?.removeKeys(folder)

        inline fun <reified T : Any> getKey(path: String, defVal: T? = null): T? =
            context?.getKey(path, defVal) ?: defVal

        inline fun <reified T : Any> getKey(folder: String, path: String, defVal: T? = null): T? =
            context?.getKey(folder, path, defVal) ?: defVal

        fun openBrowser(url: String, fallbackWebView: Boolean = false, fragment: Any? = null) {
            SeyirLog.d("CloudStreamApp", "openBrowser ignored on desktop: $url")
        }

        fun openBrowser(url: String, activity: Activity?) {
            SeyirLog.d("CloudStreamApp", "openBrowser ignored on desktop: $url")
        }
    }
}
