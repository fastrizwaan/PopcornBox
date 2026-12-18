package popcornbox.testpluginui

import android.content.Context
import androidx.appcompat.app.AppCompatActivity
import androidx.fragment.app.Fragment
import com.lagradost.cloudstream3.HomePageResponse
import com.lagradost.cloudstream3.LoadResponse
import com.lagradost.cloudstream3.MainAPI
import com.lagradost.cloudstream3.MainPageRequest
import com.lagradost.cloudstream3.SearchResponse
import com.lagradost.cloudstream3.SubtitleFile
import com.lagradost.cloudstream3.TvType
import com.lagradost.cloudstream3.mainPageOf
import com.lagradost.cloudstream3.newHomePageResponse
import com.lagradost.cloudstream3.newMovieLoadResponse
import com.lagradost.cloudstream3.newMovieSearchResponse
import com.lagradost.cloudstream3.plugins.CloudstreamPlugin
import com.lagradost.cloudstream3.plugins.Plugin
import com.lagradost.cloudstream3.ui.settings.SettingsIcons
import com.lagradost.cloudstream3.utils.ExtractorLink
import com.lagradost.cloudstream3.utils.ExtractorLinkType
import com.lagradost.cloudstream3.utils.Qualities
import com.lagradost.cloudstream3.utils.newExtractorLink

@CloudstreamPlugin
class UiTestPlugin : Plugin() {
    /** Built while loading, as plugins that prepare their settings screen do. */
    private var screen: Any? = null
    private var activity: AppCompatActivity? = null

    override fun load(context: Context) {
        screen = UiSettingsFragment()
        // Plugins keep the app's activity for their settings screen.
        activity = context as AppCompatActivity
        registerMainAPI(UiTestProvider())
    }
}

/** The plugin's settings screen: an androidx Fragment using an app settings helper. */
class UiSettingsFragment : Fragment() {
    fun icon(): Int = SettingsIcons.gear()
}

class UiTestProvider : MainAPI() {
    override var name = "PopcornBox UI Test"
    override var mainUrl = "https://ui.example.invalid"
    override var lang = "en"
    override val hasMainPage = true
    override val supportedTypes = setOf(TvType.Movie)
    override val mainPage = mainPageOf("films" to "Films")

    private fun card(): SearchResponse =
        newMovieSearchResponse("Elephants Dream", "$mainUrl/movie/elephants-dream", TvType.Movie) { year = 2006 }

    override suspend fun getMainPage(page: Int, request: MainPageRequest): HomePageResponse =
        newHomePageResponse(request.name, listOf(card()), hasNext = false)

    override suspend fun search(query: String): List<SearchResponse> = listOf(card())

    override suspend fun load(url: String): LoadResponse =
        newMovieLoadResponse("Elephants Dream", url, TvType.Movie, "$url|play") { year = 2006 }

    override suspend fun loadLinks(
        data: String,
        isCasting: Boolean,
        subtitleCallback: (SubtitleFile) -> Unit,
        callback: (ExtractorLink) -> Unit,
    ): Boolean {
        callback(newExtractorLink("UiHost", "UiHost 720p", "https://cdn.ui.example.invalid/ed.mp4", ExtractorLinkType.VIDEO) {
            quality = Qualities.P720.value
        })
        return true
    }
}
