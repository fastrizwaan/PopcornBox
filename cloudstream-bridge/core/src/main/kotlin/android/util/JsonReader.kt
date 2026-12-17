package android.util

import com.google.gson.Strictness
import com.google.gson.stream.JsonReader as GsonReader
import com.google.gson.stream.JsonToken as GsonToken
import com.google.gson.stream.JsonWriter as GsonWriter
import com.google.gson.stream.MalformedJsonException as GsonMalformedJsonException
import java.io.Closeable
import java.io.IOException
import java.io.Reader
import java.io.Writer

@Suppress("unused")
enum class JsonToken {
    BEGIN_ARRAY,
    END_ARRAY,
    BEGIN_OBJECT,
    END_OBJECT,
    NAME,
    STRING,
    NUMBER,
    BOOLEAN,
    NULL,
    END_DOCUMENT,
}

@Suppress("unused")
class MalformedJsonException(detailMessage: String?) : IOException(detailMessage)

/** Minimal JVM shim for `android.util.JsonReader`, delegating to bundled Gson's streaming reader. */
@Suppress("unused")
open class JsonReader(reader: Reader) : Closeable {
    private val delegate = GsonReader(reader)

    open fun setLenient(lenient: Boolean) {
        delegate.strictness = if (lenient) Strictness.LENIENT else Strictness.LEGACY_STRICT
    }

    open fun isLenient(): Boolean = delegate.strictness == Strictness.LENIENT

    open fun beginArray() = wrap { delegate.beginArray() }
    open fun endArray() = wrap { delegate.endArray() }
    open fun beginObject() = wrap { delegate.beginObject() }
    open fun endObject() = wrap { delegate.endObject() }
    open fun hasNext(): Boolean = wrap { delegate.hasNext() }
    open fun peek(): JsonToken = wrap { JsonToken.valueOf(delegate.peek().name) }
    open fun nextName(): String = wrap { delegate.nextName() }
    open fun nextString(): String = wrap { delegate.nextString() }
    open fun nextBoolean(): Boolean = wrap { delegate.nextBoolean() }
    open fun nextNull() = wrap { delegate.nextNull() }
    open fun nextDouble(): Double = wrap { delegate.nextDouble() }
    open fun nextLong(): Long = wrap { delegate.nextLong() }
    open fun nextInt(): Int = wrap { delegate.nextInt() }
    open fun skipValue() = wrap { delegate.skipValue() }
    override fun close() = delegate.close()
    override fun toString(): String = delegate.toString()

    private inline fun <T> wrap(block: () -> T): T = try {
        block()
    } catch (e: GsonMalformedJsonException) {
        throw MalformedJsonException(e.message).apply { initCause(e) }
    }
}

/** Minimal JVM shim for `android.util.JsonWriter`. */
@Suppress("unused")
open class JsonWriter(writer: Writer) : Closeable {
    private val delegate = GsonWriter(writer)

    open fun setIndent(indent: String) = delegate.setIndent(indent)
    open fun setLenient(lenient: Boolean) {
        delegate.strictness = if (lenient) Strictness.LENIENT else Strictness.LEGACY_STRICT
    }
    open fun isLenient(): Boolean = delegate.strictness == Strictness.LENIENT
    open fun beginArray(): JsonWriter = apply { delegate.beginArray() }
    open fun endArray(): JsonWriter = apply { delegate.endArray() }
    open fun beginObject(): JsonWriter = apply { delegate.beginObject() }
    open fun endObject(): JsonWriter = apply { delegate.endObject() }
    open fun name(name: String): JsonWriter = apply { delegate.name(name) }
    open fun value(value: String?): JsonWriter = apply { delegate.value(value) }
    open fun value(value: Boolean): JsonWriter = apply { delegate.value(value) }
    open fun value(value: Double): JsonWriter = apply { delegate.value(value) }
    open fun value(value: Long): JsonWriter = apply { delegate.value(value) }
    open fun value(value: Number?): JsonWriter = apply { delegate.value(value) }
    open fun nullValue(): JsonWriter = apply { delegate.nullValue() }
    open fun flush() = delegate.flush()
    override fun close() = delegate.close()
}
