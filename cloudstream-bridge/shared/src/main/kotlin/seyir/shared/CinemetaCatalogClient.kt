package seyir.shared

import com.fasterxml.jackson.databind.JsonNode
import com.fasterxml.jackson.databind.ObjectMapper
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import java.io.File
import java.io.IOException
import java.net.URLEncoder
import java.nio.charset.StandardCharsets
import java.security.MessageDigest
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.TimeUnit

/**
 * Keyless IMDb-backed metadata + Discover catalog client (Stremio Cinemeta + AniList Anime),
 * cached in memory and on disk so Desktop, Android Phone, and Google TV share one source.
 */
open class CinemetaCatalogClient(
    private val http: () -> OkHttpClient,
    private val cacheDir: File,
    private val log: (String) -> Unit = {},
    private val ttlMillis: Long = TimeUnit.DAYS.toMillis(7),
    private val now: () -> Long = System::currentTimeMillis,
    private val baseUrl: String = "https://v3-cinemeta.strem.io",
) {
    private class Cached(val body: String, val at: Long)

    private val memory = object : LinkedHashMap<String, Cached>(64, 0.75f, true) {
        override fun removeEldestEntry(eldest: MutableMap.MutableEntry<String, Cached>?) = size > MEMORY_ENTRIES
    }

    @Volatile
    private var backoffUntil = 0L
    private val imdbIds = ConcurrentHashMap<Int, String>()

    suspend fun lookup(title: String, year: Int?, typeName: String?, episodeCount: Int = 0): TitleMeta? {
        if (title.isBlank()) return null
        val kinds = kindsFor(typeName, episodeCount)
        if (kinds.isEmpty()) return null
        val term = searchTerm(title)
        val wantedYear = year ?: yearInName(title)
        return withContext(Dispatchers.IO) {
            val candidates = kinds.flatMap { kind -> searchBlocking(kind, term) }
            val best = pickBest(candidates, term, wantedYear) ?: return@withContext null
            val meta = fetchMeta(best.kind, best.id)
            val rating = meta?.rating ?: best.rating
            val genres = meta?.genres?.ifEmpty { best.genres } ?: best.genres
            TitleMeta(rating = rating, genres = genres, year = meta?.year ?: best.year)
        }
    }

    suspend fun discover(
        kinds: List<TmdbKind>,
        genre: String?,
        pages: Int = 1,
        startPage: Int = 0,
    ): List<DiscoverEntry> {
        if (kinds.isEmpty()) return emptyList()
        val encodedGenre = genre?.trim()?.takeIf { it.isNotEmpty() }?.let {
            URLEncoder.encode(it, StandardCharsets.UTF_8).replace("+", "%20")
        }
        return withContext(Dispatchers.IO) {
            coroutineScope {
                kinds.flatMap { kind ->
                    val type = if (kind == TmdbKind.Movie) "movie" else "series"
                    val typeName = if (kind == TmdbKind.Movie) "Movie" else "TvSeries"
                    val first = startPage.coerceAtLeast(0)
                    val count = pages.coerceIn(1, 6)
                    (first until first + count).map { page ->
                        async {
                            val skip = page * 50
                            val extra = listOfNotNull(
                                encodedGenre?.let { "genre=$it" },
                                if (skip > 0) "skip=$skip" else null,
                            ).joinToString("&")
                            val path = if (extra.isEmpty()) "/catalog/$type/top.json" else "/catalog/$type/top/$extra.json"
                            val body = fetch(path) ?: return@async emptyList()
                            parseCatalog(body, kind).map { info ->
                                DiscoverEntry(
                                    title = info.title,
                                    typeName = typeName,
                                    year = info.year,
                                    posterUrl = info.posterUrl,
                                    rating = info.rating,
                                    genres = info.genres,
                                )
                            }
                        }
                    }
                }.awaitAll().flatten()
            }
        }
    }

    suspend fun discoverAnime(
        genre: String?,
        minRating: Double?,
        maxRating: Double?,
        sort: String,
        page: Int = 1,
        anilistUrl: String = ANILIST_URL,
    ): List<DiscoverEntry> = withContext(Dispatchers.IO) {
        val args = buildList {
            add("type: ANIME")
            add("isAdult: false")
            minRating?.let { add("averageScore_greater: ${(it * 10).toInt() - 1}") }
            maxRating?.let { add("averageScore_lesser: ${(it * 10).toInt() + 1}") }
            genre?.trim()?.takeIf { it.isNotEmpty() }?.let { g ->
                add("genre_in: [\"${g.replace("\"", "")}\"]")
            }
            add("sort: $sort")
        }.joinToString(", ")
        val gql = """{"query":"query { Page(page: ${page.coerceAtLeast(1)}, perPage: 40) { media($args) { title { english romaji } averageScore startDate { year } genres coverImage { large } } } }"}"""
        val cacheKey = "anilist:$gql"
        val body = readCache(cacheKey) ?: run {
            if (now() < backoffUntil) return@withContext emptyList()
            try {
                val request = Request.Builder()
                    .url(anilistUrl)
                    .header("Accept", "application/json")
                    .post(gql.toRequestBody("application/json".toMediaType()))
                    .build()
                val client = http().newBuilder().callTimeout(10, TimeUnit.SECONDS).build()
                client.newCall(request).execute().use { resp ->
                    if (resp.isSuccessful) resp.body.string().also { writeCache(cacheKey, it) } else null
                }
            } catch (e: IOException) {
                log("AniList unreachable: ${e.message}")
                null
            } catch (e: RuntimeException) {
                log("AniList request failed: ${e.message}")
                null
            }
        } ?: return@withContext emptyList()
        parseAniList(body)
    }

    /** Convenience catalog query shared by Desktop fallback and Android/Google TV. */
    suspend fun discoverFiltered(
        typeFilter: MediaTypeFilter,
        genre: String?,
        ratingFilter: RatingFilter,
        sort: SearchSort,
        page: Int = 1,
    ): List<DiscoverEntry> {
        if (typeFilter == MediaTypeFilter.Anime) {
            val aniSort = when (sort) {
                SearchSort.Relevance -> "POPULARITY_DESC"
                SearchSort.RatingDesc -> "SCORE_DESC"
                SearchSort.YearDesc -> "START_DATE_DESC"
                SearchSort.YearAsc -> "START_DATE"
            }
            val ani = discoverAnime(genre, ratingFilter.min, ratingFilter.max, aniSort, page)
            if (ani.isNotEmpty()) return filterAndSortDiscover(ani, genre, ratingFilter, sort)
        }
        val kinds = when (typeFilter) {
            MediaTypeFilter.Movies -> listOf(TmdbKind.Movie)
            MediaTypeFilter.Series -> listOf(TmdbKind.Tv)
            MediaTypeFilter.All, MediaTypeFilter.Anime -> listOf(TmdbKind.Movie, TmdbKind.Tv)
        }
        val effectiveGenre = genre ?: if (typeFilter == MediaTypeFilter.Anime) "Animation" else null
        val stride = if (ratingFilter != RatingFilter.All || sort == SearchSort.RatingDesc) 5 else 2
        val raw = discover(kinds, effectiveGenre, pages = stride, startPage = (page - 1) * stride)
        return filterAndSortDiscover(raw, genre, ratingFilter, sort)
    }

    private fun searchTerm(title: String): String =
        title.replace(Regex("""\s*\((?:19|20)\d{2}\)\s*$"""), "").trim().ifEmpty { title }

    private fun searchBlocking(kind: TmdbKind, term: String): List<TmdbInfo> {
        val segment = URLEncoder.encode(term, StandardCharsets.UTF_8).replace("+", "%20")
        val type = if (kind == TmdbKind.Movie) "movie" else "series"
        val body = fetch("/catalog/$type/top/search=$segment.json") ?: return emptyList()
        return parseCatalog(body, kind)
    }

    private fun fetchMeta(kind: TmdbKind, syntheticId: Int): TitleMeta? {
        val imdbId = imdbIds[syntheticId] ?: return null
        val type = if (kind == TmdbKind.Movie) "movie" else "series"
        val body = fetch("/meta/$type/$imdbId.json") ?: return null
        return parseMeta(body)
    }

    private fun parseCatalog(json: String, kind: TmdbKind): List<TmdbInfo> {
        val metas = runCatching { mapper.readTree(json)?.get("metas") }.getOrNull()
        if (metas == null || !metas.isArray) return emptyList()
        return metas.mapNotNull { node ->
            val rawId = text(node, "id") ?: return@mapNotNull null
            val name = text(node, "name") ?: return@mapNotNull null
            val year = parseReleaseYear(text(node, "releaseInfo"))
            val id = rawId.hashCode()
            imdbIds[id] = rawId
            TmdbInfo(
                id = id,
                kind = kind,
                title = name,
                year = year,
                posterUrl = text(node, "poster"),
                rating = parseRating(node.get("imdbRating")),
                genres = parseGenres(node.get("genres")),
            )
        }
    }

    private fun fetch(path: String): String? {
        readCache(path)?.let { return it }
        if (now() < backoffUntil) return null
        return try {
            val request = Request.Builder()
                .url(baseUrl.trimEnd('/') + path)
                .header("Accept", "application/json")
                .build()
            val client = http().newBuilder().callTimeout(10, TimeUnit.SECONDS).build()
            client.newCall(request).execute().use { response ->
                if (response.isSuccessful) {
                    response.body.string().also { writeCache(path, it) }
                } else {
                    if (response.code >= 500 || response.code == 429) backoffUntil = now() + BACKOFF_MILLIS
                    null
                }
            }
        } catch (e: IOException) {
            backoffUntil = now() + BACKOFF_MILLIS
            log("Cinemeta unreachable: ${e.message}")
            null
        } catch (e: RuntimeException) {
            backoffUntil = now() + BACKOFF_MILLIS
            log("Cinemeta request failed: ${e.message}")
            null
        }
    }

    private fun readCache(cacheKey: String): String? {
        val t = now()
        synchronized(memory) { memory[cacheKey] }?.takeIf { t - it.at < ttlMillis }?.let { return it.body }
        val file = cacheFile(cacheKey)
        return runCatching {
            if (file.isFile && t - file.lastModified() < ttlMillis) {
                file.readText(Charsets.UTF_8).also { body -> synchronized(memory) { memory[cacheKey] = Cached(body, file.lastModified()) } }
            } else null
        }.getOrNull()
    }

    private fun writeCache(cacheKey: String, body: String) {
        synchronized(memory) { memory[cacheKey] = Cached(body, now()) }
        runCatching {
            cacheDir.mkdirs()
            cacheFile(cacheKey).writeText(body, Charsets.UTF_8)
        }.onFailure { log("Could not write Cinemeta cache: ${it.message}") }
    }

    private fun cacheFile(cacheKey: String): File {
        val digest = MessageDigest.getInstance("SHA-256").digest(cacheKey.toByteArray(Charsets.UTF_8))
        return File(cacheDir, digest.joinToString("") { "%02x".format(it) }.take(40) + ".json")
    }

    companion object {
        private const val ANILIST_URL = "https://graphql.anilist.co"
        private const val MEMORY_ENTRIES = 300
        private const val BACKOFF_MILLIS = 60_000L
        private val mapper = ObjectMapper()
        private val YEAR_PREFIX = Regex("""^((?:19|20)\d{2})""")

        fun parseAniList(json: String): List<DiscoverEntry> {
            val media = runCatching { mapper.readTree(json)?.get("data")?.get("Page")?.get("media") }.getOrNull()
            if (media == null || !media.isArray) return emptyList()
            return media.mapNotNull { node ->
                val titleNode = node.get("title") ?: return@mapNotNull null
                val title = text(titleNode, "english") ?: text(titleNode, "romaji") ?: return@mapNotNull null
                val score = node.get("averageScore")?.takeIf { it.isNumber }?.asInt()?.takeIf { it > 0 }?.let { it / 10.0 }
                val year = node.get("startDate")?.get("year")?.takeIf { it.isNumber }?.asInt()
                val poster = node.get("coverImage")?.let { text(it, "large") }
                DiscoverEntry(
                    title = title,
                    typeName = "Anime",
                    year = year,
                    posterUrl = poster,
                    rating = score,
                    genres = parseGenres(node.get("genres")),
                )
            }
        }

        fun parseMeta(json: String): TitleMeta? {
            val meta = runCatching { mapper.readTree(json)?.get("meta") }.getOrNull() ?: return null
            if (meta.isNull || !meta.isObject) return null
            return TitleMeta(
                rating = parseRating(meta.get("imdbRating")),
                genres = parseGenres(meta.get("genres")),
                year = parseReleaseYear(text(meta, "releaseInfo")),
            )
        }

        fun parseReleaseYear(raw: String?): Int? =
            raw?.let { YEAR_PREFIX.find(it.trim())?.groupValues?.get(1)?.toIntOrNull() }

        private fun parseRating(node: JsonNode?): Double? {
            if (node == null || node.isNull) return null
            val v = if (node.isNumber) node.asDouble() else node.asText().trim().toDoubleOrNull()
            return v?.takeIf { it in 0.1..10.0 }
        }

        private fun parseGenres(node: JsonNode?): List<String> =
            node?.takeIf { it.isArray }?.mapNotNull { it.asText().trim().takeIf { g -> g.isNotEmpty() } }?.distinct().orEmpty()

        private fun text(node: JsonNode, field: String): String? =
            node.get(field)?.takeIf { !it.isNull }?.asText()?.trim()?.takeIf { it.isNotEmpty() }
    }
}
