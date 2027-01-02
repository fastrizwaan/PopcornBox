package popcornbox.app

import android.net.Uri
import androidx.media3.common.C
import androidx.media3.common.MimeTypes
import androidx.media3.common.StreamKey
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.DataSource
import androidx.media3.datasource.DataSpec
import androidx.media3.datasource.ResolvingDataSource
import androidx.media3.datasource.TransferListener
import androidx.media3.datasource.okhttp.OkHttpDataSource
import androidx.media3.exoplayer.hls.playlist.DefaultHlsPlaylistParserFactory
import androidx.media3.exoplayer.hls.playlist.HlsMediaPlaylist
import androidx.media3.exoplayer.hls.playlist.HlsMultivariantPlaylist
import androidx.media3.exoplayer.hls.playlist.HlsPlaylist
import androidx.media3.exoplayer.hls.playlist.HlsPlaylistParserFactory
import androidx.media3.exoplayer.upstream.ParsingLoadable
import okhttp3.OkHttpClient
import okhttp3.Request
import java.io.IOException
import java.util.concurrent.TimeUnit

/** An address the player can open. */
data class Address(val url: String, val headers: Map<String, String>, val variant: String = "", val type: String? = null, val audio: String? = null)

@UnstableApi
object Media {
    val http: OkHttpClient = OkHttpClient.Builder().connectTimeout(12, TimeUnit.SECONDS).readTimeout(20, TimeUnit.SECONDS).build()

    /** The stream's headers, and no others, for everything of the stream; subtitles come from other hosts and get none. */
    fun source(address: Address, plain: Set<String>): DataSource.Factory {
        val agent = address.headers.entries.firstOrNull { it.key.equals("User-Agent", true) }?.value
        val web = OkHttpDataSource.Factory(http).setUserAgent(agent)
        val headers = address.headers.filterKeys { !it.equals("User-Agent", true) && !it.equals("Range", true) && !it.equals("Host", true) }
        return DataSource.Factory {
            UndisguisedSource(ResolvingDataSource(web.createDataSource()) { spec ->
                if (spec.uri.toString() in plain) spec else spec.withAdditionalHeaders(headers)
            })
        }
    }

    /** What the address leads to. Names say little here: playlists are called .jpg, and many have no ending at all. */
    fun type(address: Address): String? {
        val path = Uri.parse(address.url).path.orEmpty().lowercase()
        if (path.endsWith(".m3u8")) return MimeTypes.APPLICATION_M3U8
        if (path.endsWith(".mpd")) return MimeTypes.APPLICATION_MPD
        if (listOf(".mp4", ".mkv", ".webm", ".avi", ".m4v", ".mov").any(path::endsWith)) return null
        val request = Request.Builder().url(address.url).apply { address.headers.forEach { (k, v) -> runCatching { header(k, v) } } }.header("Range", "bytes=0-1023").build()
        http.newCall(request).execute().use { answer ->
            if (!answer.isSuccessful) throw IOException("the server answered ${answer.code}")
            val declared = answer.header("Content-Type").orEmpty().lowercase()
            val source = answer.body.source()
            source.request(1024)
            val start = source.buffer.snapshot(minOf(source.buffer.size, 1024L).toInt()).utf8().trimStart('\uFEFF', ' ', '\r', '\n')
            return when {
                start.startsWith("#EXTM3U") || "mpegurl" in declared -> MimeTypes.APPLICATION_M3U8
                "<MPD" in start || "dash+xml" in declared -> MimeTypes.APPLICATION_MPD
                start.startsWith("<!doctype", true) || start.startsWith("<html", true) -> throw IOException("the address is a web page, not a video")
                else -> null
            }
        }
    }
}

/** Offers only the variant a stream stands for, with all its sound and subtitles. */
@UnstableApi
class OneVariant(private val name: String) : HlsPlaylistParserFactory {
    private val usual = DefaultHlsPlaylistParserFactory()

    override fun createPlaylistParser(): ParsingLoadable.Parser<HlsPlaylist> = usual.createPlaylistParser().let { parser ->
        ParsingLoadable.Parser { uri, input -> parser.parse(uri, input).let { if (it is HlsMultivariantPlaylist) only(it) else it } }
    }

    override fun createPlaylistParser(multivariantPlaylist: HlsMultivariantPlaylist, previousMediaPlaylist: HlsMediaPlaylist?): ParsingLoadable.Parser<HlsPlaylist> =
        usual.createPlaylistParser(multivariantPlaylist, previousMediaPlaylist)

    private fun only(all: HlsMultivariantPlaylist): HlsMultivariantPlaylist {
        val wanted = name.substringBefore('?').substringAfter("://").let { if ("://" in name) "/" + it.substringAfter('/') else it }.trimStart('/')
        val index = all.variants.indexOfFirst { it.url.path.orEmpty().trimStart('/').let { p -> p == wanted || p.endsWith("/$wanted") } }
        if (index < 0) return all
        val keys = mutableListOf(StreamKey(HlsMultivariantPlaylist.GROUP_INDEX_VARIANT, index))
        all.audios.indices.forEach { keys += StreamKey(HlsMultivariantPlaylist.GROUP_INDEX_AUDIO, it) }
        all.subtitles.indices.forEach { keys += StreamKey(HlsMultivariantPlaylist.GROUP_INDEX_SUBTITLE, it) }
        return all.copy(keys)
    }
}

/** Some hosts put a small picture in front of each piece of video. This leaves the picture out. */
@UnstableApi
class UndisguisedSource(private val source: DataSource) : DataSource {
    private var head = ByteArray(0)
    private var at = 0

    override fun addTransferListener(listener: TransferListener) = source.addTransferListener(listener)
    override fun getUri(): Uri? = source.uri
    override fun getResponseHeaders(): Map<String, List<String>> = source.responseHeaders

    override fun open(spec: DataSpec): Long {
        head = ByteArray(0)
        at = 0
        val length = source.open(spec)
        if (spec.position != 0L || length in 0..376) return length
        head = read(8)
        if (!isPicture(head)) return length
        head += read(MAX_PICTURE)
        val start = (1..head.size - 377).firstOrNull { head[it] == SYNC && head[it + 188] == SYNC && head[it + 376] == SYNC } ?: return length
        at = start
        return if (length == C.LENGTH_UNSET.toLong()) length else length - start
    }

    private fun read(count: Int): ByteArray {
        val bytes = ByteArray(count)
        var size = 0
        while (size < count) {
            val n = source.read(bytes, size, count - size)
            if (n == C.RESULT_END_OF_INPUT) break
            size += n
        }
        return bytes.copyOf(size)
    }

    private fun isPicture(b: ByteArray): Boolean {
        fun starts(vararg magic: Int) = b.size >= magic.size && magic.indices.all { b[it] == magic[it].toByte() }
        return starts(0x89, 0x50, 0x4e, 0x47) || starts(0xff, 0xd8, 0xff) || starts(0x47, 0x49, 0x46, 0x38) || starts(0x42, 0x4d)
    }

    override fun read(buffer: ByteArray, offset: Int, length: Int): Int {
        if (at >= head.size) return source.read(buffer, offset, length)
        val n = minOf(length, head.size - at)
        head.copyInto(buffer, offset, at, at + n)
        at += n
        return n
    }

    override fun close() = source.close()

    private companion object {
        const val SYNC: Byte = 0x47
        const val MAX_PICTURE = 64 * 1024
    }
}
