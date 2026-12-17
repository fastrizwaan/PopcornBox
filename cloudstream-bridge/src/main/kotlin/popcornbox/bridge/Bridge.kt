package popcornbox.bridge

import com.fasterxml.jackson.databind.JsonNode
import com.lagradost.cloudstream3.APIHolder
import com.lagradost.cloudstream3.AnimeLoadResponse
import com.lagradost.cloudstream3.Episode
import com.lagradost.cloudstream3.LiveStreamLoadResponse
import com.lagradost.cloudstream3.LoadResponse
import com.lagradost.cloudstream3.LoadResponse.Companion.getImdbId
import com.lagradost.cloudstream3.LoadResponse.Companion.getTMDbId
import com.lagradost.cloudstream3.MainAPI
import com.lagradost.cloudstream3.MainPageRequest
import com.lagradost.cloudstream3.MovieLoadResponse
import com.lagradost.cloudstream3.SearchResponse
import com.lagradost.cloudstream3.SubtitleFile
import com.lagradost.cloudstream3.TorrentLoadResponse
import com.lagradost.cloudstream3.TvSeriesLoadResponse
import com.lagradost.cloudstream3.utils.ExtractorLink
import com.lagradost.cloudstream3.utils.ExtractorLinkType
import kotlinx.coroutines.withTimeoutOrNull
import seyir.core.Cs3Converter
import seyir.core.DomainTracker
import seyir.core.PluginLoader
import seyir.core.net.DohProvider
import seyir.core.net.Network
import seyir.core.net.NetworkSettings
import seyir.core.relay.StreamKind
import seyir.core.relay.StreamRelay
import java.io.File
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import java.util.zip.ZipFile

/** Request handlers. Results are plain maps/lists, turned into JSON by the caller. */
class Bridge {
    private val loader by lazy { PluginLoader() }
    private val plugins by lazy { PluginSet(loader) }
    private val domains by lazy { DomainTracker() }
    private val pluginLock = Any()
    private var networkInstalled = false

    /** Local relay for links whose provider needs its own OkHttp interceptor (started on first use). */
    private val relay by lazy {
        StreamRelay({ Network.client }, { host, port -> Network.openTunnel(host, port) }).apply { start() }
    }
    private var relayStarted = false

    suspend fun handle(method: String, p: JsonNode): Any? = when (method) {
        "ping" -> mapOf("pong" to true, "protocol" to PROTOCOL_VERSION)
        "configure" -> configure(p)
        "convert" -> convert(File(p.text("src")), File(p.text("dst")))
        "check" -> compat(File(p.text("file")))
        "load_plugins" -> loadPlugins(File(p.text("dir")))
        "providers" -> providers()
        "main_page" -> mainPage(api(p), p.path("section").asInt(0), p.path("page").asInt(1))
        "search" -> search(api(p), p.text("query"), p.path("page").asInt(1))
        "load" -> load(api(p), p.text("url"))
        "links" -> links(api(p), p.text("data"), p.path("links_timeout_ms").asLong(40_000L))
        else -> throw IllegalArgumentException("unknown method: $method")
    }

    fun close() {
        if (relayStarted) runCatching { relay.close() }
    }

    // --- set-up -------------------------------------------------------------

    private fun configure(p: JsonNode): Map<String, Any?> {
        val doh = when (p.path("doh").asText("cloudflare").lowercase()) {
            "", "off", "none", "system" -> null
            "google" -> DohProvider.GOOGLE
            "adguard" -> DohProvider.ADGUARD
            else -> DohProvider.CLOUDFLARE
        }
        val settings = NetworkSettings(
            fragmentTls = p.path("fragment").asBoolean(true),
            dnsOverHttps = doh,
            proxy = p.path("proxy").asText("").ifBlank { null },
        )
        Network.install(settings)
        networkInstalled = true
        return mapOf("doh" to doh?.name, "fragment" to settings.fragmentTls, "proxy" to settings.proxy)
    }

    private fun ensureNetwork() {
        if (!networkInstalled) {
            Network.install(NetworkSettings())
            networkInstalled = true
        }
    }

    /**
     * Turns a downloaded plugin into a loadable jar at [dst]: a CloudStream `.cs3`
     * (Android dex) is converted, a desktop `.jar` is copied. The result is checked
     * statically (no plugin code runs) before it replaces [dst].
     */
    private fun convert(src: File, dst: File): Map<String, Any?> {
        require(src.isFile) { "no such file: $src" }
        dst.parentFile?.mkdirs()
        val temp = File(dst.parentFile, ".${dst.name}.part")
        try {
            if (isDexPackage(src)) Cs3Converter.convert(src, temp) else src.copyTo(temp, overwrite = true)
            val manifest = loader.validate(temp)
            val report = Linkage.check(temp)
            Files.move(temp.toPath(), dst.toPath(), StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE)
            return mapOf(
                "name" to manifest.name,
                "version" to manifest.version,
                "plugin_class" to manifest.pluginClassName,
            ) + describe(report)
        } finally {
            temp.delete()
        }
    }

    private fun compat(file: File): Map<String, Any?> = describe(Linkage.check(file))

    /**
     * compatible: nothing that browsing or playback needs is missing. missing: what is (refused at install).
     * warnings: missing pieces only the plugin's own screens use, or that it catches itself.
     */
    private fun describe(report: Linkage.Report): Map<String, Any?> = mapOf(
        "compatible" to report.compatible,
        "requires_resources" to report.requiresResources,
        "missing" to report.blocking.map { it.toString() }.distinct().take(40),
        "warnings" to report.warnings.map { it.toString() }.distinct().take(40),
        "warning_count" to report.warnings.size,
    )

    private fun isDexPackage(file: File): Boolean =
        runCatching { ZipFile(file).use { zip -> zip.getEntry("classes.dex") != null } }.getOrDefault(false)

    /** Unloads every plugin, then loads all jars in [dir]. Returns the provider list and load errors. */
    private fun loadPlugins(dir: File): Map<String, Any?> {
        ensureNetwork()
        val errors = mutableListOf<Map<String, String>>()
        synchronized(pluginLock) {
            plugins.plugins.forEach { runCatching { plugins.unload(it) } }
            dir.mkdirs()
            for (candidate in loader.discover(dir)) {
                runCatching { plugins.load(candidate.file) }
                    .onFailure { errors += mapOf("file" to candidate.file.name, "error" to "${it::class.simpleName}: ${it.message ?: ""}") }
            }
            runCatching { APIHolder.initAll() }
            plugins.plugins.flatMap { it.apis }.forEach { runCatching { domains.applySaved(it) } }
        }
        return mapOf("providers" to providers(), "errors" to errors)
    }

    private fun providers(): List<Map<String, Any?>> = synchronized(pluginLock) {
        plugins.plugins.flatMap { plugin ->
            plugin.apis.map { api ->
                mapOf(
                    "name" to api.name,
                    "plugin" to plugin.manifest.name,
                    "plugin_version" to plugin.manifest.version,
                    "file" to plugin.file.name,
                    "main_url" to api.mainUrl,
                    "lang" to api.lang,
                    "types" to api.supportedTypes.map { it.name },
                    "has_main_page" to api.hasMainPage,
                    "sections" to runCatching { api.mainPage }.getOrDefault(emptyList())
                        .map { mapOf("name" to it.name, "data" to it.data) },
                    "vpn" to runCatching { api.vpnStatus.name }.getOrNull(),
                    "provider_type" to runCatching { api.providerType.name }.getOrNull(),
                )
            }
        }
    }

    private suspend fun api(p: JsonNode): MainAPI {
        val name = p.text("provider")
        val api = synchronized(pluginLock) {
            plugins.plugins.flatMap { it.apis }.firstOrNull { it.name == name }
                ?: plugins.plugins.flatMap { it.apis }.firstOrNull { it.name.equals(name, ignoreCase = true) }
        } ?: throw IllegalArgumentException("provider not loaded: $name")
        // Sites move to new domains and leave a redirect: follow it (cached for hours).
        runCatching { withTimeoutOrNull(8_000L) { domains.refresh(api) } }
        return api
    }

    // --- content ------------------------------------------------------------

    private suspend fun mainPage(api: MainAPI, section: Int, page: Int): Map<String, Any?> {
        val sections = api.mainPage
        val data = sections.getOrNull(section) ?: throw IllegalArgumentException("${api.name} has no section $section")
        val request = domains.rewrite(api, MainPageRequest(data.name, data.data, data.horizontalImages))
        val response = api.getMainPage(page, request)
        val lists = response?.items.orEmpty()
        return mapOf(
            "lists" to lists.map { list -> mapOf("name" to list.name, "items" to list.list.map(::searchItem)) },
            "has_next" to (response?.hasNext ?: false),
        )
    }

    private suspend fun search(api: MainAPI, query: String, page: Int): Map<String, Any?> {
        val paged = runCatching { api.search(query, page) }
        val items: List<SearchResponse>
        val hasNext: Boolean
        if (paged.isSuccess && paged.getOrNull() != null) {
            items = paged.getOrNull()!!.items
            hasNext = paged.getOrNull()!!.hasNext
        } else {
            // Older plugins implement only search(query): there is one page.
            items = if (page <= 1) api.search(query).orEmpty() else emptyList()
            hasNext = false
        }
        return mapOf("items" to items.map(::searchItem), "has_next" to hasNext)
    }

    private suspend fun load(api: MainAPI, url: String): Map<String, Any?> {
        val r = api.load(url) ?: throw IllegalStateException("${api.name} returned nothing for this page")
        val base = linkedMapOf<String, Any?>(
            "name" to r.name,
            "url" to r.url,
            "type" to r.type.name,
            "poster" to r.posterUrl,
            "poster_headers" to r.posterHeaders,
            "background" to r.backgroundPosterUrl,
            "logo" to r.logoUrl,
            "year" to r.year,
            "plot" to r.plot,
            "tags" to r.tags.orEmpty(),
            "duration" to r.duration,
            "score" to scoreOf(r),
            "content_rating" to r.contentRating,
            "imdb_id" to runCatching { r.getImdbId() }.getOrNull(),
            "tmdb_id" to runCatching { r.getTMDbId() }.getOrNull(),
            "sync" to r.syncData,
            "trailers" to r.trailers.orEmpty().map { it.extractorUrl },
            "actors" to r.actors.orEmpty().map {
                mapOf("name" to it.actor.name, "image" to it.actor.image, "role" to it.roleString)
            },
            "recommendations" to r.recommendations.orEmpty().map(::searchItem),
            "coming_soon" to r.comingSoon,
        )
        when (r) {
            is MovieLoadResponse -> { base["kind"] = "movie"; base["data"] = r.dataUrl }
            is LiveStreamLoadResponse -> { base["kind"] = "live"; base["data"] = r.dataUrl }
            is TorrentLoadResponse -> { base["kind"] = "torrent"; base["magnet"] = r.magnet; base["torrent"] = r.torrent }
            is TvSeriesLoadResponse -> { base["kind"] = "series"; base["episodes"] = r.episodes.map { episode(it, null) } }
            is AnimeLoadResponse -> {
                base["kind"] = "series"
                base["episodes"] = r.episodes.flatMap { (dub, list) -> list.map { episode(it, dub.name) } }
            }
            else -> base["kind"] = "other"
        }
        return base
    }

    private suspend fun links(api: MainAPI, data: String, linksTimeoutMs: Long): Map<String, Any?> {
        val found = mutableListOf<ExtractorLink>()
        val subtitles = mutableListOf<SubtitleFile>()
        // A slow mirror must not cost the links already found: stop waiting and return those.
        val finished = withTimeoutOrNull(linksTimeoutMs.coerceAtLeast(1_000L)) {
            api.loadLinks(
                data,
                false,
                { sub -> synchronized(subtitles) { subtitles += sub } },
                { link -> synchronized(found) { found += link } },
            )
        }
        val links = synchronized(found) { found.toList() }.distinctBy { it.url }.mapNotNull { link(api, it) }
        return mapOf(
            "links" to links,
            "subtitles" to synchronized(subtitles) { subtitles.toList() }.distinctBy { it.url }.map {
                mapOf("lang" to it.lang, "url" to it.url, "headers" to it.headers, "lang_tag" to runCatching { it.langTag }.getOrNull())
            },
            "complete" to (finished != null),
        )
    }

    private fun link(api: MainAPI, link: ExtractorLink): Map<String, Any?>? {
        val interceptor = runCatching { api.getVideoInterceptor(link) }.getOrNull()
        var url = link.url
        var headers: Map<String, String> = runCatching { link.getAllHeaders() }.getOrDefault(link.headers)
        var relayed = false
        if (interceptor != null) {
            // The provider rewrites requests itself (tokens, signatures): only its own
            // client can fetch this stream, so the player gets a local relay address.
            val kind = when (link.type) {
                ExtractorLinkType.M3U8 -> StreamKind.HLS
                ExtractorLinkType.DASH -> StreamKind.DASH
                ExtractorLinkType.VIDEO -> StreamKind.FILE
                else -> return null
            }
            url = synchronized(this) {
                relayStarted = true
                relay.register(link.url, kind, link.headers, link.referer.ifBlank { null }, interceptor)
            }
            headers = emptyMap()
            relayed = true
        }
        return mapOf(
            "name" to link.name,
            "source" to link.source,
            "url" to url,
            "referer" to link.referer,
            "quality" to link.quality,
            "type" to link.type.name,
            "headers" to headers,
            "extractor_data" to link.extractorData,
            "audio_tracks" to link.audioTracks.map { mapOf("url" to it.url, "headers" to it.headers) },
            "relayed" to relayed,
        )
    }

    // --- conversion helpers -------------------------------------------------

    private fun searchItem(r: SearchResponse): Map<String, Any?> = mapOf(
        "name" to r.name,
        "url" to r.url,
        "type" to r.type?.name,
        "poster" to r.posterUrl,
        "poster_headers" to r.posterHeaders,
        "year" to intProperty(r, "getYear"),
        "quality" to r.quality?.name,
        "score" to runCatching { r.score?.toDouble(10) }.getOrNull(),
    )

    private fun episode(e: Episode, dub: String?): Map<String, Any?> = mapOf(
        "season" to e.season,
        "episode" to e.episode,
        "name" to e.name,
        "data" to e.data,
        "poster" to e.posterUrl,
        "description" to e.description,
        "date" to e.date,
        "runtime" to runCatching { e.runTime }.getOrNull(),
        "dub" to dub,
    )

    private fun scoreOf(r: LoadResponse): Double? = runCatching { r.score?.toDouble(10) }.getOrNull()

    /** `year` lives on the concrete search response classes only. */
    private fun intProperty(target: Any, getter: String): Int? =
        runCatching { target.javaClass.getMethod(getter).invoke(target) as? Int }.getOrNull()
}

private fun JsonNode.text(field: String): String =
    path(field).takeIf { it.isTextual }?.asText() ?: throw IllegalArgumentException("missing \"$field\"")
