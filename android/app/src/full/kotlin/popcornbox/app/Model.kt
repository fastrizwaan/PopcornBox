package popcornbox.app

import android.app.Application
import android.util.Log
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.google.gson.JsonArray
import com.google.gson.JsonElement
import com.google.gson.JsonObject
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/** A row of titles that grows while it is scrolled. */
class Row(val name: String, val type: String, val catalog: JsonElement) {
    val titles = mutableStateListOf<Title>()
    var page = 0
    var busy by mutableStateOf(false)
    var ended by mutableStateOf(false)
    var error by mutableStateOf<String?>(null)
    val key = "$type ${catalog.text("manifest_url")} ${catalog.text("catalog_id")}"
}

sealed class Screen(val key: String) {
    class Tab(val tab: Model.Tabs) : Screen("tab ${tab.name}")
    class Page(val title: Title) : Screen("title ${title.type} ${title.id}") {
        var full by mutableStateOf<Title?>(null)
        var episodes by mutableStateOf(emptyList<Episode>())
        var season by mutableStateOf<Int?>(null)
        var busy by mutableStateOf(true)
        var error by mutableStateOf<String?>(null)
        var left by mutableStateOf<Title?>(null)
        var favorite by mutableStateOf(false)
        var watched by mutableStateOf(false)
        val best get() = full ?: title
    }
    class Streams(val wanted: Wanted, auto: Boolean) : Screen("streams ${wanted.title.id} ${wanted.episode?.label}") {
        var auto by mutableStateOf(auto)
        var streams by mutableStateOf(emptyList<JsonObject>())
        var busy by mutableStateOf(true)
        var more by mutableStateOf(false)
        var error by mutableStateOf<String?>(null)
        var subtitles: List<JsonElement> = emptyList()
        var job: String? = null
        var work: Job? = null
        val start = System.nanoTime()
    }
}

class Model(app: Application) : AndroidViewModel(app) {
    enum class Tabs(val label: String) { Home("Home"), Search("Search"), Library("Library"), Plugins("Plugins"), Settings("Settings") }

    private val engine = app as PopcornApp
    // Few at a time: small devices, and a long wait for streams must not hold up the rest.
    private val quick = Dispatchers.IO.limitedParallelism(6)
    private val slow = Dispatchers.IO.limitedParallelism(4)

    /** For what must still happen when the app is closed. */
    private val leaving = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    val stack = mutableStateListOf<Screen>(Screen.Tab(Tabs.Home))
    var notice by mutableStateOf<String?>(null)

    suspend fun ask(method: String, vararg params: Pair<String, Any?>): JsonElement = withContext(quick) { engine.engine(method, *params) }

    /** Runs [work]; what goes wrong is shown, not thrown. */
    fun act(work: suspend () -> Unit) = viewModelScope.launch {
        try { work() } catch (e: CancellationException) { throw e } catch (e: Exception) { Log.w(TAG, "failed", e); notice = e.message ?: e.toString() }
    }

    init { act { ask("status"); loadHome(); loadLists() } }

    // --- going around -------------------------------------------------------

    fun tab(tab: Tabs) {
        closeAdding()
        while (stack.size > 1) leave()
        stack[0] = Screen.Tab(tab)
        when (tab) {
            Tabs.Library -> act { loadLists() }
            Tabs.Plugins -> act { loadPlugins() }
            Tabs.Settings -> act { loadSettings() }
            else -> {}
        }
    }

    fun back(): Boolean {
        if (stack.size > 1) { leave(); (stack.last() as? Screen.Page)?.let { act { refresh(it) } }; return true }
        if ((stack[0] as Screen.Tab).tab != Tabs.Home) { tab(Tabs.Home); return true }
        return false
    }

    private fun leave() { (stack.removeAt(stack.lastIndex) as? Screen.Streams)?.let(::stop) }

    // --- home ---------------------------------------------------------------

    val rows = mutableStateListOf<Row>()
    var homeBusy by mutableStateOf(true)
    var homeError by mutableStateOf<String?>(null)
    val resume = mutableStateListOf<Title>()

    suspend fun loadHome() {
        homeBusy = true
        homeError = null
        try {
            val found = listOf("movie" to "Films", "series" to "Series").flatMap { (type, kind) ->
                ask("catalogs.list", "type" to type).asJsonArray.map { c ->
                    val name = c.text("display_name").ifEmpty { c.text("catalog_name") }.ifEmpty { c.text("name") }
                    Row(if ("series" in name.lowercase() || "movie" in name.lowercase() || "film" in name.lowercase()) name else "$name · $kind", type, c)
                }
            }.distinctBy { it.key }
            rows.clear()
            rows += found
        } catch (e: IllegalStateException) { homeError = e.message }
        homeBusy = false
    }

    fun grow(row: Row) {
        if (row.busy || row.ended) return
        row.busy = true
        viewModelScope.launch {
            try {
                val page = ask("catalogs.items", "manifest_url" to row.catalog.text("manifest_url"), "catalog_id" to row.catalog.text("catalog_id"), "type" to row.type, "page" to row.page + 1)
                val known = row.titles.mapTo(HashSet()) { it.id }
                val fresh = page.asJsonArray.mapNotNull(Title::of).filter { known.add(it.id) }
                row.titles += fresh
                row.page++
                row.error = null
                if (fresh.isEmpty()) row.ended = true
            } catch (e: IllegalStateException) {
                row.error = e.message
                row.ended = true
            } finally { row.busy = false }
        }
    }

    // --- search -------------------------------------------------------------

    var query by mutableStateOf("")
    val found = mutableStateListOf<Title>()
    var searching by mutableStateOf(false)
    var searched by mutableStateOf<String?>(null)
    private var search: Job? = null

    fun search() {
        val text = query.trim()
        if (text.isEmpty()) return
        search?.cancel()
        searching = true
        search = act {
            try {
                val titles = ask("search", "query" to text).asJsonArray.mapNotNull(Title::of)
                found.clear()
                found += titles.distinctBy { it.type + it.id }
                searched = text
            } finally { if (text == query.trim()) searching = false }
        }
    }

    // --- the library --------------------------------------------------------

    val favorites = mutableStateListOf<Title>()
    val watched = mutableStateListOf<Title>()

    suspend fun loadLists() {
        for ((name, list) in listOf("continue_watching" to resume, "favorites" to favorites, "watched" to watched)) {
            val titles = ask("library.list", "list" to name).asJsonArray.mapNotNull(Title::of)
            list.clear()
            list += titles
        }
    }

    fun toggle(page: Screen.Page, list: String) = act {
        val on = if (list == "favorites") page.favorite else page.watched
        if (on) ask("library.remove", "list" to list, "id" to page.best.id) else ask("library.add", "list" to list, "item" to Wanted(page.best).entry(0.0, 0.0))
        loadLists()
        refresh(page)
    }

    fun forget(title: Title) = act { ask("library.remove", "list" to "continue_watching", "id" to title.id); loadLists() }

    private fun same(a: Title, b: Title) = a.id == b.id || a.imdb.isNotEmpty() && a.imdb == b.imdb || a.tmdb.isNotEmpty() && a.tmdb == b.tmdb && a.isSeries == b.isSeries

    // --- a title's page -----------------------------------------------------

    fun open(title: Title) {
        val page = Screen.Page(title)
        stack += page
        act {
            refresh(page)
            try {
                val answer = ask("details", "id" to title.id, "type" to title.type, "title" to title.name, "year" to title.year.ifEmpty { null })
                (answer as? JsonObject)?.let { o ->
                    // What the card knew and the page does not say: the plugin it came from, above all.
                    for ((key, value) in title.json.entrySet()) if (o.text(key).isEmpty() && key !in setOf("season", "episode", "position", "progress", "duration") && !value.isJsonNull) o.add(key, value)
                    title.route?.let { o.addProperty("card_id", it) }
                    page.full = Title.of(o)
                    page.episodes = o.list("videos").mapNotNull { v ->
                        val season = v.int("season") ?: return@mapNotNull null
                        val number = v.int("episode") ?: v.int("number") ?: return@mapNotNull null
                        Episode(season, number, v.text("title").ifEmpty { v.text("name") }, v.text("overview").ifEmpty { v.text("description") }, v.text("thumbnail"), v.text("released").take(10))
                    }.distinctBy { it.season to it.number }.sortedWith(compareBy({ if (it.season == 0) Int.MAX_VALUE else it.season }, { it.number }))
                }
            } catch (e: IllegalStateException) { page.error = e.message }
            page.busy = false
            refresh(page)
        }
    }

    private suspend fun refresh(page: Screen.Page) {
        loadLists()
        val title = page.best
        page.left = resume.firstOrNull { same(it, title) }
        page.favorite = favorites.any { same(it, title) }
        page.watched = watched.any { same(it, title) }
        if (page.season == null || page.episodes.none { it.season == page.season }) {
            page.season = page.left?.season?.takeIf { s -> page.episodes.any { it.season == s } } ?: page.episodes.firstOrNull()?.season
        }
    }

    // --- streams ------------------------------------------------------------

    /** With [auto] the best stream starts by itself. */
    fun streams(wanted: Wanted, auto: Boolean) {
        val screen = Screen.Streams(wanted, auto)
        stack += screen
        val t = wanted.title
        val e = wanted.episode
        screen.work = act {
            viewModelScope.launch {
                screen.subtitles = runCatching { ask("subtitles", "id" to t.imdb.ifEmpty { t.id }, "type" to t.type, "season" to e?.season, "episode" to e?.number, "title" to t.name) }.getOrNull()?.let { it as? JsonArray }?.toList().orEmpty()
            }
            follow(screen, "streams.start", "id" to t.imdb.ifEmpty { t.id }, "type" to if (e != null) "series" else t.type, "season" to e?.season, "episode" to e?.number, "title" to t.name,
                "year" to t.year.ifEmpty { null }, "tmdb_id" to t.tmdb.ifEmpty { null }, "episode_title" to e?.name?.ifEmpty { null },
                "route_id" to t.route, "catalog_plugin_id" to t.plugin.ifEmpty { null }, "title_language" to t.language.ifEmpty { null })
        }
    }

    fun more(screen: Screen.Streams) {
        val before = screen.job ?: return
        screen.work = act { follow(screen, "streams.more", "job" to before) }
    }

    private suspend fun follow(screen: Screen.Streams, method: String, vararg params: Pair<String, Any?>) {
        screen.busy = true
        screen.more = false
        screen.error = null
        try {
            val job = withContext(slow) { engine.engine(method, *params) }.text("job")
            screen.job = job
            var version = 0
            while (true) {
                val news = withContext(slow) { engine.engine("streams.poll", "job" to job, "version" to version, "wait" to 4) }.asJsonObject
                version = news.int("version") ?: version
                (news["streams"] as? JsonArray)?.let { s -> screen.streams = s.mapNotNull { it as? JsonObject } }
                val complete = news.flag("complete")
                // Started by itself: the best of what came in the first seconds, as the list is best first.
                if (screen.auto && screen.streams.any(::certain) && (complete || (System.nanoTime() - screen.start) / 1e9 > 10)) { play(screen, screen.streams.indexOfFirst(::certain)); return }
                if (complete) {
                    screen.more = news.flag("more_available")
                    screen.error = news.text("error").ifEmpty { null }
                    break
                }
            }
        } catch (e: IllegalStateException) { screen.error = e.message } finally { screen.busy = false }
    }

    /** Not a trailer or some upload: those are for the user to choose. */
    private fun certain(stream: JsonObject) = !stream.flag("is_trailer") && "youtu" !in stream.text("url") && stream.text("url").startsWith("http")

    /** Ends the search: what was found stays. */
    private fun stop(screen: Screen.Streams) {
        val job = screen.job
        screen.work?.cancel()
        screen.busy = false
        if (job != null) leaving.launch { runCatching { ask("streams.cancel", "job" to job) } }
        screen.job = null
    }

    var startPlayer by mutableStateOf(false)

    fun play(screen: Screen.Streams, index: Int) {
        screen.auto = false
        Playback.wanted = screen.wanted
        Playback.streams = screen.streams
        Playback.index = index
        Playback.subtitles = screen.subtitles
        startPlayer = true
        if (screen.busy) viewModelScope.launch { delay(100); stop(screen) }
        act { ask("library.add", "list" to "history", "item" to screen.wanted.entry(0.0, 0.0)) }
    }

    /** Back from the player. */
    fun returned() {
        val next = Playback.next
        Playback.next = null
        if (next != null) {
            if (stack.last() is Screen.Streams) leave()
            streams(next, auto = true)
        } else act { loadLists(); (stack.last() as? Screen.Page)?.let { refresh(it) } }
    }

    // --- addons and plugins -------------------------------------------------

    var addons by mutableStateOf<List<JsonElement>>(emptyList())
    var nuvio by mutableStateOf<JsonObject?>(null)
    var cloud by mutableStateOf<JsonObject?>(null)
    var custom by mutableStateOf<JsonObject?>(null)
    var working by mutableStateOf<String?>(null)
    var address by mutableStateOf("")
    var pluginFilter by mutableStateOf("")

    suspend fun loadPlugins() {
        addons = ask("addons.list").asJsonArray.toList()
        nuvio = ask("nuvio.list").asJsonObject
        cloud = ask("cloudstream.list").asJsonObject
        custom = ask("custom.list").asJsonObject
    }

    /** One change at a time, with its name on the screen; then everything that depends on it is loaded again. */
    fun change(what: String, home: Boolean = true, work: suspend () -> String?) {
        if (working != null) return
        working = what
        act {
            try { work()?.let { notice = it } } finally { working = null }
            loadPlugins()
            if (home) loadHome()
        }
    }

    fun add() {
        val url = address.trim()
        if (url.isEmpty()) { notice = "Type an address or a short code first"; return }
        change("Adding…") { ask("sources.add", "url" to url).text("message").also { address = "" } }
    }

    /** The address of the page that adds from a phone, while it is open. */
    var adding by mutableStateOf<String?>(null)
    fun openAdding() = act {
        adding = withContext(quick) {
            engine.openAdding(object : AddingListener {
                override fun added(text: String) { act { notice = text; loadPlugins(); loadHome() } }
            })
        }
    }
    fun closeAdding() { if (adding != null) { adding = null; leaving.launch { runCatching { engine.closeAdding() } } } }

    fun install(plugin: JsonElement) = change("Installing ${plugin.text("name").ifEmpty { plugin.text("internal_name") }}…") {
        val result = ask("cloudstream.install", "names" to listOf(plugin.text("key").ifEmpty { plugin.text("internal_name") }))
        (result.asJsonObject["failed"] as? JsonObject)?.entrySet()?.firstOrNull()?.let { "Not installed: ${it.value.takeIf { v -> v.isJsonPrimitive }?.asString ?: it.value}" }
    }

    // --- settings -----------------------------------------------------------

    var settings by mutableStateOf<JsonObject?>(null)
    suspend fun loadSettings() { settings = ask("settings.get").asJsonObject }
    fun set(key: String, value: Any) = act {
        ask("settings.set", "key" to key, "value" to value)
        loadSettings()
        if (value is Boolean) { loadHome(); loadLists() }
    }

    override fun onCleared() { stack.filterIsInstance<Screen.Streams>().forEach(::stop) }
}
