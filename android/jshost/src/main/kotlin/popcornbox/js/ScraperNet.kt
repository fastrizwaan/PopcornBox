package popcornbox.js

import com.google.gson.JsonParser
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.runInterruptible
import okhttp3.Call
import okhttp3.Dns
import okhttp3.Headers
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import java.io.ByteArrayOutputStream
import java.io.IOException
import java.net.InetAddress
import java.net.NetworkInterface
import java.net.UnknownHostException
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.TimeUnit

/** What a scraper's fetch may reach, checked for every redirect and for the addresses names resolve to. */
internal class ScraperNet(private val allowedHosts: List<String>?, private val isOwnAddress: (InetAddress) -> Boolean) {
    private val calls = ConcurrentHashMap<Long, Call>()
    private val responses = ConcurrentHashMap<Long, Response>()
    private val aborted = ConcurrentHashMap.newKeySet<Long>()

    @Volatile
    private var closed = false

    private val client = shared.newBuilder().dns(object : Dns {
        override fun lookup(hostname: String): List<InetAddress> = Dns.SYSTEM.lookup(hostname)
            .filterNot(isOwnAddress).ifEmpty { throw UnknownHostException("Not allowed: $hostname") }
    }).build()

    private fun check(url: HttpUrl) {
        val host = url.host
        val named = host == "localhost" || host.endsWith(".localhost")
        // OkHttp does not look up addresses, so they never come by the check above.
        val address = if (':' in host || host.all { it.isDigit() || it == '.' }) InetAddress.getByName(host) else null
        val own = isOwnAddress(InetAddress.getLoopbackAddress()) && named || address != null && isOwnAddress(address)
        if (own || allowedHosts != null && host !in allowedHosts && "$host:${url.port}" !in allowedHosts) {
            throw IOException("Not allowed: $host")
        }
    }

    /** The answer's status and headers as JSON; its body stays open for [read]. */
    suspend fun fetch(id: Long, request: String, body: ByteArray?): String = interruptible {
        val r = JsonParser.parseString(request).asJsonObject
        var url = r["url"].asString.toHttpUrlOrNull() ?: throw IOException("Not a web address: ${r["url"].asString}")
        var method = r["method"].asString
        var content = body
        var headers = r["headers"].asJsonArray.map { it.asJsonArray[0].asString to it.asJsonArray[1].asString }
            // OkHttp unpacks only what it asked for itself, and counts the body's length.
            .filterNot { it.first.lowercase() in setOf("accept-encoding", "content-length", "connection") }
        val timeout = r["timeout"].asLong
        val deadline = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(timeout)
        var redirects = 0
        while (true) {
            check(url)
            if (closed || id in aborted) throw IOException("The request was aborted")
            val needsBody = method in setOf("POST", "PUT", "PATCH")
            val built = Request.Builder().url(url).method(method, content?.toRequestBody() ?: if (needsBody) ByteArray(0).toRequestBody() else null)
            built.headers(Headers.Builder().apply { headers.forEach { (name, value) -> addUnsafeNonAscii(name, value) } }.build())
            val call = client.newCall(built.build())
            if (timeout > 0) {
                val left = TimeUnit.NANOSECONDS.toMillis(deadline - System.nanoTime())
                if (left <= 0) throw IOException(TIMED_OUT)
                call.timeout().timeout(left, TimeUnit.MILLISECONDS)
            }
            calls[id] = call
            if (closed || id in aborted) call.cancel()
            val response = try {
                call.execute()
            } catch (e: java.io.InterruptedIOException) {
                throw IOException(TIMED_OUT)
            }
            val next = if (response.code in REDIRECTS) response.header("Location") else null
            if (next == null || r["redirect"].asString == "manual") {
                responses[id] = response
                if (closed) response.close()
                return@interruptible ScraperHost.gson.toJson(mapOf(
                    "status" to response.code, "statusText" to response.message, "url" to url.toString(),
                    "redirected" to (redirects > 0), "headers" to response.headers.map { listOf(it.first.lowercase(), it.second) }))
            }
            response.close()
            if (r["redirect"].asString == "error") throw IOException("Unexpected redirect")
            if (++redirects > 20) throw IOException("Too many redirects")
            val target = url.resolve(next) ?: throw IOException("Redirect to an address that is not allowed")
            if (response.code == 303 && method != "HEAD" || response.code in 301..302 && method == "POST") {
                method = "GET"
                content = null
                headers = headers.filterNot { it.first.lowercase().startsWith("content-") }
            }
            if (target.host != url.host || target.port != url.port || target.scheme != url.scheme) {
                headers = headers.filterNot { it.first.lowercase() in setOf("authorization", "cookie", "host") }
            }
            url = target
        }
        @Suppress("UNREACHABLE_CODE")
        ""
    }

    suspend fun read(id: Long): ByteArray = interruptible {
        val response = responses.remove(id) ?: throw IOException("The body was already read")
        try {
            response.use {
                val out = ByteArrayOutputStream()
                val buffer = ByteArray(64 * 1024)
                val input = it.body.byteStream()
                while (true) {
                    val n = input.read(buffer)
                    if (n < 0) break
                    out.write(buffer, 0, n)
                    if (out.size() > BODY_LIMIT) throw IOException("The answer is too large")
                }
                out.toByteArray()
            }
        } catch (e: java.io.InterruptedIOException) {
            throw IOException(TIMED_OUT)
        }
    }

    fun abort(id: Long) {
        aborted += id
        calls[id]?.cancel()
    }

    /** Nothing a scraper started outlives its run. */
    fun close() {
        closed = true
        calls.values.forEach { it.cancel() }
        responses.values.forEach { runCatching { it.close() } }
    }

    private suspend fun <T> interruptible(block: () -> T): T = try {
        runInterruptible(Dispatchers.IO, block)
    } catch (e: CancellationException) {
        close()
        throw e
    }

    companion object {
        private const val TIMED_OUT = "Signal timed out."
        private const val BODY_LIMIT = 32 * 1024 * 1024
        private val REDIRECTS = setOf(301, 302, 303, 307, 308)

        private val shared by lazy {
            OkHttpClient.Builder().followRedirects(false).followSslRedirects(false)
                .connectTimeout(15, TimeUnit.SECONDS).readTimeout(30, TimeUnit.SECONDS).build()
        }

        /** Loopback and every address of this device: PopcornBox's own servers listen there. */
        fun isOwnAddress(address: InetAddress): Boolean = address.isLoopbackAddress || address.isAnyLocalAddress ||
            runCatching { NetworkInterface.getByInetAddress(address) != null }.getOrDefault(false)
    }
}
