package popcornbox.bridge

import android.webkit.CookieManager
import com.fasterxml.jackson.module.kotlin.jacksonObjectMapper
import com.fasterxml.jackson.module.kotlin.readValue
import okhttp3.Cookie
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.Interceptor
import okhttp3.Response
import java.io.File
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledFuture
import java.util.concurrent.TimeUnit

/**
 * The cookie store plugins' requests share, as Android's WebView cookie manager is on a phone (and as in
 * Stream Goat): sites that set a session or signed cookie expect it on the next request.
 *
 * It is a network interceptor, not an OkHttp CookieJar: a jar replaces the Cookie header a plugin sets itself,
 * here stored cookies are only added under names the request does not already carry. Cookies are also handed to
 * Android's CookieManager (plugins read it), and persistent ones are saved to [file].
 */
class CookieStore(private val file: File) : Interceptor {
    private data class Saved(
        val name: String, val value: String, val domain: String, val path: String, val expiresAt: Long,
        val secure: Boolean, val httpOnly: Boolean, val hostOnly: Boolean,
    )

    private val mapper = jacksonObjectMapper()
    private val cookies = LinkedHashMap<String, Cookie>()
    private val writer = Executors.newSingleThreadScheduledExecutor { Thread(it, "cookie-store").apply { isDaemon = true } }
    private var pending: ScheduledFuture<*>? = null

    init {
        runCatching {
            if (file.isFile) {
                val now = System.currentTimeMillis()
                mapper.readValue<List<Saved>>(file).filter { it.expiresAt > now }.forEach { s ->
                    val b = Cookie.Builder().name(s.name).value(s.value).path(s.path).expiresAt(s.expiresAt)
                    if (s.hostOnly) b.hostOnlyDomain(s.domain) else b.domain(s.domain)
                    if (s.secure) b.secure()
                    if (s.httpOnly) b.httpOnly()
                    val c = b.build()
                    cookies[key(c)] = c
                }
            }
        }
    }

    private fun key(c: Cookie) = "${c.domain}|${c.path}|${c.name}"

    override fun intercept(chain: Interceptor.Chain): Response {
        val request = chain.request()
        val url = request.url
        val own = request.header("Cookie").orEmpty()
        val present = own.split(';').mapNotNull { it.substringBefore('=', "").trim().takeIf { n -> n.isNotEmpty() } }.toSet()
        val extra = forUrl(url).filter { it.name !in present }
        val response = if (extra.isEmpty()) chain.proceed(request) else {
            val header = (listOf(own.trim().trimEnd(';')).filter { it.isNotEmpty() } + extra.map { "${it.name}=${it.value}" })
                .joinToString("; ")
            chain.proceed(request.newBuilder().header("Cookie", header).build())
        }
        val received = Cookie.parseAll(url, response.headers)
        if (received.isNotEmpty()) save(url, received)
        return response
    }

    private fun forUrl(url: HttpUrl): List<Cookie> {
        val now = System.currentTimeMillis()
        val stored = synchronized(cookies) {
            cookies.values.removeIf { it.expiresAt < now }
            cookies.values.filter { it.matches(url) }
        }
        // Cookies a plugin put in Android's CookieManager itself (e.g. a solved challenge).
        val names = stored.map { it.name }.toSet()
        val fromManager = runCatching { CookieManager.getInstance().getCookie(url.toString()) }.getOrNull().orEmpty()
            .split(';').mapNotNull { part ->
                val name = part.substringBefore('=', "").trim()
                val value = part.substringAfter('=', "").trim()
                if (name.isEmpty() || name in names) null
                else Cookie.Builder().name(name).value(value).hostOnlyDomain(url.host).build()
            }
        return stored + fromManager
    }

    private fun save(url: HttpUrl, received: List<Cookie>) {
        synchronized(cookies) {
            for (c in received) {
                if (c.expiresAt < System.currentTimeMillis()) cookies.remove(key(c)) else cookies[key(c)] = c
            }
        }
        runCatching {
            val manager = CookieManager.getInstance()
            received.forEach { manager.setCookie(url.toString(), "${it.name}=${it.value}") }
        }
        if (received.any { it.persistent }) scheduleWrite()
    }

    private fun scheduleWrite() = synchronized(this) {
        if (pending?.isDone == false) return
        pending = writer.schedule({ write() }, 2, TimeUnit.SECONDS)
    }

    private fun write() {
        val list = synchronized(cookies) {
            cookies.values.filter { it.persistent }.map {
                Saved(it.name, it.value, it.domain, it.path, it.expiresAt, it.secure, it.httpOnly, it.hostOnly)
            }
        }
        runCatching {
            file.parentFile?.mkdirs()
            val tmp = File(file.parentFile, file.name + ".tmp")
            mapper.writeValue(tmp, list)
            tmp.renameTo(file)
        }
    }

    /** For tests: the stored cookies that would go with [url]. */
    fun cookiesFor(url: String): List<String> = url.toHttpUrlOrNull()?.let { u -> forUrl(u).map { "${it.name}=${it.value}" } }.orEmpty()
}
