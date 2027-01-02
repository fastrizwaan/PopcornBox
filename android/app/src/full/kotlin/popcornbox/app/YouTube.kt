package popcornbox.app

import androidx.media3.common.MimeTypes
import androidx.media3.common.util.UnstableApi
import org.schabi.newpipe.extractor.MediaFormat
import org.schabi.newpipe.extractor.ServiceList
import org.schabi.newpipe.extractor.stream.DeliveryMethod
import org.schabi.newpipe.extractor.stream.StreamInfo
import seyir.core.net.readyForYouTube

/** Turns a YouTube page into what the player can open. */
@UnstableApi
object YouTube {
    fun address(page: String): Address {
        readyForYouTube(Media.http)
        val info = StreamInfo.getInfo(ServiceList.YouTube, page)
        info.hlsUrl?.takeIf { it.isNotEmpty() }?.let { return Address(it, emptyMap(), type = MimeTypes.APPLICATION_M3U8) }
        val sound = info.audioStreams.filter { it.isUrl && it.deliveryMethod == DeliveryMethod.PROGRESSIVE_HTTP }.maxByOrNull { it.averageBitrate }
        // Every device plays H.264 in MP4.
        val picture = info.videoOnlyStreams.filter { it.isUrl && it.deliveryMethod == DeliveryMethod.PROGRESSIVE_HTTP && it.format == MediaFormat.MPEG_4 && it.height <= 1080 }
            .maxWithOrNull(compareBy({ it.height }, { it.codec.orEmpty().startsWith("avc") }))
        if (sound != null && picture != null) return Address(picture.content, emptyMap(), audio = sound.content)
        val both = info.videoStreams.filter { it.isUrl }.maxByOrNull { it.height } ?: throw IllegalStateException("YouTube gave no video")
        return Address(both.content, emptyMap())
    }
}
