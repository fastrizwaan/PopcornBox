package com.phisher98.cf

import android.webkit.CookieManager
import com.lagradost.cloudstream3.network.CloudflareKiller
import com.lagradost.cloudstream3.network.WebViewResolver
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.net.URI

object CfSilentSolver {
    @JvmField val `$stable`: Int = 0

    suspend fun refreshSession(site: CfSite, url: String, userAgent: String? = null): Boolean =
        trySolve(site, url, force = true)

    suspend fun trySolve(site: CfSite, url: String, force: Boolean = false): Boolean = withContext(Dispatchers.IO) {
        val solver = CloudflareKiller.solver ?: return@withContext false
        val result = runCatching { solver.solve(url) }.getOrNull() ?: return@withContext false
        if (result.cookies["cf_clearance"] == null) return@withContext false

        val host = runCatching { URI(url).host }.getOrNull() ?: return@withContext false
        val ua = result.userAgent ?: WebViewResolver.webViewUserAgent.orEmpty()
        if (ua.isNotBlank()) WebViewResolver.webViewUserAgent = ua
        CloudflareKiller.global.savedCookies[host] = result.cookies
        val cookieHeader = result.cookies.entries.joinToString("; ") { "${it.key}=${it.value}" }
        CookieManager.getInstance().setCookie(url, cookieHeader)
        site.onSolved?.invoke(host, cookieHeader, ua)
        true
    }
}
