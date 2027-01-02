package popcornbox.app

import android.content.Intent
import android.os.Bundle
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.viewModels
import androidx.appcompat.app.AppCompatActivity
import androidx.compose.runtime.LaunchedEffect
import androidx.media3.common.util.UnstableApi
import com.google.gson.JsonObject
import com.lagradost.cloudstream3.CommonActivity
import io.github.fastrizwaan.popcornbox.BuildConfig
import popcornbox.bridge.PluginSet

@UnstableApi
class HomeActivity : AppCompatActivity() {
    private val model: Model by viewModels()
    private var played = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        // Plugins open their dialogs on it.
        PluginSet.activity = this
        CommonActivity.setActivityInstance(this)
        enableEdgeToEdge()
        setContent {
            BackHandler { if (!model.back()) finish() }
            LaunchedEffect(model.startPlayer) {
                if (model.startPlayer) { model.startPlayer = false; played = true; startActivity(Intent(this@HomeActivity, PlayerActivity::class.java)) }
            }
            App(model)
        }
        if (savedInstanceState == null) drive(intent)
    }

    override fun onNewIntent(intent: Intent) { super.onNewIntent(intent); drive(intent) }

    override fun onResume() {
        super.onResume()
        if (played) { played = false; model.returned() }
    }

    override fun onDestroy() {
        if (PluginSet.activity === this) { PluginSet.activity = null; CommonActivity.setActivityInstance(null) }
        super.onDestroy()
    }

    /** Test builds only (-Pdriven): screens by "adb shell am start", without touching the device. */
    private fun drive(intent: Intent) {
        if (!BuildConfig.DRIVEN) return
        fun extra(name: String) = intent.getStringExtra(name)
        val say = { text: String -> android.util.Log.i(TAG, "driven: $text"); Unit }
        model.act {
            extra("nuvio")?.let { say(runCatching { model.ask("nuvio.add", "url" to it).asString }.getOrElse { e -> e.message.orEmpty() }); model.loadHome() }
            extra("cloudstream")?.let { url ->
                model.ask("cloudstream.add", "url" to url)
                extra("plugins")?.let { say(model.ask("cloudstream.install", "names" to it.split(",")).toString()) }
                model.loadHome()
            }
            extra("tab")?.let { model.tab(Model.Tabs.valueOf(it)) }
            extra("query")?.let { model.query = it; model.search() }
            extra("url")?.let {
                Playback.wanted = null
                Playback.streams = listOf(JsonObject().apply { addProperty("url", it); addProperty("title", "Test") })
                Playback.index = 0
                model.startPlayer = true
            }
            extra("open")?.let { id ->
                val title = Title.of(JsonObject().apply { addProperty("id", id); addProperty("type", extra("type") ?: "movie"); addProperty("title", extra("title") ?: id) })!!
                model.open(title)
                val find = extra("find") ?: return@let
                val page = model.stack.last() as Screen.Page
                while (page.busy) kotlinx.coroutines.delay(200)
                model.streams(Wanted(page.best, page.episodes.firstOrNull(), page.episodes), auto = find == "play")
                val screen = model.stack.last() as Screen.Streams
                while (screen.busy) kotlinx.coroutines.delay(500)
                screen.streams.groupBy { it.text("addon_name") }.forEach { (name, s) -> say("$name: ${s.size}") }
                extra("pick")?.let { pick -> screen.streams.indexOfFirst { pick in it.toString() }.let { if (it >= 0) model.play(screen, it) else say("no $pick") } }
            }
        }
    }
}
