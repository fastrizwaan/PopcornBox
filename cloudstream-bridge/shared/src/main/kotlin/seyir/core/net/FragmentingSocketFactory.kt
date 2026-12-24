package seyir.core.net

import java.io.FilterOutputStream
import java.io.OutputStream
import java.net.InetAddress
import java.net.Socket
import java.net.SocketAddress
import javax.net.SocketFactory

/**
 * Socket factory for networks that reset some TLS connections: splits an outgoing TLS ClientHello across two TLS records
 * around the middle of the SNI hostname unless the host is in [TlsSplitPolicy.unsplitHosts].
 */
class FragmentingSocketFactory(
    private val fragmentCount: Int = 64,
    private val fragmentSize: Int = 1,
    private val enabled: () -> Boolean = { true },
) : SocketFactory() {
    private fun wrap(base: Socket): Socket =
        if (enabled()) FragmentingSocket(fragmentCount, fragmentSize) else base

    override fun createSocket(): Socket = wrap(Socket())

    override fun createSocket(host: String, port: Int): Socket =
        createSocket().apply { connect(java.net.InetSocketAddress(host, port)) }

    override fun createSocket(host: String, port: Int, localHost: InetAddress, localPort: Int): Socket =
        createSocket().apply {
            bind(java.net.InetSocketAddress(localHost, localPort))
            connect(java.net.InetSocketAddress(host, port))
        }

    override fun createSocket(host: InetAddress, port: Int): Socket =
        createSocket().apply { connect(java.net.InetSocketAddress(host, port)) }

    override fun createSocket(address: InetAddress, port: Int, localAddress: InetAddress, localPort: Int): Socket =
        createSocket().apply {
            bind(java.net.InetSocketAddress(localAddress, localPort))
            connect(java.net.InetSocketAddress(address, port))
        }
}

private class FragmentingSocket(
    private val fragmentCount: Int,
    private val fragmentSize: Int,
) : Socket() {
    private var output: OutputStream? = null

    override fun connect(endpoint: SocketAddress?, timeout: Int) {
        tcpNoDelay = true
        super.connect(endpoint, timeout)
    }

    @Synchronized
    override fun getOutputStream(): OutputStream =
        output ?: FragmentingOutputStream(super.getOutputStream(), fragmentCount, fragmentSize).also { output = it }
}

private class FragmentingOutputStream(
    out: OutputStream,
    private val fragmentCount: Int,
    private val fragmentSize: Int,
) : FilterOutputStream(out) {
    private var firstWrite = true

    override fun write(b: ByteArray, off: Int, len: Int) {
        if (!firstWrite) {
            out.write(b, off, len)
            return
        }
        firstWrite = false

        val serverName = TlsRecordSplitter.serverName(b, off, len)
        if (serverName != null && serverName in TlsSplitPolicy.unsplitHosts) {
            out.write(b, off, len)
            return
        }

        TlsRecordSplitter.split(b, off, len)?.let { records ->
            records.forEach { out.write(it); out.flush() }
            return
        }

        var pos = 0
        var sent = 0
        while (pos < len && sent < fragmentCount) {
            val n = minOf(fragmentSize, len - pos)
            out.write(b, off + pos, n)
            out.flush()
            pos += n
            sent++
        }
        if (pos < len) out.write(b, off + pos, len - pos)
        out.flush()
    }

    override fun write(b: Int) {
        firstWrite = false
        out.write(b)
    }
}
