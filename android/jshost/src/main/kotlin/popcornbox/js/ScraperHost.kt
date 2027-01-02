package popcornbox.js

import com.dokar.quickjs.QuickJs
import com.dokar.quickjs.binding.asyncFunction
import com.dokar.quickjs.binding.function
import com.dokar.quickjs.evaluate
import com.google.gson.Gson
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.asCoroutineDispatcher
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.withTimeoutOrNull
import java.net.InetAddress
import java.nio.charset.Charset
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.TimeoutException

/**
 * Runs the Nuvio runner bundle as Deno does on the desktop: [run] gives it its standard input and returns what it
 * printed. A scraper is third-party code. It gets the web's functions (web.js) and the network, without this device's
 * own addresses and, when hosts are given, only those; no files and no way to Kotlin besides the functions below.
 */
class ScraperHost(private val bundle: String, private val isOwnAddress: (InetAddress) -> Boolean = ScraperNet::isOwnAddress) {
    class Result(val exitCode: Int, val stdout: String, val stderr: String)

    private val web = checkNotNull(ScraperHost::class.java.getResourceAsStream("/popcornbox/web.js")) { "no web.js" }
        .use { it.readBytes().decodeToString() }

    /** Compiled once: parsing half a megabyte for every scraper is slow on a TV. */
    private var compiled: List<ByteArray>? = null

    @Synchronized
    private fun code(js: QuickJs): List<ByteArray> =
        compiled ?: listOf(js.compile(web, "web.js"), js.compile(bundle, "runner.js")).also { compiled = it }

    /** Blocks until the scraper is done; [TimeoutException] when that takes longer than [timeoutMs]. */
    fun run(payload: String, allowedHosts: List<String>?, timeoutMs: Long): Result {
        val out = StringBuilder()
        val err = StringBuilder()
        // One thread per run, with room for the deep recursion of HTML parsing.
        val executor = Executors.newSingleThreadExecutor { Thread(null, it, "scraper", THREAD_STACK).apply { isDaemon = true } }
        val dispatcher = executor.asCoroutineDispatcher()
        // WebAssembly runs on the scraper's own thread, where only an interrupt stops it.
        val stop = watchdog.schedule({ executor.shutdownNow() }, timeoutMs + 100, TimeUnit.MILLISECONDS)
        val net = ScraperNet(allowedHosts?.takeIf { it.isNotEmpty() }, isOwnAddress)
        try {
            return runBlocking(dispatcher) {
                val js = QuickJs.create(dispatcher)
                try {
                    js.memoryLimit = MEMORY_LIMIT
                    js.maxStackSize = JS_STACK
                    define(js, payload, net, out, err)
                    withTimeout(timeoutMs) { code(js).forEach { js.evaluate<Any?>(it) } }
                    Result(0, out.toString(), err.toString())
                } catch (e: TimeoutCancellationException) {
                    throw TimeoutException("the scraper took longer than $timeoutMs ms")
                } catch (e: Exception) {
                    Result(1, out.toString(), err.append(e.message ?: e.toString()).append('\n').toString())
                } finally {
                    net.close()
                    js.close()
                }
            }
        } catch (e: InterruptedException) {
            throw TimeoutException("the scraper took longer than $timeoutMs ms")
        } finally {
            stop.cancel(false)
            executor.shutdownNow()
        }
    }

    private fun define(js: QuickJs, payload: String, net: ScraperNet, out: StringBuilder, err: StringBuilder) {
        val timers = HashMap<Long, CompletableDeferred<Unit>>()
        js.function("__input") { payload }
        js.function("__print") { a ->
            val to = if (a[0] == true) err else out
            if (to.length < OUTPUT_LIMIT) to.append(a[1] as String).append('\n')
            null
        }
        // True when the time passed, false when the timer was cleared: a cleared one must not keep the run going.
        js.asyncFunction("__sleep") { a ->
            val cleared = CompletableDeferred<Unit>()
            timers[long(a[0])] = cleared
            val passed = withTimeoutOrNull(long(a[1]).coerceAtLeast(1)) { cleared.await() } == null
            timers.remove(long(a[0]))
            passed
        }
        js.function("__wake") { a -> timers.remove(long(a[0]))?.complete(Unit); null }
        js.function("__url") { a -> WebUrl.parse(a[0] as String, a[1] as String?)?.let(gson::toJson) }
        js.asyncFunction("__fetch") { a -> net.fetch(long(a[0]), a[1] as String, a[2] as ByteArray?) }
        js.asyncFunction("__read") { a -> net.read(long(a[0])) }
        js.function("__abort") { a -> net.abort(long(a[0])); null }
        js.function("__decode") { a -> decode(a[0] as ByteArray, a[1] as String, a[2] == true) }
        js.function("__encode") { a -> (a[0] as String).encodeToByteArray() }
        js.function("__random") { a -> WebCrypto.random(long(a[0]).toInt()) }
        js.function("__crypto") { a ->
            WebCrypto.run(a[0] as String, a[1] as String, a[2] as ByteArray?, a[3] as ByteArray, a[4] as ByteArray?, long(a[5]).toInt(), a[6] as ByteArray?)
        }
        val wasm = WebAssemblyHost()
        js.function("__wasm") { a -> wasm.run(a[0] as String, long(a[1]).toInt(), a[2] as String, a[3] as ByteArray?) }
    }

    private fun decode(bytes: ByteArray, label: String, fatal: Boolean): String {
        val name = label.trim().lowercase()
        // The web reads every Latin-1 label as Windows-1252.
        val charset = Charset.forName(if (name in LATIN) "windows-1252" else name.ifEmpty { "utf-8" })
        val text = if (fatal) charset.newDecoder().decode(java.nio.ByteBuffer.wrap(bytes)).toString() else String(bytes, charset)
        return text.removePrefix("\uFEFF")
    }

    internal companion object {
        val gson = Gson()
        private val LATIN = setOf("latin1", "iso-8859-1", "ascii", "us-ascii", "l1")
        private val watchdog = Executors.newSingleThreadScheduledExecutor { Thread(it, "scraper-timeout").apply { isDaemon = true } }
        private const val THREAD_STACK = 16L * 1024 * 1024
        private const val JS_STACK = 8L * 1024 * 1024
        private const val MEMORY_LIMIT = 128L * 1024 * 1024
        private const val OUTPUT_LIMIT = 16 * 1024 * 1024

        fun long(value: Any?): Long = (value as Number).toLong()
    }
}
