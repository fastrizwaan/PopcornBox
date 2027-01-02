package popcornbox.js

import run.endive.runtime.ByteArrayMemory
import run.endive.runtime.Instance
import run.endive.wasm.Parser
import run.endive.wasm.WasmModule
import run.endive.wasm.types.ExternalType
import run.endive.wasm.types.MemoryLimits
import run.endive.wasm.types.ValType

/**
 * WebAssembly for web.js, interpreted: small modules with which some sites encrypt their answers. A module sees only its
 * own memory; one that wants functions of the page is refused. Made for one run, on its thread.
 */
internal class WebAssemblyHost {
    private val modules = ArrayList<WasmModule>()
    private val instances = ArrayList<Instance>()

    fun run(operation: String, id: Int, text: String, bytes: ByteArray?): Any? = try {
        when (operation) {
            "compile" -> { modules += Parser.parse(bytes!!); modules.size - 1 }
            "instantiate" -> instantiate(modules[id])
            "call" -> call(instances[id], text)
            "read" -> instances[id].memory().let { it.readBytes(0, it.pages() * PAGE) }
            "write" -> { instances[id].memory().write(0, bytes!!); null }
            else -> throw IllegalArgumentException(operation)
        }
    } catch (e: StackOverflowError) {
        throw IllegalStateException("Maximum call stack size exceeded")
    } catch (e: OutOfMemoryError) {
        throw IllegalStateException("Out of memory")
    }

    /** The new instance's number and its exports as JSON. */
    private fun instantiate(module: WasmModule): String {
        check(module.importSection().importCount() == 0) { "imports are not supported" }
        val instance = Instance.builder(module).withMemoryFactory { limits ->
            check(limits.initialPages() <= MAX_PAGES) { "the module wants too much memory" }
            ByteArrayMemory(MemoryLimits(limits.initialPages(), minOf(limits.maximumPages(), MAX_PAGES)))
        }.build()
        instances += instance
        val exports = (0 until module.exportSection().exportCount()).map { module.exportSection().getExport(it) }.map { e ->
            val kind = when (e.exportType()) {
                ExternalType.FUNCTION -> "function"
                ExternalType.MEMORY -> "memory"
                else -> "other"
            }
            mapOf("name" to e.name(), "kind" to kind, "params" to if (kind == "function") instance.exportType(e.name()).params().map(::name) else emptyList())
        }
        return ScraperHost.gson.toJson(mapOf("id" to instances.size - 1, "exports" to exports))
    }

    /** [request] is [name, [arguments as text]]; the answer [[type, value as text]]. */
    private fun call(instance: Instance, request: String): String {
        val (name, arguments) = com.google.gson.JsonParser.parseString(request).asJsonArray.let { it[0].asString to it[1].asJsonArray.map { a -> a.asString } }
        val type = instance.exportType(name)
        val raw = LongArray(arguments.size) { i ->
            when (type.params()[i]) {
                ValType.I32 -> arguments[i].toInt().toLong() and 0xffffffffL
                ValType.I64 -> arguments[i].toLong()
                ValType.F32 -> arguments[i].toDouble().toFloat().toRawBits().toLong() and 0xffffffffL
                ValType.F64 -> arguments[i].toDouble().toRawBits()
                else -> throw IllegalArgumentException("unsupported argument")
            }
        }
        val results = instance.export(name).apply(*raw) ?: LongArray(0)
        return ScraperHost.gson.toJson(type.returns().mapIndexed { i, t ->
            listOf(name(t), when (t) {
                ValType.I32 -> results[i].toInt().toString()
                ValType.F32 -> Float.fromBits(results[i].toInt()).toDouble().toString()
                ValType.F64 -> Double.fromBits(results[i]).toString()
                else -> results[i].toString()
            })
        })
    }

    private fun name(type: ValType) = when (type) {
        ValType.I32 -> "i32"
        ValType.I64 -> "i64"
        ValType.F32 -> "f32"
        ValType.F64 -> "f64"
        else -> "other"
    }

    private companion object {
        const val PAGE = 65536
        const val MAX_PAGES = 512 // 32 MB
    }
}
