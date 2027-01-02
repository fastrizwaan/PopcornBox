package popcornbox.app

import com.fasterxml.jackson.module.kotlin.jacksonObjectMapper
import com.google.gson.Gson
import com.google.gson.JsonParser
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.async
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import popcornbox.bridge.Bridge
import popcornbox.js.ScraperHost
import java.util.concurrent.TimeoutException

// What popcornbox_android.py calls. Only text goes over, and nothing is thrown into Python.

class JsHost(bundle: String) {
    private val host = ScraperHost(bundle)
    private val gson = Gson()

    fun run(payload: String, allowedHosts: String, timeoutMs: Long): String = gson.toJson(try {
        val r = host.run(payload, JsonParser.parseString(allowedHosts).asJsonArray.map { it.asString }, timeoutMs)
        mapOf("code" to r.exitCode, "stdout" to r.stdout, "stderr" to r.stderr)
    } catch (e: TimeoutException) {
        mapOf("timeout" to true)
    } catch (t: Throwable) {
        mapOf("code" to 1, "stdout" to "", "stderr" to t.toString())
    })
}

class BridgeHost {
    private val bridge by lazy { Bridge() }
    private val mapper = jacksonObjectMapper()
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    fun call(method: String, params: String, timeoutMs: Long): String = mapper.writeValueAsString(try {
        // In its own job: a plugin that blocks its thread cannot hold up the caller longer than the timeout.
        val work = scope.async { bridge.handle(method, mapper.readTree(params)) }
        val result = runBlocking {
            try {
                withTimeout(timeoutMs.coerceIn(1_000L, 600_000L)) { work.await() }
            } finally {
                work.cancel()
            }
        }
        mapOf("ok" to true, "result" to result)
    } catch (e: TimeoutCancellationException) {
        mapOf("ok" to false, "error" to "timed out after ${timeoutMs / 1000}s")
    } catch (t: Throwable) {
        android.util.Log.w(TAG, "$method failed", t)
        mapOf("ok" to false, "error" to "${t::class.simpleName}: ${t.message ?: ""}".trim())
    })
}
