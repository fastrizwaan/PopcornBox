package popcornbox.app

import com.google.gson.JsonArray
import com.google.gson.JsonElement
import com.google.gson.JsonObject

/** What the app checks, all through the engine as a real interface would. Each returns what it found, or throws. */
class Checks(private val app: PopcornApp, private val say: (String) -> Unit) {
    private fun engine(method: String, vararg params: Pair<String, Any?>) = app.engine(method, *params)

    private fun JsonElement.text(name: String): String? = (this as? JsonObject)?.get(name)?.takeIf { it.isJsonPrimitive }?.asString

    fun builtIn(): List<Pair<String, () -> String>> = listOf(
        "Engine" to {
            val s = engine("status").asJsonObject
            check(s["nuvio"].asJsonObject["available"].asBoolean) { "Nuvio plugins are not available" }
            check(s["cloudstream"].asJsonObject["available"].asBoolean) { "CloudStream: " + s["cloudstream"].text("message") }
            "${s["methods"].asJsonArray.size()} methods"
        },
        "Catalog from the internet" to {
            val row = engine("catalogs.list", "type" to "movie").asJsonArray.first { it.text("manifest_url")!!.startsWith("builtin:") }
            val items = engine("catalogs.items", "manifest_url" to row.text("manifest_url"), "catalog_id" to row.text("catalog_id"), "type" to "movie").asJsonArray
            check(!items.isEmpty) { "no titles" }
            "${items.size()} titles, first: ${items[0].text("title")}"
        },
        "Nuvio test plugin" to {
            val url = "${app.site}/nuvio/manifest.json"
            engine("nuvio.add", "url" to url)
            try {
                val stream = streams("id" to "tt1254207", "type" to "movie", "title" to "Big Buck Bunny", "year" to "2008", "tmdb_id" to "10378")
                    .firstOrNull { it.text("url") == "https://cdn.example/nuvio.mp4" } ?: error("its stream did not arrive")
                val text = stream.toString()
                check("found tt1254207" in text && "own device refused" in text && "ok 186" in text) { "wrong answer: $text" }
                "request, HTML, encryption and sandbox work"
            } finally {
                engine("nuvio.remove", "manifest_url" to url)
            }
        },
        "CloudStream test plugin" to {
            check("PopcornBoxTest.cs3" in app.assets.list("site/cs").orEmpty()) { "not in this build (see README)" }
            val url = "${app.site}/cs/repo.json"
            engine("cloudstream.add", "url" to url)
            try {
                install(listOf("PopcornBoxTest"))
                val items = browse("PopcornBoxTest") ?: error("its catalog is not listed")
                val film = items.first { it.text("title") == "Sintel" }
                val found = streams("id" to film.text("id"), "type" to "movie", "title" to "Sintel", "year" to "2010", "catalog_plugin_id" to film.text("catalog_plugin_id"))
                    .filter { "cdn.example.invalid" in it.text("url").orEmpty() }
                check(found.size == 2) { "${found.size} streams instead of 2" }
                "${items.size} titles, ${found.size} streams"
            } finally {
                val keys = engine("cloudstream.list").asJsonObject["installed"].asJsonObject.keySet().filter { it.startsWith(url) }
                engine("cloudstream.uninstall", "keys" to keys)
                engine("cloudstream.remove", "url" to url)
            }
        },
    )

    /** Every provider of a Nuvio repository, asked for one title. */
    fun nuvio(url: String, tmdbId: String): String {
        // Left from a run that was stopped.
        engine("nuvio.list").asJsonObject["repositories"].asJsonArray.forEach { engine("nuvio.remove", "manifest_url" to it.text("manifest_url")) }
        say(engine("nuvio.add", "url" to url).asString)
        val film = engine("details", "id" to "tmdb:$tmdbId", "type" to "movie") as? JsonObject ?: error("nothing found for TMDB number $tmdbId")
        say("Searching streams of ${film.text("title")} (${film.text("year")})")
        return summary(streams("id" to (film.text("id") ?: "tmdb:$tmdbId"), "type" to "movie", "title" to film.text("title"), "year" to film.text("year"), "tmdb_id" to tmdbId))
    }

    /** Plugins of a CloudStream repository, one after another: each one's first catalog, and the streams of a title in it. */
    fun cloudstream(url: String, plugins: String): String {
        engine("cloudstream.add", "url" to url)
        val offered = engine("cloudstream.list").asJsonObject["plugins"].asJsonArray.mapNotNull { it.text("internal_name") ?: it.text("internalName") ?: it.text("name") }
        say("The repositories offer: " + offered.take(40).joinToString())
        val names = plugins.split(",").map { it.trim() }.filter { it.isNotEmpty() }
        if (names.isEmpty()) return "Enter a plugin's name and press the button again"
        return names.joinToString("\n", "\n") { name ->
            "$name: " + try { plugin(name) } catch (e: IllegalStateException) { "failed: ${e.message}" }.also { say("$name: $it") }
        }
    }

    private fun plugin(plugin: String): String {
        // The others away, so that what is found is this one's.
        val others = engine("cloudstream.list").asJsonObject["installed"].asJsonObject.keySet().toList()
        if (others.isNotEmpty()) engine("cloudstream.uninstall", "keys" to others)
        install(listOf(plugin))
        val list = engine("cloudstream.list").asJsonObject
        say("Providers: " + list["providers"].asJsonArray.joinToString { it.text("name").orEmpty() } + list["errors"].toString().takeIf { it.length > 2 }?.let { "\nErrors: $it" }.orEmpty())
        val items = browse(plugin) ?: return "Loaded, but it lists no catalog"
        val first = items.firstOrNull() ?: return "Loaded, but its catalog is empty"
        say("${items.size} titles, opening ${first.text("title")}")
        val type = first.text("type") ?: "movie"
        val details = engine("details", "id" to first.text("id"), "type" to type, "title" to first.text("title")).asJsonObject
        val episode = (details["videos"] as? JsonArray)?.firstOrNull()
        return summary(streams("id" to first.text("id"), "type" to type, "title" to first.text("title"), "year" to first.text("year"),
            "season" to episode?.text("season")?.toInt(), "episode" to episode?.text("episode")?.toInt(), "catalog_plugin_id" to first.text("catalog_plugin_id")))
    }

    private fun install(names: List<String>) {
        val result = engine("cloudstream.install", "names" to names).asJsonObject
        check(!result["installed"].asJsonArray.isEmpty) { "not installed: " + result["failed"] }
    }

    /** The first catalog of a CloudStream plugin that has titles; null when it lists none. */
    private fun browse(plugin: String): List<JsonElement>? {
        val rows = listOf("movie", "series").flatMap { type -> engine("catalogs.list", "type" to type).asJsonArray.map { type to it } }
            .filter { (_, row) -> "cloudstream" in row.text("manifest_url").orEmpty() }
            // A plugin's providers may be named differently from the plugin.
            .sortedByDescending { (_, row) -> plugin in row.toString() }
        if (rows.isEmpty()) return null
        return rows.take(4).firstNotNullOfOrNull { (type, row) ->
            engine("catalogs.items", "manifest_url" to row.text("manifest_url"), "catalog_id" to row.text("catalog_id"), "type" to type).asJsonArray.toList().ifEmpty { null }
        } ?: emptyList()
    }

    private fun streams(vararg params: Pair<String, Any?>): List<JsonElement> {
        val job = engine("streams.start", *params).text("job")
        var version = 0
        var found = emptyList<JsonElement>()
        val end = System.nanoTime() + 90_000_000_000
        while (System.nanoTime() < end) {
            val news = engine("streams.poll", "job" to job, "version" to version, "wait" to 5).asJsonObject
            version = news["version"].asInt
            (news["streams"] as? JsonArray)?.let { found = it.toList() }
            if (news["complete"].asBoolean) {
                news.text("error")?.let { error(it) }
                return found
            }
        }
        engine("streams.cancel", "job" to job)
        return found
    }

    private fun summary(streams: List<JsonElement>) = "${streams.size} streams" +
        streams.take(8).joinToString("") { "\n  ${it.text("quality").orEmpty()} ${it.text("title") ?: it.text("name") ?: ""}".replace(Regex(" *\n(?!  )"), " ") }
}
