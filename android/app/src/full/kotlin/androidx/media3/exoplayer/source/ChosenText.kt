package androidx.media3.exoplayer.source

import androidx.media3.common.C
import androidx.media3.common.Format
import androidx.media3.common.MediaItem
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.DataSource
import androidx.media3.extractor.ExtractorsFactory
import androidx.media3.extractor.text.DefaultSubtitleParserFactory
import androidx.media3.extractor.text.SubtitleExtractor

/**
 * A subtitle file that is fetched when it is chosen, as DefaultMediaSourceFactory does it for the files of a MediaItem.
 * It is in this package because Media3 keeps that option to itself, and a source of our own (one variant of an HLS
 * master) needs it too.
 */
@UnstableApi
fun chosenText(subtitle: MediaItem.SubtitleConfiguration, data: DataSource.Factory): MediaSource {
    val parsers = DefaultSubtitleParserFactory()
    val format = Format.Builder().setSampleMimeType(subtitle.mimeType).setLanguage(subtitle.language).setLabel(subtitle.label)
        .setSelectionFlags(subtitle.selectionFlags).setRoleFlags(subtitle.roleFlags).build()
    val shown = format.buildUpon().setSampleMimeType(androidx.media3.common.MimeTypes.APPLICATION_MEDIA3_CUES).setCodecs(format.sampleMimeType)
        .setCueReplacementBehavior(parsers.getCueReplacementBehavior(format)).build()
    return ProgressiveMediaSource.Factory(data, ExtractorsFactory { arrayOf(SubtitleExtractor(parsers.create(format), null)) })
        .enableLazyLoadingWithSingleTrack(C.TRACK_TYPE_TEXT, shown).createMediaSource(MediaItem.fromUri(subtitle.uri))
}
