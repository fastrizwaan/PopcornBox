package popcornbox.app

import com.google.gson.JsonElement
import com.google.gson.JsonObject

/** One episode of a series' page. */
data class Episode(val season: Int, val number: Int, val name: String, val overview: String, val image: String, val released: String) {
    val label get() = "S%02dE%02d".format(season, number)
}

/** What is asked for and played: a film, or one episode of a series. */
data class Wanted(val title: Title, val episode: Episode? = null, val episodes: List<Episode> = emptyList()) {
    val label get() = title.name + (episode?.let { " · ${it.label}" + if (it.name.isNotEmpty()) " · ${it.name}" else "" } ?: title.year.takeIf { it.isNotEmpty() }?.let { " ($it)" }.orEmpty())
    val next get() = episode?.let { e -> episodes.getOrNull(episodes.indexOfFirst { it.season == e.season && it.number == e.number } + 1) }?.let { copy(episode = it) }

    /** The entry of "Continue watching", with the fields the desktop keeps too. */
    fun entry(position: Double, duration: Double): JsonObject = JsonObject().apply {
        for (key in listOf("imdb_id", "tmdb_id", "background", "original_language", "catalog_plugin_id", "card_id", "genres", "overview")) title.json[key]?.let { add(key, it) }
        addProperty("id", title.id)
        addProperty("type", title.type)
        addProperty("title", title.name)
        addProperty("name", title.name)
        addProperty("year", title.year)
        addProperty("poster", title.poster)
        addProperty("medium_cover_image", title.poster)
        episode?.let { addProperty("season", it.season); addProperty("episode", it.number); addProperty("episode_title", it.name) }
        addProperty("position", position)
        addProperty("duration", duration)
        addProperty("progress", if (duration > 0) (position / duration).coerceIn(0.0, 1.0) else 0.0)
    }
}

/** Handed from the list of streams to the player, which is an activity of its own, and back. */
object Playback {
    var wanted: Wanted? = null
    var streams: List<JsonObject> = emptyList()
    var index = 0
    var subtitles: List<JsonElement> = emptyList()
    /** Set by the player when it ends with "next episode". */
    var next: Wanted? = null
}
