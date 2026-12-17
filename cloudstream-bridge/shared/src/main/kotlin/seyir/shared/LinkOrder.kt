package seyir.shared

import com.lagradost.cloudstream3.SearchQuality
import com.lagradost.cloudstream3.SearchResponse
import com.lagradost.cloudstream3.utils.ExtractorLink
import com.lagradost.cloudstream3.utils.ExtractorLinkType
import com.lagradost.cloudstream3.utils.Qualities
import okhttp3.OkHttpClient
import okhttp3.Request
import seyir.core.hls.HlsMasterParser
import seyir.core.hls.HlsQuality
import seyir.core.hls.QualityTarget
import java.util.concurrent.TimeUnit

private val RESOLUTION_REGEX = Regex("""(?:\d{3,4}x(\d{3,4}))|(?:\b(\d{3,4})p\b)""")
private val FOUR_K_REGEX = Regex("""\b(?:4k|uhd)\b""", RegexOption.IGNORE_CASE)
private val TWO_K_REGEX = Regex("""\b(?:2k|qhd)\b""", RegexOption.IGNORE_CASE)
private val CAM_PRINT_REGEX = Regex(
    """\b(?:hd-?cam|cam-?rip|cam|hd-?ts|hd-?tc|tele-?sync|telecine|pre-?dvd|dvd-?scr|work-?print|s-?print|theatre|theater)\b""",
    RegexOption.IGNORE_CASE,
)

private val CAM_SEARCH_QUALITIES = setOf(
    SearchQuality.Cam,
    SearchQuality.CamRip,
    SearchQuality.HdCam,
    SearchQuality.Telesync,
    SearchQuality.WorkPrint,
    SearchQuality.Telecine,
)

/**
 * Orders extracted links cleanly for [target] (Highest/4K, MaxHeight(1080/720/480), or Lowest):
 * non-CAM prints come first ordered for the user's preferred resolution, with CAM prints last and duplicates removed.
 */
fun orderedLinks(links: List<ExtractorLink>, target: QualityTarget = QualityTarget.Highest): List<ExtractorLink> =
    when (target) {
        QualityTarget.Highest -> links.sortedWith(
            compareBy<ExtractorLink> { isCamLink(it) }
                .thenByDescending { qualityOf(it) },
        )
        QualityTarget.Lowest -> links.sortedWith(
            compareBy<ExtractorLink> { isCamLink(it) }
                .thenBy { qualityOf(it).let { q -> if (q > 0) 0 else 1 } }
                .thenBy { qualityOf(it).let { q -> if (q > 0) q else Int.MAX_VALUE } },
        )
        is QualityTarget.MaxHeight -> links.sortedWith(
            compareBy<ExtractorLink> { isCamLink(it) }
                .thenBy { link ->
                    val q = qualityOf(link)
                    when {
                        q in 1..target.height -> 0
                        q == 0 -> 1
                        else -> 2
                    }
                }
                .thenBy { link ->
                    val q = qualityOf(link)
                    if (q in 1..target.height) -q else q
                },
        )
    }.distinctBy { it.url }

/**
 * Peeks up to 256 KB of an M3U8 master playlist to discover available variant heights (e.g. [2160, 1080, 720]).
 * Returns empty list on single-variant playlists, non-HTTP URLs, errors, or timeout.
 */
fun peekM3u8Heights(client: OkHttpClient, link: ExtractorLink, timeoutMs: Long = 1_200L): List<Int> {
    if (link.type != ExtractorLinkType.M3U8) return emptyList()
    if (!link.url.startsWith("http://", true) && !link.url.startsWith("https://", true)) return emptyList()
    return runCatching {
        val reqClient = client.newBuilder()
            .callTimeout(timeoutMs, TimeUnit.MILLISECONDS)
            .connectTimeout(timeoutMs, TimeUnit.MILLISECONDS)
            .readTimeout(timeoutMs, TimeUnit.MILLISECONDS)
            .build()
        val req = Request.Builder().url(link.url).apply {
            link.headers.forEach { (k, v) -> header(k, v) }
            if (link.referer.isNotBlank() && link.headers.keys.none { it.equals("Referer", ignoreCase = true) }) {
                header("Referer", link.referer)
            }
        }.build()
        reqClient.newCall(req).execute().use { resp ->
            if (!resp.isSuccessful) return emptyList()
            val source = resp.body.source()
            if (source.request(256L * 1024L + 1L)) return emptyList()
            val body = source.buffer.readUtf8()
            if (!HlsMasterParser.isMaster(body)) return emptyList()
            HlsQuality.layers(HlsMasterParser.parse(body, link.url))
                .map { it.effectiveHeight }
                .distinct()
                .sortedDescending()
        }
    }.getOrDefault(emptyList())
}

/**
 * Computes a sorting rank for probed Discover candidates so `Highest` favors 4K/multi-variant HLS streams,
 * while `MaxHeight(1080/720)` favors streams offering or capping cleanly at that resolution.
 */
fun discoverCandidateComparator(target: QualityTarget): Comparator<CandidateQualityProfile> = when (target) {
    QualityTarget.Highest -> compareByDescending<CandidateQualityProfile> { it.maxCleanQuality }
        .thenByDescending { it.hasMultiQuality }
        .thenByDescending { it.subtitleCount }
    QualityTarget.Lowest -> compareBy<CandidateQualityProfile> { if (it.hasMultiQuality) 0 else 1 }
        .thenBy { it.minCleanQuality.let { q -> if (q > 0) q else Int.MAX_VALUE } }
        .thenByDescending { it.subtitleCount }
    is QualityTarget.MaxHeight -> compareByDescending<CandidateQualityProfile> { profile ->
        // Multi-variant streams or streams matching <= target.height cleanly serve capped audiences best
        profile.availableHeights.any { it in 1..target.height } || (profile.maxCleanQuality in 1..target.height)
    }
        .thenByDescending { it.hasMultiQuality }
        .thenByDescending { profile ->
            profile.availableHeights.filter { it in 1..target.height }.maxOrNull()
                ?: profile.maxCleanQuality.takeIf { it in 1..target.height }
                ?: 0
        }
        .thenByDescending { it.subtitleCount }
}

data class CandidateQualityProfile(
    val availableHeights: List<Int>,
    val maxCleanQuality: Int,
    val minCleanQuality: Int,
    val hasMultiQuality: Boolean,
    val subtitleCount: Int,
) {
    companion object {
        fun from(links: List<ExtractorLink>, peekedHeights: List<Int>, subtitleCount: Int): CandidateQualityProfile {
            val clean = links.filter { !isCamLink(it) }
            val explicit = clean.map { qualityOf(it) }.filter { it > 0 }
            val combined = (explicit + peekedHeights).distinct().sortedDescending()
            val maxQ = combined.maxOrNull() ?: 0
            val minQ = combined.minOrNull() ?: 0
            val multi = peekedHeights.size > 1 || combined.size > 1
            return CandidateQualityProfile(
                availableHeights = combined,
                maxCleanQuality = maxQ,
                minCleanQuality = minQ,
                hasMultiQuality = multi,
                subtitleCount = subtitleCount,
            )
        }
    }
}

/** Returns the numeric vertical quality of [link] (e.g. 2160, 1080, 720), inferring from name/source if missing. */
fun qualityOf(link: ExtractorLink): Int {
    if (link.quality > 0 && link.quality != Qualities.Unknown.value) return link.quality
    val label = "${link.name} ${link.source}"
    RESOLUTION_REGEX.find(label)?.let { match ->
        return (match.groupValues[1].ifEmpty { match.groupValues[2] }).toIntOrNull() ?: 0
    }
    if (FOUR_K_REGEX.containsMatchIn(label)) return 2160
    if (TWO_K_REGEX.containsMatchIn(label)) return 1440
    return 0
}

/** Short human badge for a numeric quality ("4K", "1080p", etc.), or null when unknown. */
fun linkQualityLabel(quality: Int): String? = when {
    quality <= 0 || quality == Qualities.Unknown.value -> null
    quality >= 2160 -> "4K"
    else -> "${quality}p"
}

/** Short quality badge for an [ExtractorLink] ("CAM", "4K", "1080p", ...), or null when unknown. */
fun linkBadge(link: ExtractorLink): String? =
    if (isCamLink(link)) "CAM" else linkQualityLabel(qualityOf(link))

fun isCamPrintText(text: String, ignoreTitle: String? = null): Boolean {
    if (text.isBlank()) return false
    val cleaned = if (!ignoreTitle.isNullOrBlank()) text.replace(ignoreTitle, " ", ignoreCase = true) else text
    return CAM_PRINT_REGEX.containsMatchIn(cleaned)
}

fun isCamQuality(quality: SearchQuality?): Boolean = quality in CAM_SEARCH_QUALITIES

fun isCamSearchResponse(item: SearchResponse, targetTitle: String? = null): Boolean =
    isCamQuality(item.quality) || isCamPrintText(item.name, targetTitle)

fun isCamLink(link: ExtractorLink): Boolean =
    isCamPrintText("${link.name} ${link.source}")

/** Lower is better: 0 = 4K/UHD, 1 = BlueRay/WebRip/HD/HQ, 2 = unknown, 3 = DVD/SD, 4 = CAM/TS. */
fun searchQualityRank(item: SearchResponse, targetTitle: String? = null): Int {
    if (isCamSearchResponse(item, targetTitle)) return 4
    return when (item.quality) {
        SearchQuality.FourK, SearchQuality.UHD -> 0
        SearchQuality.BlueRay, SearchQuality.WebRip, SearchQuality.HDR, SearchQuality.HD, SearchQuality.HQ -> 1
        null -> 2
        SearchQuality.DVD, SearchQuality.SD, SearchQuality.SDR -> 3
        SearchQuality.Cam, SearchQuality.CamRip, SearchQuality.HdCam,
        SearchQuality.Telesync, SearchQuality.WorkPrint, SearchQuality.Telecine -> 4
    }
}

fun searchQualityBadge(item: SearchResponse, targetTitle: String? = null): String? {
    if (isCamSearchResponse(item, targetTitle)) return "CAM"
    return when (item.quality) {
        SearchQuality.FourK, SearchQuality.UHD -> "4K"
        SearchQuality.BlueRay, SearchQuality.WebRip, SearchQuality.HDR, SearchQuality.HD -> "HD"
        else -> null
    }
}
