package seyir.shared

import com.lagradost.cloudstream3.MainAPI
import com.lagradost.cloudstream3.MovieSearchResponse
import com.lagradost.cloudstream3.SearchResponse
import com.lagradost.cloudstream3.TvSeriesSearchResponse
import java.text.Normalizer
import java.util.Locale
import kotlin.math.abs

enum class TmdbKind(val path: String) {
    Movie("movie"),
    Tv("tv"),
}

data class TmdbInfo(
    val id: Int,
    val kind: TmdbKind,
    val title: String,
    val originalTitle: String? = null,
    val year: Int? = null,
    val overview: String? = null,
    val posterUrl: String? = null,
    val backdropUrl: String? = null,
    val rating: Double? = null,
    val voteCount: Int = 0,
    val genres: List<String> = emptyList(),
)

data class TitleMeta(
    val rating: Double? = null,
    val genres: List<String> = emptyList(),
    val year: Int? = null,
)

fun TitleMeta?.hasData(): Boolean = this != null && (rating != null || genres.isNotEmpty())

data class DiscoverEntry(
    val title: String,
    val typeName: String,
    val year: Int? = null,
    val posterUrl: String? = null,
    val rating: Double? = null,
    val genres: List<String> = emptyList(),
    val provider: String? = null,
    val url: String? = null,
    val posterHeaders: Map<String, String>? = null,
)

private val YEAR_SUFFIX = Regex("""\s*\((?:19|20)\d{2}\)\s*$""")
private val YEAR_IN_NAME = Regex("""\(((?:19|20)\d{2})\)\s*$""")
private val NON_ALNUM = Regex("""[^\p{L}\p{N}]+""")
private val DIACRITICS = Regex("""\p{Mn}+""")
private val TRAILING_NOISE = listOf("full izle", "izle", "turkce dublaj", "turkce altyazili", "altyazili", "dublaj", "watch online")

fun normalizeCatalogTitle(text: String): String {
    val noYear = text.replace(YEAR_SUFFIX, "")
    val lower = noYear.replace('ı', 'i').replace('İ', 'i').lowercase(Locale.ROOT)
    val plain = Normalizer.normalize(lower, Normalizer.Form.NFD).replace(DIACRITICS, "")
    var result = plain.replace('&', ' ').replace(NON_ALNUM, " ").trim()
    var changed = true
    while (changed) {
        changed = false
        for (noise in TRAILING_NOISE) {
            if (result.endsWith(" $noise")) {
                result = result.removeSuffix(noise).trim()
                changed = true
            }
        }
    }
    return result
}

fun yearInName(name: String): Int? = YEAR_IN_NAME.find(name.trim())?.groupValues?.get(1)?.toIntOrNull()

fun kindsFor(typeName: String?, episodeCount: Int = 0): List<TmdbKind> = when (typeName) {
    "Movie", "AnimeMovie" -> listOf(TmdbKind.Movie)
    "TvSeries", "Anime", "OVA", "AsianDrama" -> listOf(TmdbKind.Tv)
    "Live", "Music", "AudioBook", "Audio", "Podcast", "NSFW", "CustomMedia", "Video" -> emptyList()
    else -> if (episodeCount > 1) listOf(TmdbKind.Tv) else listOf(TmdbKind.Movie, TmdbKind.Tv)
}

fun pickBest(candidates: List<TmdbInfo>, title: String, year: Int? = null): TmdbInfo? {
    val query = normalizeCatalogTitle(title)
    if (query.isEmpty()) return null
    val titled = candidates.filter { c ->
        query == normalizeCatalogTitle(c.title) || (c.originalTitle != null && query == normalizeCatalogTitle(c.originalTitle))
    }
    if (titled.isEmpty()) return null
    val wanted = year ?: yearInName(title)
    if (wanted == null) return titled.singleOrNull()
    val near = titled.filter { c -> c.year != null && abs(c.year - wanted) <= 1 }
    if (near.isEmpty()) return null
    val exact = near.filter { it.year == wanted }
    return when {
        exact.size == 1 -> exact.first()
        exact.isEmpty() && near.size == 1 -> near.first()
        else -> null
    }
}

enum class MediaTypeFilter(val label: String, val typeNames: Set<String>) {
    All("All", emptySet()),
    Movies("Movie", setOf("Movie", "AnimeMovie")),
    Series("TV series", setOf("TvSeries", "OVA", "AsianDrama")),
    Anime("Anime", setOf("Anime", "AnimeMovie", "OVA")),
    ;

    fun matchesProvider(api: MainAPI): Boolean =
        this == All || api.supportedTypes.any { it.name in typeNames }

    fun matchesItem(item: SearchResponse, fallbackProviderTypes: Set<String> = emptySet()): Boolean {
        if (this == All) return true
        val typeName = item.type?.name
        if (typeName != null) return typeName in typeNames
        return fallbackProviderTypes.size == 1 && fallbackProviderTypes.first() in typeNames
    }

    companion object {
        fun fromDiscoverType(typeName: String?): MediaTypeFilter = when (typeName) {
            "Movie", "AnimeMovie" -> Movies
            "TvSeries", "OVA", "AsianDrama" -> Series
            "Anime" -> Anime
            else -> All
        }
    }
}

enum class RatingFilter(val label: String, val min: Double?, val max: Double?) {
    All("All ratings", null, null),
    SixPlus("★ 6+", 6.0, null),
    SevenPlus("★ 7+", 7.0, null),
    SevenToEight("★ 7–8", 7.0, 8.0),
    EightToNine("★ 8–9", 8.0, 9.0),
    EightPlus("★ 8+", 8.0, null),
    NinePlus("★ 9+", 9.0, null),
    ;

    fun matches(rating: Double?, includeUnrated: Boolean = false): Boolean {
        if (this == All) return true
        if (rating == null) return includeUnrated
        return (min == null || rating >= min) && (max == null || rating <= max)
    }
}

enum class SearchSort(val label: String) {
    Relevance("Relevance"),
    RatingDesc("Top rated"),
    YearDesc("Newest"),
    YearAsc("Oldest"),
}

val STANDARD_GENRES = listOf(
    "Action", "Adventure", "Animation", "Comedy", "Crime", "Documentary",
    "Drama", "Family", "Fantasy", "History", "Horror", "Music",
    "Mystery", "Romance", "Sci-Fi", "Thriller", "War",
)

fun SearchResponse.releaseYearOrNull(): Int? =
    (this as? MovieSearchResponse)?.year ?: (this as? TvSeriesSearchResponse)?.year ?: yearInName(name)

fun metaKeyFor(title: String, year: Int?, typeName: String?): String {
    val cleanTitle = normalizeCatalogTitle(title)
    val resolvedYear = year ?: yearInName(title)
    val kindKey = kindsFor(typeName).joinToString(",") { it.path }
    return "$cleanTitle|${resolvedYear ?: ""}|$kindKey"
}

fun titleMetaKeyFor(title: String): String = normalizeCatalogTitle(title)

fun lookupMeta(meta: Map<String, TitleMeta>, title: String, year: Int?, typeName: String?): TitleMeta? =
    meta[metaKeyFor(title, year, typeName)] ?: meta[titleMetaKeyFor(title)]

fun availableGenres(metaMap: Collection<TitleMeta>, extraGenres: Collection<String> = emptyList()): List<String> {
    val counts = LinkedHashMap<String, Int>()
    for (genre in STANDARD_GENRES) counts[genre] = 0
    for (meta in metaMap) {
        for (genre in meta.genres) counts[genre] = (counts[genre] ?: 0) + 1
    }
    for (genre in extraGenres) counts[genre] = (counts[genre] ?: 0) + 1
    return counts.entries
        .sortedWith(compareByDescending<Map.Entry<String, Int>> { it.value }.thenBy { it.key })
        .map { it.key }
}

fun TitleMeta?.matchesGenre(genreFilter: String?): Boolean {
    if (genreFilter == null) return true
    return this?.genres?.any { it.equals(genreFilter, ignoreCase = true) } == true
}

fun discoverKey(entry: DiscoverEntry): String = "${normalizeCatalogTitle(entry.title)}|${entry.year ?: ""}"

fun filterAndSortDiscover(
    raw: List<DiscoverEntry>,
    genreFilter: String?,
    ratingFilter: RatingFilter,
    sort: SearchSort,
): List<DiscoverEntry> {
    val deduped = raw.distinctBy(::discoverKey)
        .filter { entry ->
            (genreFilter == null || entry.genres.any { g -> g.equals(genreFilter, ignoreCase = true) }) &&
                ratingFilter.matches(entry.rating)
        }
    return when (sort) {
        SearchSort.Relevance -> deduped
        SearchSort.RatingDesc -> deduped.sortedWith(
            compareByDescending<DiscoverEntry> { it.rating ?: -1.0 }
                .thenByDescending { it.year ?: Int.MIN_VALUE },
        )
        SearchSort.YearDesc -> deduped.sortedWith(
            compareByDescending<DiscoverEntry> { it.year ?: Int.MIN_VALUE }
                .thenByDescending { it.rating ?: -1.0 },
        )
        SearchSort.YearAsc -> deduped.sortedWith(
            compareBy<DiscoverEntry> { it.year ?: Int.MAX_VALUE }
                .thenByDescending { it.rating ?: -1.0 },
        )
    }
}

object DiscoverMatching {
    fun isYearCompatible(expected: Int?, actual: Int?): Boolean =
        expected == null || actual == null || abs(expected - actual) <= 1

    fun titleMatchRank(target: String, candidate: String): Int {
        val t = normalizeCatalogTitle(target)
        val c = normalizeCatalogTitle(candidate)
        if (t.isEmpty() || c.isEmpty()) return 3
        return when {
            c == t -> 0
            c.startsWith(t) || t.startsWith(c) -> 1
            c.contains(t) || t.contains(c) -> 2
            else -> 3
        }
    }

    /** 0 = exact clean title+year, 1 = exact clean title (missing year), 2 = CAM/partial/mismatch. */
    fun autoPlayTier(entry: DiscoverEntry, item: SearchResponse): Int {
        if (isCamSearchResponse(item, entry.title)) return 2
        if (titleMatchRank(entry.title, item.name) != 0) return 2
        val itemYear = item.releaseYearOrNull()
        if (!isYearCompatible(entry.year, itemYear)) return 2
        return if (entry.year != null && itemYear != null) 0 else 1
    }

    fun bestMatchForDiscover(entry: DiscoverEntry, items: List<SearchResponse>): SearchResponse? =
        items.mapNotNull { item ->
            val rank = titleMatchRank(entry.title, item.name)
            if (rank > 2) null else item
        }.minWithOrNull(
            compareBy<SearchResponse> { isCamSearchResponse(it, entry.title) }
                .thenBy { autoPlayTier(entry, it) }
                .thenBy { searchQualityRank(it, entry.title) }
                .thenBy { titleMatchRank(entry.title, it.name) }
                .thenBy { if (entry.year != null && it.releaseYearOrNull() == entry.year) 0 else 1 },
        )
}
