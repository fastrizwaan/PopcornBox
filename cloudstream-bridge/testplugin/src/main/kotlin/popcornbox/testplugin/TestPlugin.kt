package popcornbox.testplugin

import android.content.Context
import com.lagradost.cloudstream3.HomePageList
import com.lagradost.cloudstream3.HomePageResponse
import com.lagradost.cloudstream3.app
import com.lagradost.cloudstream3.LoadResponse
import com.lagradost.cloudstream3.LoadResponse.Companion.addImdbId
import com.lagradost.cloudstream3.MainAPI
import com.lagradost.cloudstream3.MainPageRequest
import com.lagradost.cloudstream3.SearchResponse
import com.lagradost.cloudstream3.SubtitleFile
import com.lagradost.cloudstream3.TvType
import com.lagradost.cloudstream3.mainPageOf
import com.lagradost.cloudstream3.newEpisode
import com.lagradost.cloudstream3.newHomePageResponse
import com.lagradost.cloudstream3.newMovieLoadResponse
import com.lagradost.cloudstream3.newMovieSearchResponse
import com.lagradost.cloudstream3.newTvSeriesLoadResponse
import com.lagradost.cloudstream3.newTvSeriesSearchResponse
import com.lagradost.cloudstream3.plugins.CloudstreamPlugin
import com.lagradost.cloudstream3.plugins.Plugin
import com.lagradost.cloudstream3.utils.ExtractorLink
import com.lagradost.cloudstream3.utils.ExtractorLinkType
import com.lagradost.cloudstream3.utils.Qualities
import com.lagradost.cloudstream3.utils.newExtractorLink
import kotlinx.coroutines.delay

@CloudstreamPlugin
class TestPlugin : Plugin() {
    override fun load(context: Context) {
        registerMainAPI(TestProvider())
    }
}

/** Offline provider: two movies and one series, links to example.invalid. */
class TestProvider : MainAPI() {
    override var name = "PopcornBox Test"
    override var mainUrl = "https://example.invalid"
    override var lang = "en"
    override val hasMainPage = true
    override val supportedTypes = setOf(TvType.Movie, TvType.TvSeries)
    override val mainPage = mainPageOf("movies" to "Movies", "series" to "Series", "home" to "Home")

    /** Its own limit for link searches: a slow mirror ("slow|..." data) is cut off after it. */
    override val loadLinksTimeoutMs: Long? = 2_000L

    private fun movie(slug: String, title: String, year: Int) =
        newMovieSearchResponse(title, "$mainUrl/movie/$slug", TvType.Movie) {
            this.posterUrl = "$mainUrl/poster/$slug.jpg"
            this.year = year
        }

    private val movies get() = listOf(movie("big-buck-bunny", "Big Buck Bunny", 2008), movie("sintel", "Sintel", 2010))
    private val series get() = listOf(
        newTvSeriesSearchResponse("Test Series", "$mainUrl/series/test", TvType.TvSeries) { posterUrl = "$mainUrl/poster/s.jpg" }
    )

    override suspend fun getMainPage(page: Int, request: MainPageRequest): HomePageResponse {
        // One section that answers with two rows, as many real home pages do.
        if (request.data == "home") {
            return newHomePageResponse(listOf(HomePageList("Trending", movies), HomePageList("Classics", series)), hasNext = false)
        }
        val list = if (request.data == "series") series else movies
        return newHomePageResponse(request.name, if (page == 1) list else emptyList(), hasNext = false)
    }

    override suspend fun search(query: String): List<SearchResponse> {
        // "cookie-test:<url>": two requests to a local test server; the second sets its own Cookie header.
        if (query.startsWith("cookie-test:")) {
            val url = query.removePrefix("cookie-test:")
            app.get(url)
            val echoed = app.get(url, headers = mapOf("Cookie" to "mine=1")).text
            return listOf(newMovieSearchResponse(echoed, "$mainUrl/movie/cookies", TvType.Movie))
        }
        // "get:<url>": one request to a local test server.
        if (query.startsWith("get:")) {
            val body = runCatching { app.get(query.removePrefix("get:")).text }.getOrElse { "failed: ${it.message}" }
            return listOf(newMovieSearchResponse(body, "$mainUrl/movie/get", TvType.Movie))
        }
        return (movies + series).filter { it.name.contains(query, ignoreCase = true) }
    }

    override suspend fun load(url: String): LoadResponse {
        if (url.contains("/series/")) {
            val episodes = (1..2).flatMap { s ->
                (1..3).map { e -> newEpisode("$url|$s|$e") { season = s; episode = e; name = "Episode $e" } }
            }
            return newTvSeriesLoadResponse("Test Series", url, TvType.TvSeries, episodes) {
                plot = "A series for tests."
                year = 2020
            }
        }
        val slug = url.substringAfterLast('/')
        val title = movies.first { it.url == url }.name
        return newMovieLoadResponse(title, url, TvType.Movie, "$url|play") {
            plot = "A movie for tests."
            year = if (slug == "sintel") 2010 else 2008
            tags = listOf("Animation")
            if (slug == "sintel") addImdbId("tt1727587")
        }
    }

    override suspend fun loadLinks(
        data: String,
        isCasting: Boolean,
        subtitleCallback: (SubtitleFile) -> Unit,
        callback: (ExtractorLink) -> Unit,
    ): Boolean {
        val slug = data.substringBefore('|').substringAfterLast('/')
        if (data.startsWith("slow|")) {
            callback(newExtractorLink("Fast", "Fast", "https://cdn.example.invalid/fast.mp4", ExtractorLinkType.VIDEO))
            delay(10_000)
            callback(newExtractorLink("Slow", "Slow", "https://cdn.example.invalid/slow.mp4", ExtractorLinkType.VIDEO))
            return true
        }
        callback(
            newExtractorLink("TestHost", "TestHost 1080p", "https://cdn.example.invalid/$slug/master.m3u8", ExtractorLinkType.M3U8) {
                quality = Qualities.P1080.value
                referer = "$mainUrl/"
            }
        )
        callback(
            newExtractorLink("TestHost", "TestHost 720p", "https://cdn.example.invalid/$slug/720.mp4", ExtractorLinkType.VIDEO) {
                quality = Qualities.P720.value
                headers = mapOf("X-Test" to "1")
            }
        )
        subtitleCallback(SubtitleFile("English", "https://cdn.example.invalid/$slug/en.vtt"))
        return true
    }
}
