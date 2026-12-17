package android.webkit

import java.net.URI
import java.util.concurrent.ConcurrentHashMap

open class CookieManager {
    private val cookies = ConcurrentHashMap<String, String>()

    open fun setAcceptCookie(accept: Boolean) {}
    open fun setAcceptThirdPartyCookies(webview: Any?, accept: Boolean) {}
    open fun setCookie(url: String?, value: String?) {
        val host = hostKey(url) ?: return
        if (value == null) cookies.remove(host) else cookies[host] = value
    }
    open fun getCookie(url: String?): String? = hostKey(url)?.let { cookies[it] }
    open fun removeAllCookies(callback: Any? = null) { cookies.clear() }
    open fun flush() {}

    private fun hostKey(url: String?): String? =
        url?.let { runCatching { URI(it).host?.lowercase() ?: it }.getOrNull() }

    companion object {
        private val instance = CookieManager()
        @JvmStatic
        fun getInstance(): CookieManager = instance
    }
}
