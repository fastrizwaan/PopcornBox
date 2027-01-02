package popcornbox.js

import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull

/** The parts of an address as the web's URL names them. */
internal object WebUrl {
    private val OTHER = Regex("""^([a-zA-Z][a-zA-Z0-9+.-]*:)(?://([^/?#]*))?([^?#]*)(\?[^#]*)?(#.*)?$""", RegexOption.DOT_MATCHES_ALL)

    fun parse(text: String, base: String?): Map<String, String>? {
        val trimmed = text.trim()
        val web = trimmed.toHttpUrlOrNull() ?: base?.trim()?.toHttpUrlOrNull()?.resolve(trimmed)
        if (web != null) return parts(web)
        val m = OTHER.find(trimmed) ?: return null
        if (m.groupValues[1].lowercase() in setOf("http:", "https:")) return null
        return mapOf("protocol" to m.groupValues[1].lowercase(), "username" to "", "password" to "",
            "hostname" to m.groupValues[2].substringBeforeLast(':'), "port" to m.groupValues[2].substringAfterLast(':', ""),
            "pathname" to m.groupValues[3], "search" to m.groupValues[4].takeIf { it != "?" }.orEmpty(),
            "hash" to m.groupValues[5].takeIf { it != "#" }.orEmpty(), "origin" to "null")
    }

    private fun parts(u: HttpUrl): Map<String, String> {
        val host = if (':' in u.host) "[${u.host}]" else u.host
        val port = if (u.port == HttpUrl.defaultPort(u.scheme)) "" else u.port.toString()
        return mapOf("protocol" to u.scheme + ":", "username" to u.encodedUsername, "password" to u.encodedPassword,
            "hostname" to host, "port" to port, "pathname" to u.encodedPath,
            "search" to u.encodedQuery?.takeIf { it.isNotEmpty() }?.let { "?$it" }.orEmpty(),
            "hash" to u.encodedFragment?.takeIf { it.isNotEmpty() }?.let { "#$it" }.orEmpty(),
            "origin" to u.scheme + "://" + host + if (port.isEmpty()) "" else ":$port")
    }
}
