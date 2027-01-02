package popcornbox.app

import android.content.Context
import android.graphics.Color
import android.net.Uri
import android.os.Bundle
import android.util.Log
import android.view.GestureDetector
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.view.WindowManager
import android.widget.Button
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.TextView
import androidx.activity.addCallback
import androidx.appcompat.app.AppCompatActivity
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import androidx.lifecycle.lifecycleScope
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.MediaMetadata
import androidx.media3.common.MimeTypes
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.HttpDataSource
import androidx.media3.exoplayer.DefaultLoadControl
import androidx.media3.exoplayer.DefaultRenderersFactory
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.hls.HlsMediaSource
import androidx.media3.exoplayer.source.DefaultMediaSourceFactory
import androidx.media3.exoplayer.source.MediaSource
import androidx.media3.exoplayer.source.MergingMediaSource
import androidx.media3.exoplayer.source.chosenText
import androidx.media3.session.MediaSession
import androidx.media3.ui.AspectRatioFrameLayout
import androidx.media3.ui.PlayerView
import com.google.gson.JsonObject
import io.github.anilbeesetti.nextlib.media3ext.ffdecoder.NextRenderersFactory
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.util.UUID

/** Plays the streams of [Playback], the chosen one first. One that does not start gives way to the next. */
@UnstableApi
class PlayerActivity : AppCompatActivity() {
    private lateinit var player: ExoPlayer
    private lateinit var session: MediaSession
    private lateinit var view: PlayerView
    private lateinit var bar: LinearLayout
    private lateinit var heading: TextView
    private lateinit var waiting: LinearLayout
    private lateinit var message: TextView
    private lateinit var failed: LinearLayout
    private lateinit var reason: TextView
    private val engine get() = application as PopcornApp
    private var wanted: Wanted? = null
    private var index = 0
    private var started = false
    private var resumeAt = 0.0
    private var opening: Job? = null
    private var subtitleAddresses = emptySet<String>()
    private var withoutSubtitles = false
    private val failures = mutableListOf<String>()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        WindowCompat.setDecorFitsSystemWindows(window, false)
        wanted = Playback.wanted
        index = Playback.index
        if (Playback.streams.isEmpty()) return finish()
        layout()

        val renderers = NextRenderersFactory(this).setExtensionRendererMode(DefaultRenderersFactory.EXTENSION_RENDERER_MODE_ON).setEnableDecoderFallback(true)
        // Small TV sticks have little memory: the buffer is bounded by size before time.
        val memory = (getSystemService(Context.ACTIVITY_SERVICE) as android.app.ActivityManager).memoryClass
        val load = DefaultLoadControl.Builder().setBufferDurationsMs(20_000, 90_000, 1_500, 3_000)
            .setTargetBufferBytes(if (memory < 256) 32 * 1024 * 1024 else 96 * 1024 * 1024).setPrioritizeTimeOverSizeThresholds(false).build()
        player = ExoPlayer.Builder(this, renderers).setLoadControl(load).setSeekBackIncrementMs(10_000).setSeekForwardIncrementMs(10_000)
            .setAudioAttributes(AudioAttributes.Builder().setUsage(C.USAGE_MEDIA).setContentType(C.AUDIO_CONTENT_TYPE_MOVIE).build(), true)
            .setHandleAudioBecomingNoisy(true).build()
        player.addListener(listener)
        view.player = player
        session = MediaSession.Builder(this, player).setId(UUID.randomUUID().toString()).build()

        onBackPressedDispatcher.addCallback(this) { if (view.isControllerFullyVisible && !failed.isShown && started) view.hideController() else finish() }
        lifecycleScope.launch {
            preferences()
            play(index)
        }
        lifecycleScope.launch { while (true) { delay(10_000); if (player.isPlaying) save() } }
    }

    // --- what is on the screen ---------------------------------------------

    private fun layout() {
        val dp = resources.displayMetrics.density
        fun px(n: Int) = (n * dp).toInt()
        fun words(size: Float) = TextView(this).apply { textSize = size; setTextColor(Color.WHITE) }
        fun button(text: String, act: () -> Unit) = Button(this).apply { this.text = text; isAllCaps = false; setOnClickListener { act() } }

        view = PlayerView(this).apply {
            setBackgroundColor(Color.BLACK)
            setShowSubtitleButton(true)
            setShowNextButton(false)
            setShowPreviousButton(false)
            setShowBuffering(PlayerView.SHOW_BUFFERING_WHEN_PLAYING)
            controllerShowTimeoutMs = 4000
            isFocusable = true
            setControllerVisibilityListener(PlayerView.ControllerVisibilityListener { bar.visibility = it; if (it != View.VISIBLE) { bars(); requestFocus() } })
        }
        val taps = GestureDetector(this, object : GestureDetector.SimpleOnGestureListener() {
            override fun onDown(e: MotionEvent) = true
            override fun onSingleTapConfirmed(e: MotionEvent): Boolean { if (view.isControllerFullyVisible) view.hideController() else view.showController(); return true }
            override fun onDoubleTap(e: MotionEvent): Boolean {
                when { e.x < view.width / 3 -> player.seekBack(); e.x > view.width * 2 / 3 -> player.seekForward(); player.isPlaying -> player.pause(); else -> player.play() }
                return true
            }
        })
        @Suppress("ClickableViewAccessibility")
        view.setOnTouchListener { _, event -> taps.onTouchEvent(event) }

        heading = words(18f).apply { maxLines = 2 }
        bar = LinearLayout(this).apply {
            setPadding(px(32), px(20), px(32), px(20))
            setBackgroundColor(0x99000000.toInt())
            gravity = Gravity.CENTER_VERTICAL
            visibility = View.GONE
            addView(heading, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
            addView(button("Fit") {}.apply { setOnClickListener { text = resize() } })
            addView(button("Other stream") { started = false; resumeAt = player.currentPosition / 1000.0; play(index + 1) })
            if (wanted?.next != null) addView(button("Next episode") { nextEpisode() })
        }
        message = words(16f).apply { gravity = Gravity.CENTER; setPadding(px(32), px(16), px(32), 0) }
        waiting = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            addView(ProgressBar(context))
            addView(message)
        }
        reason = words(16f).apply { gravity = Gravity.CENTER; setPadding(0, 0, 0, px(16)) }
        failed = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setPadding(px(48), px(24), px(48), px(24))
            setBackgroundColor(0xdd000000.toInt())
            visibility = View.GONE
            addView(reason)
            addView(LinearLayout(context).apply {
                gravity = Gravity.CENTER
                addView(button("Try again") { play(index) })
                addView(button("Next stream") { play(index + 1) })
                addView(button("Back to the streams") { finish() })
            })
        }
        setContentView(FrameLayout(this).apply {
            addView(view, MATCH_PARENT, MATCH_PARENT)
            addView(bar, FrameLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT, Gravity.TOP))
            addView(waiting, FrameLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT, Gravity.CENTER))
            addView(failed, MATCH_PARENT, MATCH_PARENT)
        })
        bars()
    }

    private fun bars() = WindowInsetsControllerCompat(window, window.decorView).run {
        systemBarsBehavior = WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
        hide(WindowInsetsCompat.Type.systemBars())
    }

    private fun resize(): String {
        val (mode, name) = when (view.resizeMode) {
            AspectRatioFrameLayout.RESIZE_MODE_FIT -> AspectRatioFrameLayout.RESIZE_MODE_ZOOM to "Zoom"
            AspectRatioFrameLayout.RESIZE_MODE_ZOOM -> AspectRatioFrameLayout.RESIZE_MODE_FILL to "Stretch"
            else -> AspectRatioFrameLayout.RESIZE_MODE_FIT to "Fit"
        }
        view.resizeMode = mode
        return name
    }

    // --- opening a stream ---------------------------------------------------

    /** The languages of the settings, and where this was left. */
    private suspend fun preferences() = withContext(Dispatchers.IO) {
        val settings = runCatching { engine.engine("settings.get") }.getOrNull()
        fun languages(key: String) = settings.text(key).split(',', ' ', ';').filter { it.isNotBlank() }.toTypedArray()
        val entry = runCatching {
            engine.engine("library.list", "list" to "continue_watching").asJsonArray.mapNotNull(Title::of).firstOrNull { old ->
                val w = wanted
                w != null && (old.id == w.title.id || old.imdb.isNotEmpty() && old.imdb == w.title.imdb) && old.season == w.episode?.season && old.episode == w.episode?.number
            }
        }.getOrNull()
        withContext(Dispatchers.Main) {
            resumeAt = entry?.position?.takeIf { it > 10 && entry.progress < DONE } ?: 0.0
            val chosen = player.trackSelectionParameters.buildUpon().setPreferredAudioLanguages(*languages("audio-languages"))
            languages("subtitle-languages").let { if (it.isNotEmpty()) chosen.setPreferredTextLanguages(*it) }
            player.trackSelectionParameters = chosen.build()
        }
    }

    private fun play(at: Int) {
        opening?.cancel()
        player.stop()
        started = false
        if (at >= Playback.streams.size) return fail("None of the other streams plays." + failures.takeLast(3).joinToString("") { "\n$it" })
        if (at != index) withoutSubtitles = false
        index = at
        val stream = Playback.streams[at]
        val name = stream.text("stream_title").ifEmpty { stream.text("title") }.ifEmpty { stream.text("name") }.replace('\n', ' ')
        heading.text = "${wanted?.label.orEmpty()}\n$name"
        message.text = "Opening stream ${at + 1} of ${Playback.streams.size}\n$name"
        failed.visibility = View.GONE
        waiting.visibility = View.VISIBLE
        opening = lifecycleScope.launch {
            try {
                val source = withContext(Dispatchers.IO) { prepare(stream) }
                player.setMediaSource(source, if (resumeAt > 0) (resumeAt * 1000).toLong() else C.TIME_UNSET)
                player.playWhenReady = true
                player.prepare()
                delay(START_LIMIT_MS)
                if (!started) next("it did not start in ${START_LIMIT_MS / 1000} seconds")
            } catch (e: kotlinx.coroutines.CancellationException) {
                throw e
            } catch (e: Exception) {
                Log.w(TAG, "opening failed", e)
                next(e.message ?: e.toString())
            }
        }
    }

    /** Off the main thread. */
    private fun prepare(stream: JsonObject): MediaSource {
        val answer = engine.engine("streams.address", "stream" to stream)
        val headers = (answer.asJsonObject["headers"] as? JsonObject)?.entrySet().orEmpty().associate { it.key to it.value.asString }
        var address = Address(answer.text("url"), headers, answer.text("variant"))
        address = when (answer.text("kind")) {
            "direct" -> address.copy(type = Media.type(address))
            "youtube" -> YouTube.address(address.url)
            "torrent" -> throw IllegalStateException("torrents cannot be played here yet")
            else -> throw IllegalStateException("it is a web page, not a video")
        }
        Log.i(TAG, "playing ${address.type ?: "a file"} from ${Uri.parse(address.url).host}")
        val subtitles = if (withoutSubtitles) emptyList() else subtitles(answer.list("subtitles") + Playback.subtitles)
        subtitleAddresses = subtitles.map { it.uri.toString() }.toSet()
        val data = Media.source(address, subtitleAddresses)
        val item = MediaItem.Builder().setUri(address.url).setMimeType(address.type)
            .setMediaMetadata(MediaMetadata.Builder().setTitle(wanted?.label).setArtworkUri(wanted?.title?.poster?.takeIf { it.isNotEmpty() }?.let(Uri::parse)).build()).build()
        val video = if (address.type == MimeTypes.APPLICATION_M3U8 && address.variant.isNotEmpty()) {
            HlsMediaSource.Factory(data).setPlaylistParserFactory(OneVariant(address.variant)).setAllowChunklessPreparation(true).createMediaSource(item)
        } else DefaultMediaSourceFactory(data).createMediaSource(item)
        val sound = address.audio?.let { DefaultMediaSourceFactory(data).createMediaSource(MediaItem.fromUri(it)) }
        val all = listOfNotNull(video, sound) + subtitles.map { chosenText(it, data) }
        return if (all.size == 1) video else MergingMediaSource(true, false, *all.toTypedArray())
    }

    private fun subtitles(found: List<com.google.gson.JsonElement>): List<MediaItem.SubtitleConfiguration> {
        val perLanguage = HashMap<String, Int>()
        return found.filter { it.text("url").startsWith("http") }.distinctBy { it.text("url") }.mapNotNull { s ->
            val language = s.text("lang").ifEmpty { s.text("language") }.ifEmpty { "und" }
            val count = perLanguage.merge(language.lowercase(), 1, Int::plus)!!
            if (count > 2) return@mapNotNull null
            val path = s.text("url").substringBefore('?').lowercase()
            val type = when { path.endsWith(".vtt") -> MimeTypes.TEXT_VTT; path.endsWith(".ass") || path.endsWith(".ssa") -> MimeTypes.TEXT_SSA; path.endsWith(".ttml") -> MimeTypes.APPLICATION_TTML; else -> MimeTypes.APPLICATION_SUBRIP }
            MediaItem.SubtitleConfiguration.Builder(Uri.parse(s.text("url"))).setMimeType(type).setLanguage(language)
                .setLabel(s.text("label").ifEmpty { s.text("name") }.ifEmpty { language } + if (count > 1) " $count" else "").build()
        }.take(MAX_SUBTITLES)
    }

    private val listener = object : Player.Listener {
        override fun onPlaybackStateChanged(state: Int) {
            if (state == Player.STATE_READY && !started) {
                started = true
                opening?.cancel()
                waiting.visibility = View.GONE
                view.requestFocus()
                Log.i(TAG, "started: video ${player.videoFormat?.let { "${it.width}x${it.height} ${it.sampleMimeType}" }}, sound ${player.audioFormat?.sampleMimeType}, ${player.currentTracks.groups.size} tracks, at ${player.currentPosition} of ${player.duration} ms")
            }
            if (state == Player.STATE_ENDED && started) {
                save()
                if (wanted?.next != null) nextEpisode() else finish()
            }
        }

        override fun onPlayerError(error: PlaybackException) {
            val causes = generateSequence(error as Throwable) { it.cause }.take(8).toList()
            val web = causes.filterIsInstance<HttpDataSource.HttpDataSourceException>().firstOrNull()
            Log.w(TAG, "${error.errorCodeName}: ${causes.last()}")
            if (web != null && web.dataSpec.uri.toString() in subtitleAddresses && !withoutSubtitles) {
                withoutSubtitles = true
                resumeAt = maxOf(resumeAt, player.currentPosition / 1000.0)
                return play(index)
            }
            val why = (web as? HttpDataSource.InvalidResponseCodeException)?.let { "the server answered ${it.responseCode}" }
                ?: error.errorCodeName.removePrefix("ERROR_CODE_").replace('_', ' ').lowercase()
            if (!started) return next(why)
            resumeAt = player.currentPosition / 1000.0
            save()
            fail("The stream stopped: $why")
        }
    }

    private fun next(why: String) {
        failures += "Stream ${index + 1}: $why"
        Log.i(TAG, "stream ${index + 1} failed: $why")
        play(index + 1)
    }

    private fun fail(why: String) {
        waiting.visibility = View.GONE
        view.hideController()
        reason.text = why
        failed.visibility = View.VISIBLE
        ((failed.getChildAt(1) as LinearLayout).getChildAt(1) as View).requestFocus()
    }

    // --- where it was left --------------------------------------------------

    private fun save() {
        val w = wanted ?: return
        val position = player.currentPosition / 1000.0
        val duration = player.duration.takeIf { it != C.TIME_UNSET }?.let { it / 1000.0 } ?: return
        if (!started || player.isCurrentMediaItemLive || position < 10 || duration < 60) return
        val done = position / duration >= DONE
        saving.launch {
            runCatching {
                when {
                    !done -> engine.engine("library.add", "list" to "continue_watching", "item" to w.entry(position, duration))
                    w.next != null -> engine.engine("library.add", "list" to "continue_watching", "item" to w.next!!.entry(0.0, 0.0))
                    else -> {
                        engine.engine("library.remove", "list" to "continue_watching", "id" to w.title.id)
                        engine.engine("library.add", "list" to "watched", "item" to w.entry(0.0, 0.0))
                    }
                }
            }.onFailure { Log.w(TAG, "saving the position failed", it) }
        }
    }

    private fun nextEpisode() {
        Playback.next = wanted?.next
        finish()
    }

    override fun onStop() {
        super.onStop()
        if (::player.isInitialized) { save(); player.pause() }
    }

    override fun onDestroy() {
        if (::player.isInitialized) { session.release(); player.release() }
        super.onDestroy()
    }

    private companion object {
        /** From here on it counts as watched. */
        const val DONE = 0.93
        const val START_LIMIT_MS = 30_000L
        const val MAX_SUBTITLES = 16
        /** Outlives the player, one after another. */
        val saving = CoroutineScope(SupervisorJob() + Dispatchers.IO.limitedParallelism(1))
    }
}
