package seyir.core.net

import com.fasterxml.jackson.module.kotlin.jacksonObjectMapper
import okhttp3.Dns
import okhttp3.OkHttpClient
import okhttp3.Request
import java.net.Inet4Address
import java.net.InetAddress
import java.net.URLEncoder
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.TimeUnit

/**
 * Resolves hostnames via direct-IP DNS-over-HTTPS (Cloudflare 1.1.1.1, fallback Google 8.8.8.8),
 * bypassing carrier DNS poisoning (e.g. sinkhole IPs) while falling back to system DNS offline.
 */
class JsonDohDns(
    private val enabled: () -> Boolean = { true },
    private val systemDns: Dns = Dns.SYSTEM,
    private val http: OkHttpClient = OkHttpClient.Builder()
        .connectTimeout(4, TimeUnit.SECONDS)
        .readTimeout(4, TimeUnit.SECONDS)
        .build(),
) : Dns {
    private val mapper = jacksonObjectMapper()
    private val cache = ConcurrentHashMap<String, CachedEntry>()

    override fun lookup(hostname: String): List<InetAddress> {
        val clean = hostname.trim()
        if (!enabled() || clean.isEmpty() || isBypassHost(clean)) {
            return systemDns.lookup(hostname)
        }
        val now = System.currentTimeMillis()
        cache[clean]?.takeIf { it.expiresAtMs > now }?.let { return it.addresses }

        val resolved = queryProvider(clean, "https://1.1.1.1/dns-query?name=")
            .ifEmpty { queryProvider(clean, "https://8.8.8.8/resolve?name=") }
        if (resolved.isNotEmpty()) {
            cache[clean] = CachedEntry(resolved, now + CACHE_TTL_MS)
            return resolved
        }
        return systemDns.lookup(hostname)
    }

    private fun queryProvider(host: String, prefix: String): List<InetAddress> {
        val encoded = URLEncoder.encode(host, Charsets.UTF_8.name())
        val v4 = queryRecordType("$prefix$encoded&type=A")
        if (v4.isNotEmpty()) return v4
        return queryRecordType("$prefix$encoded&type=AAAA")
    }

    private fun queryRecordType(url: String): List<InetAddress> = runCatching {
        val req = Request.Builder().url(url).header("Accept", "application/dns-json").build()
        http.newCall(req).execute().use { res ->
            if (!res.isSuccessful) return@use emptyList()
            parseAnswers(res.body.string())
        }
    }.getOrDefault(emptyList())

    private data class CachedEntry(val addresses: List<InetAddress>, val expiresAtMs: Long)

    companion object {
        private const val CACHE_TTL_MS = 600_000L
        private val IPV4_LITERAL = Regex("""^\d{1,3}(\.\d{1,3}){3}$""")
        private val BYPASS_IPS = setOf("localhost", "1.1.1.1", "1.0.0.1", "8.8.8.8", "8.8.4.4")
        private val mapper = jacksonObjectMapper()

        fun parseAnswers(json: String): List<InetAddress> {
            val answers = mapper.readTree(json).path("Answer")
            if (!answers.isArray) return emptyList()
            val all = answers.mapNotNull { item ->
                val type = item.path("type").asInt(0)
                if (type != 1 && type != 28) return@mapNotNull null
                val raw = item.path("data").asText("").trim()
                if (raw.isEmpty()) null else runCatching { InetAddress.getByName(raw) }.getOrNull()
            }
            val ipv4 = all.filterIsInstance<Inet4Address>()
            return ipv4 + all.filterNot { it is Inet4Address }
        }

        private fun isBypassHost(host: String): Boolean =
            host.lowercase() in BYPASS_IPS || ':' in host || IPV4_LITERAL.matches(host)
    }
}
