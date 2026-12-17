package popcornbox.bridge

import com.fasterxml.jackson.databind.JsonNode
import com.fasterxml.jackson.databind.node.ObjectNode
import com.fasterxml.jackson.module.kotlin.jacksonObjectMapper
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import seyir.core.SeyirLog
import java.io.FileDescriptor
import java.io.FileOutputStream
import java.io.PrintStream
import kotlin.system.exitProcess

/**
 * PopcornBox's CloudStream bridge: one JSON object per line.
 *
 *   stdin : {"id": 1, "method": "search", "params": {...}}
 *   stdout: {"id": 1, "ok": true, "result": ...} or {"id": 1, "ok": false, "error": "..."}
 *
 * Requests run concurrently; each has a deadline ("timeout_ms" in params). The
 * first line written is {"event": "ready", ...}. The process exits when stdin
 * closes, so it never outlives PopcornBox.
 */
const val PROTOCOL_VERSION = 1

/** A provider call without its own limit (CloudStream's and Stream Goat's default). */
const val DEFAULT_TIMEOUT_MS = 45_000L

/** How long a complete link search is reused. */
const val LINK_CACHE_MS = 20 * 60_000L

private val mapper = jacksonObjectMapper()
private lateinit var out: PrintStream

fun main() {
    // Plugins and the CloudStream library print with println: keep stdout for replies.
    out = PrintStream(FileOutputStream(FileDescriptor.out), true, Charsets.UTF_8)
    System.setErr(PrintStream(FileOutputStream(FileDescriptor.err), true, Charsets.UTF_8))
    System.setOut(System.err)
    if (System.getProperty("seyir.log") == null) SeyirLog.setLevelByName("warn")

    val bridge = Bridge()
    val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    emit(mapper.createObjectNode().put("event", "ready").put("protocol", PROTOCOL_VERSION))

    val reader = System.`in`.bufferedReader(Charsets.UTF_8)
    while (true) {
        val line = reader.readLine() ?: break
        if (line.isBlank()) continue
        val request = runCatching { mapper.readTree(line) }.getOrNull()
        if (request == null || !request.isObject) {
            System.err.println("bridge: unreadable request line")
            continue
        }
        val id = request.path("id")
        val method = request.path("method").asText("")
        val params = request.path("params").takeIf { it.isObject } ?: mapper.createObjectNode()
        if (method == "shutdown") {
            reply(id, mapper.createObjectNode().put("bye", true))
            break
        }
        scope.launch {
            val timeoutMs = params.path("timeout_ms").asLong(60_000L).coerceIn(1_000L, 600_000L)
            try {
                val result = withTimeout(timeoutMs) { bridge.handle(method, params) }
                reply(id, result)
            } catch (e: TimeoutCancellationException) {
                fail(id, "timed out after ${timeoutMs / 1000}s")
            } catch (t: Throwable) {
                if (System.getProperty("seyir.log") != null) t.printStackTrace()
                fail(id, "${t::class.simpleName}: ${t.message ?: ""}".trim())
            }
        }
    }
    // stdin closed (PopcornBox quit or crashed): stop at once, whatever is still running.
    runBlocking { runCatching { bridge.close() } }
    exitProcess(0)
}

private fun reply(id: JsonNode, result: Any?) {
    val node = mapper.createObjectNode()
    node.set<JsonNode>("id", id)
    node.put("ok", true)
    node.set<JsonNode>("result", mapper.valueToTree(result))
    emit(node)
}

private fun fail(id: JsonNode, message: String) {
    val node = mapper.createObjectNode()
    node.set<JsonNode>("id", id)
    node.put("ok", false)
    node.put("error", message)
    emit(node)
}

private fun emit(node: ObjectNode) {
    val text = mapper.writeValueAsString(node)
    synchronized(out) { out.println(text) }
}
