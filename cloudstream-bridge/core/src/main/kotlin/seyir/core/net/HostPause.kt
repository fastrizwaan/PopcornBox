package seyir.core.net

import okhttp3.Interceptor
import okhttp3.Response
import java.io.IOException
import java.util.concurrent.ConcurrentHashMap
import java.util.logging.Logger

/**
 * Skips a host that keeps requests hanging. Some file hosts stop answering an address that asked a
 * lot; a plugin then waits its whole time limit on them for every episode, though its other links
 * were there within a second. After [LIMIT] requests in a row without any answer the host's requests
 * fail at once for [FIRST_PAUSE_MS], and longer each time it still does not answer, up to
 * [LONGEST_PAUSE_MS]. Any answer, an error page too, ends the count. A request counts only when
 * another host answered meanwhile: with the network down, no host is to blame.
 */
class HostPause(private val now: () -> Long = { System.nanoTime() / 1_000_000 }) : Interceptor {
    private class Host(var hung: Int = 0, var pause: Long = 0, var until: Long = Long.MIN_VALUE)

    private val hosts = ConcurrentHashMap<String, Host>()

    /** When a host last answered, by host. */
    private val answered = ConcurrentHashMap<String, Long>()

    override fun intercept(chain: Interceptor.Chain): Response {
        val name = chain.request().url.host.lowercase()
        val host = hosts.computeIfAbsent(name) { Host() }
        val started = now()
        if (synchronized(host) { started < host.until }) throw IOException("$name did not answer lately; skipped for now")
        try {
            return chain.proceed(chain.request()).also {
                answered[name] = now()
                synchronized(host) { host.hung = 0; host.pause = 0; host.until = Long.MIN_VALUE }
            }
        } catch (e: IOException) {
            val ended = now()
            if (ended - started >= HUNG_MS && answered.any { (other, at) -> other != name && at >= started }) {
                noteHung(name, host, ended)
            }
            throw e
        }
    }

    private fun noteHung(name: String, host: Host, ended: Long) = synchronized(host) {
        if (ended < host.until) return@synchronized // one of the requests that hung together
        host.hung++
        if (host.hung >= LIMIT) {
            host.pause = (host.pause * 2).coerceIn(FIRST_PAUSE_MS, LONGEST_PAUSE_MS)
            host.until = ended + host.pause
            host.hung = LIMIT - 1 // after the pause, one more is enough
            logger.info("$name does not answer: skipped for ${host.pause / 1000} s")
        }
    }

    companion object {
        const val LIMIT = 3
        const val HUNG_MS = 4_000L
        const val FIRST_PAUSE_MS = 180_000L
        const val LONGEST_PAUSE_MS = 900_000L
        private val logger: Logger = Logger.getLogger("HostPause")
    }
}
