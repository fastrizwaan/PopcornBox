package seyir.core.net

import okhttp3.Interceptor
import okhttp3.Response
import java.io.EOFException
import java.io.IOException
import java.net.SocketException
import java.util.concurrent.ConcurrentHashMap
import java.util.logging.Logger
import javax.net.ssl.SSLException

/** Remembers hosts that reject split ClientHello TLS records. */
object TlsSplitPolicy {
    val unsplitHosts: MutableSet<String> = ConcurrentHashMap.newKeySet()
}

/** Retries HTTPS requests once without TLS splitting if handshake fails immediately. */
class SplitFallbackInterceptor(
    private val enabled: () -> Boolean = { true },
) : Interceptor {
    override fun intercept(chain: Interceptor.Chain): Response {
        val request = chain.request()
        val host = request.url.host.lowercase()
        if (!enabled() || !request.isHttps || host in TlsSplitPolicy.unsplitHosts) {
            return chain.proceed(request)
        }
        try {
            return chain.proceed(request)
        } catch (e: IOException) {
            if (!isHandshakeFailure(e) || chain.call().isCanceled()) throw e
            TlsSplitPolicy.unsplitHosts += host
            try {
                return chain.proceed(request).also {
                    logger.info("$host rejected split TLS ClientHello; retrying unsplit")
                }
            } catch (retry: IOException) {
                TlsSplitPolicy.unsplitHosts -= host
                e.addSuppressed(retry)
                throw e
            }
        }
    }

    private fun isHandshakeFailure(e: IOException): Boolean =
        e is SSLException || e is EOFException || (e is SocketException && e !is java.net.ConnectException)

    private companion object {
        val logger: Logger = Logger.getLogger("TlsSplit")
    }
}
