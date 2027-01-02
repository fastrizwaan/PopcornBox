package popcornbox.app

import com.google.gson.JsonArray
import com.google.gson.JsonElement
import com.google.gson.JsonObject

// The engine's answers, read leniently: addons and plugins leave fields out, or fill them with another type.

fun JsonElement?.text(key: String): String =
    ((this as? JsonObject)?.get(key))?.takeIf { it.isJsonPrimitive }?.asString?.trim().orEmpty()

fun JsonElement?.number(key: String): Double? = text(key).toDoubleOrNull()
fun JsonElement?.int(key: String): Int? = number(key)?.toInt()
fun JsonElement?.flag(key: String): Boolean = text(key) == "true"
fun JsonElement?.list(key: String): List<JsonElement> = ((this as? JsonObject)?.get(key) as? JsonArray)?.toList().orEmpty()
fun JsonElement?.texts(key: String): List<String> = list(key).filter { it.isJsonPrimitive }.map { it.asString }

/** A film or series as the screens need it, from a catalog, a search, a list of the library or a title's page. */
data class Title(
    val id: String, val type: String, val name: String, val year: String, val poster: String, val backdrop: String, val rating: String,
    val imdb: String, val tmdb: String, val plugin: String, val language: String, val json: JsonObject,
) {
    val isSeries get() = type == "series" || type == "anime" || type == "tv"
    val season get() = json.int("season")
    val episode get() = json.int("episode")
    val progress get() = (json.number("progress") ?: 0.0).toFloat().coerceIn(0f, 1f)
    /** The id a plugin's catalog gave it, when it came from one: with it that plugin opens its own page. */
    val route get() = json.text("card_id").ifEmpty { id }.takeIf { !it.startsWith("tt") && !it.startsWith("tmdb:") }
    val position get() = json.number("position") ?: 0.0

    companion object {
        fun of(json: JsonElement?): Title? {
            val o = json as? JsonObject ?: return null
            val id = o.text("id").ifEmpty { o.text("imdb_id") }
            val name = o.text("title").ifEmpty { o.text("name") }
            if (id.isEmpty() || name.isEmpty()) return null
            val rating = (o.number("imdbRating") ?: o.number("rating") ?: 0.0).takeIf { it > 0 }?.let { "%.1f".format(java.util.Locale.ROOT, it) }.orEmpty()
            return Title(id, o.text("type").ifEmpty { o.text("media_type") }.ifEmpty { "movie" }, name, o.text("year").take(4),
                o.text("poster").ifEmpty { o.text("medium_cover_image") }, o.text("background"), rating, o.text("imdb_id"), o.text("tmdb_id").ifEmpty { o.text("raw_id") },
                o.text("catalog_plugin_id"), o.text("original_language"), o)
        }
    }
}
