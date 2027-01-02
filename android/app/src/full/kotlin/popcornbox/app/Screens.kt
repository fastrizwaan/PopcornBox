package popcornbox.app

import androidx.compose.foundation.background
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Favorite
import androidx.compose.material.icons.filled.Home
import androidx.compose.material.icons.filled.Search
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveableStateHolder
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalSoftwareKeyboardController
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import coil3.compose.AsyncImage
import com.google.gson.JsonObject
import io.github.fastrizwaan.popcornbox.BuildConfig
import kotlinx.coroutines.delay

/** Wide: a TV, a tablet, or a phone on its side. */
@Composable private fun wide() = LocalConfiguration.current.screenWidthDp >= 700
@Composable private fun side() = if (wide()) 40.dp else 16.dp

@Composable
fun App(model: Model) = MaterialTheme(Colors) {
    Surface(Modifier.fillMaxSize(), color = Background) {
        val saved = rememberSaveableStateHolder()
        Box(Modifier.fillMaxSize()) {
            val screen = model.stack.last()
            saved.SaveableStateProvider(screen.key) {
                when (screen) {
                    is Screen.Tab -> Column(Modifier.fillMaxSize().safeDrawingPadding()) {
                        if (wide()) Tabs(model, screen.tab)
                        Box(Modifier.weight(1f)) {
                            when (screen.tab) {
                                Model.Tabs.Home -> Home(model)
                                Model.Tabs.Search -> Search(model)
                                Model.Tabs.Library -> Library(model)
                                Model.Tabs.Plugins -> Plugins(model)
                                Model.Tabs.Settings -> Settings(model)
                            }
                        }
                        if (!wide()) BottomTabs(model, screen.tab)
                    }
                    is Screen.Page -> TitlePage(model, screen)
                    is Screen.Streams -> Streams(model, screen)
                }
            }
            model.notice?.let { text ->
                LaunchedEffect(text) { delay(5000); if (model.notice == text) model.notice = null }
                Text(text, Modifier.align(Alignment.BottomCenter).safeDrawingPadding().padding(24.dp).background(Color(0xfff1f2f5), MaterialTheme.shapes.medium).padding(horizontal = 18.dp, vertical = 12.dp), color = Color.Black)
            }
        }
    }
}

@Composable
private fun Tabs(model: Model, now: Model.Tabs) = Row(Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(horizontal = side(), vertical = 10.dp), Arrangement.spacedBy(8.dp)) {
    Model.Tabs.entries.forEach { tab -> Press(tab.label, strong = tab == now) { model.tab(tab) } }
}

/** On a phone: within reach of the thumb. */
@Composable
private fun BottomTabs(model: Model, now: Model.Tabs) = Row(Modifier.fillMaxWidth().background(Color(0xff191b20)).padding(vertical = 4.dp)) {
    Model.Tabs.entries.forEach { tab ->
        val icon = when (tab) { Model.Tabs.Home -> Icons.Filled.Home; Model.Tabs.Search -> Icons.Filled.Search; Model.Tabs.Library -> Icons.Filled.Favorite; Model.Tabs.Plugins -> Icons.Filled.Add; Model.Tabs.Settings -> Icons.Filled.Settings }
        val color = if (tab == now) Accent else Faint
        Choice({ model.tab(tab) }, Modifier.weight(1f), color = Color.Transparent) {
            Column(Modifier.fillMaxWidth().padding(vertical = 6.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                Icon(icon, null, tint = color)
                Text(tab.label, color = color, maxLines = 1, style = MaterialTheme.typography.labelSmall)
            }
        }
    }
}

// --- home, search, library ---------------------------------------------------

@Composable
private fun Home(model: Model) = LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(bottom = 32.dp)) {
    if (model.resume.isNotEmpty()) item("resume") { Shelf("Continue watching", model.resume, model, onLong = { model.forget(it) }) }
    if (model.homeBusy && model.rows.isEmpty()) item("busy") { Busy("Starting…", Modifier.padding(horizontal = side())) }
    model.homeError?.let { item("error") { Text(it, Modifier.padding(side())) } }
    items(model.rows, { it.key }) { row ->
        LaunchedEffect(row) { if (row.page == 0) model.grow(row) }
        // An empty catalog is left out.
        if (row.titles.isNotEmpty() || !row.ended) Shelf(row.name, row.titles, model, row.busy) { model.grow(row) }
    }
}

@Composable
private fun Shelf(name: String, titles: List<Title>, model: Model, busy: Boolean = false, onLong: ((Title) -> Unit)? = null, more: (() -> Unit)? = null) = Column {
    Heading(name, Modifier.padding(horizontal = side()))
    LazyRow(contentPadding = PaddingValues(horizontal = side(), vertical = 6.dp), horizontalArrangement = Arrangement.spacedBy(14.dp)) {
        itemsIndexed(titles, { _, t -> t.type + t.id }) { i, title ->
            if (more != null && i >= titles.size - 6) LaunchedEffect(titles.size) { more() }
            Poster(title, if (wide()) 138.dp else 118.dp, onLong?.let { { it(title) } }) { model.open(title) }
        }
        if (busy) item { Box(Modifier.height(if (wide()) 207.dp else 177.dp), Alignment.Center) { Busy() } }
    }
}

@Composable
private fun Grid(titles: List<Title>, model: Model) = LazyVerticalGrid(GridCells.Adaptive(if (wide()) 138.dp else 104.dp), Modifier.fillMaxSize(),
    contentPadding = PaddingValues(side(), 8.dp, side(), 32.dp), horizontalArrangement = Arrangement.spacedBy(14.dp), verticalArrangement = Arrangement.spacedBy(16.dp)) {
    items(titles, { it.type + it.id }) { title -> Poster(title, null) { model.open(title) } }
}

@Composable
private fun Field(value: String, label: String, modifier: Modifier = Modifier, url: Boolean = false, done: () -> Unit = {}, change: (String) -> Unit) {
    val keyboard = LocalSoftwareKeyboardController.current
    OutlinedTextField(value, change, modifier, label = { Text(label) }, singleLine = true,
        keyboardOptions = KeyboardOptions(keyboardType = if (url) KeyboardType.Uri else KeyboardType.Text, imeAction = if (url) ImeAction.Done else ImeAction.Search),
        keyboardActions = KeyboardActions { keyboard?.hide(); done() })
}

@Composable
private fun Search(model: Model) = Column(Modifier.fillMaxSize().imePadding()) {
    Row(Modifier.padding(horizontal = side()), Arrangement.spacedBy(12.dp), Alignment.CenterVertically) {
        Field(model.query, "Film or series", Modifier.weight(1f), done = model::search) { model.query = it }
        Press("Search", strong = true) { model.search() }
    }
    if (model.searching) Busy("Searching…", Modifier.padding(horizontal = side()))
    else if (model.searched != null && model.found.isEmpty()) Text("Nothing found for “${model.searched}”.", Modifier.padding(side()), color = Faint)
    Grid(model.found, model)
}

@Composable
private fun Library(model: Model) {
    var list by remember { mutableStateOf(0) }
    val lists = listOf("Favourites" to model.favorites, "Watched" to model.watched, "Continue watching" to model.resume)
    Column(Modifier.fillMaxSize()) {
        Row(Modifier.horizontalScroll(rememberScrollState()).padding(horizontal = side(), vertical = 6.dp), Arrangement.spacedBy(8.dp)) {
            lists.forEachIndexed { i, (name, titles) -> Press("$name ${titles.size}", strong = i == list) { list = i } }
        }
        if (lists[list].second.isEmpty()) Text("Nothing here yet.", Modifier.padding(side()), color = Faint)
        Grid(lists[list].second, model)
    }
}

// --- a title ------------------------------------------------------------------

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun TitlePage(model: Model, page: Screen.Page) {
    val title = page.best
    val json = title.json
    val first = remember { FocusRequester() }
    val left = page.left
    // The episode left unfinished, or the first.
    val now = if (!title.isSeries) null else page.episodes.firstOrNull { left != null && it.season == left.season && it.number == left.episode } ?: page.episodes.firstOrNull()
    val ready = !title.isSeries || now != null
    LaunchedEffect(ready) { if (ready) runCatching { first.requestFocus() } }
    LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(bottom = 40.dp)) {
        item("top") {
            Box(Modifier.fillMaxWidth()) {
                if (title.backdrop.isNotEmpty()) AsyncImage(title.backdrop, null, Modifier.fillMaxWidth().aspectRatio(if (wide()) 2.9f else 1.6f), contentScale = ContentScale.Crop, alpha = .6f)
                Box(Modifier.fillMaxWidth().aspectRatio(if (wide()) 2.9f else 1.6f).background(Brush.verticalGradient(listOf(Color.Transparent, Background))))
                Row(Modifier.fillMaxWidth().safeDrawingPadding().padding(start = side(), end = side(), top = if (wide()) 60.dp else 130.dp), Arrangement.spacedBy(24.dp)) {
                    if (wide() && title.poster.isNotEmpty()) AsyncImage(title.poster, null, Modifier.width(170.dp).aspectRatio(2f / 3f), contentScale = ContentScale.Crop)
                    Column(Modifier.weight(1f)) {
                        Text(title.name, style = MaterialTheme.typography.headlineLarge, fontWeight = FontWeight.Bold)
                        val genres = json.texts("genres").ifEmpty { json.text("genre").split(",").map { it.trim() } }.filter { it.isNotEmpty() }
                        Text(listOf(title.year, title.rating.let { if (it.isEmpty()) "" else "★ $it" }, json.text("runtime"), json.text("certification"), genres.take(3).joinToString()).filter { it.isNotEmpty() }.joinToString("  ·  "),
                            Modifier.padding(vertical = 8.dp), color = Faint)
                        FlowRow(horizontalArrangement = Arrangement.spacedBy(10.dp), verticalArrangement = Arrangement.spacedBy(10.dp), modifier = Modifier.padding(vertical = 8.dp)) {
                            if (ready) {
                                val wanted = Wanted(title, now, page.episodes)
                                val resuming = left != null && left.position > 10
                                Press((if (resuming) "▶  Resume" else "▶  Play") + (now?.let { " ${it.label}" } ?: ""), Modifier.focusRequester(first), strong = true) { model.streams(wanted, auto = true) }
                                Press("Streams") { model.streams(wanted, auto = false) }
                            }
                            Press(if (page.favorite) "♥  Favourite" else "♡  Favourite") { model.toggle(page, "favorites") }
                            Press(if (page.watched) "✓  Watched" else "Mark watched") { model.toggle(page, "watched") }
                        }
                        if (page.busy) Busy()
                        page.error?.let { Text(it, color = Accent) }
                        Text(json.text("description").ifEmpty { json.text("overview") }, Modifier.padding(top = 6.dp))
                        json.texts("cast").take(6).takeIf { it.isNotEmpty() }?.let { Text("With " + it.joinToString(), Modifier.padding(top = 10.dp), color = Faint, style = MaterialTheme.typography.bodyMedium) }
                    }
                }
            }
        }
        if (title.isSeries && !page.busy && page.episodes.isEmpty()) item("none") { Text("No episodes are known for this series.", Modifier.padding(side()), color = Faint) }
        val seasons = page.episodes.map { it.season }.distinct()
        if (seasons.isNotEmpty()) item("seasons") {
            LazyRow(contentPadding = PaddingValues(horizontal = side(), vertical = 16.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                items(seasons) { s -> Press(if (s == 0) "Specials" else "Season $s", strong = s == page.season) { page.season = s } }
            }
        }
        items(page.episodes.filter { it.season == page.season }, { it.label }) { episode ->
            Choice({ model.streams(Wanted(title, episode, page.episodes), auto = false) }, Modifier.padding(horizontal = side(), vertical = 6.dp).fillMaxWidth(), color = Color(0xff191b20), grow = 1.01f) {
                Row(Modifier.padding(10.dp), Arrangement.spacedBy(14.dp), Alignment.CenterVertically) {
                    Box(Modifier.width(if (wide()) 180.dp else 120.dp).aspectRatio(16f / 9f).background(Raised)) {
                        if (episode.image.isNotEmpty()) AsyncImage(episode.image, null, Modifier.fillMaxSize(), contentScale = ContentScale.Crop)
                    }
                    Column(Modifier.weight(1f)) {
                        Text("${episode.number}. ${episode.name}", fontWeight = FontWeight.SemiBold, maxLines = 2, overflow = TextOverflow.Ellipsis)
                        Text(episode.released, color = Faint, style = MaterialTheme.typography.bodySmall)
                        Text(episode.overview, color = Faint, maxLines = 2, overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodySmall)
                    }
                }
            }
        }
    }
}

// --- streams ------------------------------------------------------------------

@Composable
private fun Streams(model: Model, screen: Screen.Streams) = LazyColumn(Modifier.fillMaxSize().safeDrawingPadding(), contentPadding = PaddingValues(side(), 16.dp, side(), 40.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
    item("top") {
        Column {
            Text(screen.wanted.label, style = MaterialTheme.typography.headlineSmall, fontWeight = FontWeight.Bold)
            val count = "${screen.streams.size} streams"
            when {
                screen.auto && screen.busy -> Busy("Looking for the best stream… $count so far")
                screen.busy -> Busy("Searching… $count so far")
                screen.streams.isEmpty() -> Text("No streams were found. Plugins that find them are added under Plugins.", Modifier.padding(vertical = 14.dp), color = Faint)
                else -> Text(count, Modifier.padding(vertical = 10.dp), color = Faint)
            }
            screen.error?.let { Text(it, color = Accent) }
            if (screen.more) Press("Search more plugins") { model.more(screen) }
        }
    }
    itemsIndexed(screen.streams) { i, stream -> StreamLine(stream) { model.play(screen, i) } }
}

@Composable
private fun StreamLine(stream: JsonObject, play: () -> Unit) = Choice(play, Modifier.fillMaxWidth(), color = Color(0xff191b20), grow = 1.01f) {
    Row(Modifier.padding(14.dp), Arrangement.spacedBy(14.dp), Alignment.CenterVertically) {
        Text(stream.text("quality").ifEmpty { "Unknown" }.let { if (it == "Unknown") "?" else it }, Modifier.width(60.dp), color = Accent, fontWeight = FontWeight.Bold)
        Column(Modifier.weight(1f)) {
            val name = stream.text("stream_title").ifEmpty { stream.text("title") }.replace(Regex("\\s*\\n\\s*"), " · ")
            Text(name, maxLines = 3, overflow = TextOverflow.Ellipsis)
            Text(listOf(stream.text("addon_name"), stream.text("size"), if (stream.flag("is_trailer")) "trailer" else "").filter { it.isNotEmpty() }.joinToString("  ·  "), color = Faint, style = MaterialTheme.typography.bodySmall)
        }
    }
}

// --- addons and plugins ---------------------------------------------------------

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun Plugins(model: Model) = LazyColumn(Modifier.fillMaxSize().imePadding(), contentPadding = PaddingValues(side(), 4.dp, side(), 40.dp)) {
    item("add") {
        Column {
            Field(model.address, "Address or short code", Modifier.fillMaxWidth(), url = true) { model.address = it }
            FlowRow(Modifier.padding(vertical = 10.dp), Arrangement.spacedBy(10.dp), Arrangement.spacedBy(10.dp)) {
                Press("Add as Stremio addon") { model.add(Model.Kind.Addon) }
                Press("Add as Nuvio repository") { model.add(Model.Kind.Nuvio) }
                Press("Add as CloudStream repository") { model.add(Model.Kind.CloudStream) }
            }
            model.working?.let { Busy(it) }
        }
    }
    item("addons") { Heading("Stremio addons") }
    items(model.addons) { addon ->
        val url = addon.text("manifest_url")
        val on = addon.text("enabled") != "false"
        Line(addon.text("name"), addon.text("description").ifEmpty { url }) {
            Press(if (on) "On" else "Off", strong = on) { model.change("Changing…") { model.ask("addons.enable", "manifest_url" to url, "enabled" to !on); null } }
            if (!url.startsWith("builtin:")) Press("Remove") { model.change("Removing…") { model.ask("addons.remove", "manifest_url" to url); null } }
        }
    }
    item("nuvio") { Heading("Nuvio plugins") }
    if (model.nuvio.list("repositories").isEmpty()) item("no nuvio") { Text("No repository yet.", color = Faint) }
    items(model.nuvio.list("repositories")) { repo ->
        val url = repo.text("manifest_url")
        Line(repo.text("name"), url) {
            Press("Update") { model.change("Updating…") { model.ask("nuvio.refresh", "manifest_url" to url).asString } }
            Press("Remove") { model.change("Removing…") { model.ask("nuvio.remove", "manifest_url" to url); null } }
        }
    }
    items(model.nuvio.list("providers")) { provider ->
        val on = provider.text("enabled") != "false"
        Line(provider.text("name"), provider.text("description")) {
            Press(if (on) "On" else "Off", strong = on) { model.change("Changing…", home = false) { model.ask("nuvio.enable", "provider_id" to provider.text("id"), "enabled" to !on); null } }
        }
    }
    item("cloud") { Heading("CloudStream plugins") }
    val cloud = model.cloud
    if (cloud.list("repositories").isEmpty()) item("no cloud") { Text("No repository yet.", color = Faint) }
    items(cloud.list("repositories")) { repo ->
        Line(repo.text("name"), repo.text("url")) { Press("Remove") { model.change("Removing…") { model.ask("cloudstream.remove", "url" to repo.text("url")); null } } }
    }
    val installed = (cloud?.get("installed") as? JsonObject)?.entrySet()?.toList().orEmpty()
    items(installed) { (key, plugin) ->
        Line(plugin.text("name").ifEmpty { plugin.text("internal_name") }.ifEmpty { key.substringAfterLast('/') }, "Installed") {
            Press("Uninstall") { model.change("Uninstalling…") { model.ask("cloudstream.uninstall", "keys" to listOf(key)); null } }
        }
    }
    val have = installed.map { it.key }.toSet()
    val offered = cloud.list("plugins").filter { it.text("key") !in have }
    if (offered.isNotEmpty()) {
        item("offered") {
            Column { Heading("${offered.size} more to install"); Field(model.pluginFilter, "Filter by name or language (hi, en…)", Modifier.fillMaxWidth().padding(bottom = 8.dp)) { model.pluginFilter = it } }
        }
        val wanted = model.pluginFilter.trim()
        items(offered.filter { wanted.isEmpty() || it.text("name").contains(wanted, true) || it.text("internal_name").contains(wanted, true) || it.text("language").equals(wanted, true) }) { plugin ->
            Line(plugin.text("name").ifEmpty { plugin.text("internal_name") }, listOf(plugin.text("language"), plugin.texts("tv_types").joinToString(), plugin.text("description")).filter { it.isNotEmpty() }.joinToString("  ·  ")) {
                Press("Install") { model.install(plugin) }
            }
        }
    }
}

// --- settings ---------------------------------------------------------------------

private val LANGUAGES = listOf("en" to "English", "hi" to "Hindi", "ta" to "Tamil", "te" to "Telugu", "ml" to "Malayalam", "kn" to "Kannada", "bn" to "Bengali", "ur" to "Urdu", "pa" to "Punjabi", "mr" to "Marathi",
    "es" to "Spanish", "fr" to "French", "de" to "German", "it" to "Italian", "pt" to "Portuguese", "ru" to "Russian", "ar" to "Arabic", "tr" to "Turkish", "ja" to "Japanese", "ko" to "Korean", "zh" to "Chinese")

@Composable
private fun Settings(model: Model) = LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(side(), 4.dp, side(), 40.dp)) {
    val settings = model.settings
    if (settings == null) { item { Busy() }; return@LazyColumn }
    item { Languages(model, "audio-languages", "Sound in these languages, the first one first") }
    item { Languages(model, "subtitle-languages", "Subtitles in these languages") }
    item { Heading("What is shown") }
    items(listOf("hide-adult-content" to "Hide 18+ titles", "hide-restricted-content" to "Hide R-rated titles too", "kids-safe-mode" to "Kids Safe Mode")) { (key, name) ->
        val on = settings.flag(key)
        Line(name, "") { Press(if (on) "On" else "Off", strong = on) { model.set(key, !on) } }
    }
    item { Text("PopcornBox ${BuildConfig.VERSION_NAME}", Modifier.padding(top = 28.dp), color = Faint) }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun Languages(model: Model, key: String, name: String) = Column {
    val chosen = model.settings.text(key).split(',', ' ').filter { it.isNotBlank() }
    Heading(name)
    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        LANGUAGES.forEach { (code, language) ->
            val at = chosen.indexOf(code)
            Press(if (at >= 0) "${at + 1}. $language" else language, strong = at >= 0) { model.set(key, (if (at >= 0) chosen - code else chosen + code).joinToString(",")) }
        }
    }
    Spacer(Modifier.height(8.dp))
}
