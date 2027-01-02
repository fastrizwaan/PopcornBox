package seyir.core

import java.io.EOFException
import java.io.InputStream

/** The desktop adds what its Java lacks of Android here (ciphers, root certificates). Android has them. */
object Compat {
    fun install() = Unit
}

// Calls that came to Android 13 and 14; the build puts these in their place.
fun readNBytes(input: InputStream, count: Int): ByteArray {
    val bytes = ByteArray(count)
    var size = 0
    while (size < count) {
        val n = input.read(bytes, size, count - size)
        if (n < 0) break
        size += n
    }
    return if (size == count) bytes else bytes.copyOf(size)
}

fun skipNBytes(input: InputStream, count: Long) {
    val buffer = ByteArray(8192)
    var left = count
    while (left > 0) {
        val n = input.read(buffer, 0, minOf(left, buffer.size.toLong()).toInt())
        if (n < 0) throw EOFException()
        left -= n
    }
}

/** Ordinary threads with the calls of Java 21's Thread.ofVirtual(), which the relay starts its connections with. */
class Threads {
    private var name = "relay"

    fun name(value: String) = apply { name = value }
    fun start(work: Runnable): Thread = unstarted(work).apply { start() }
    fun unstarted(work: Runnable): Thread = Thread(work, name).apply { isDaemon = true }
}
