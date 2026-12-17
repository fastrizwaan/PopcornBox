package seyir.shared

import com.fasterxml.jackson.annotation.JsonIgnoreProperties
import seyir.core.Playable
import java.net.URI
import kotlin.math.abs

const val DEFAULT_WATCH_PARTY_SERVER = "https://devuz-watch-party.devuz-watch-party.workers.dev"

enum class WatchPartyRole { Host, Participant }

@JsonIgnoreProperties(ignoreUnknown = true)
data class WatchPartyMedia(
    val pluginInternalName: String,
    val provider: String,
    val repoUrl: String? = null,
    val loadUrl: String,
    val showName: String,
    val posterUrl: String? = null,
    val episodeUrl: String,
    val episodeTitle: String,
    val season: Int? = null,
    val episode: Int? = null,
) {
    fun key(): String = "$provider|$loadUrl|$episodeUrl"
}

@JsonIgnoreProperties(ignoreUnknown = true)
data class WatchPartySync(
    val positionSec: Double = 0.0,
    val paused: Boolean = false,
    val speed: Double = 1.0,
    val subtitleLang: String? = null,
    val audioLang: String? = null,
    val revision: Long = 0L,
)

@JsonIgnoreProperties(ignoreUnknown = true)
data class WatchPartyMember(
    val id: String = "",
    val name: String = "",
    val role: String = "participant",
)

@JsonIgnoreProperties(ignoreUnknown = true)
data class WatchPartyRoomInfo(
    val exists: Boolean = false,
    val code: String? = null,
    val formattedCode: String? = null,
    val hostToken: String? = null,
    val memberCount: Int = 0,
    val maxMembers: Int = 4,
    val media: WatchPartyMedia? = null,
    val sync: WatchPartySync? = null,
    val members: List<WatchPartyMember> = emptyList(),
    val error: String? = null,
)

data class WatchPartyChatMessage(
    val id: String,
    val senderName: String,
    val role: String,
    val text: String,
    val ts: Long,
)

data class WatchPartyReaction(
    val id: String,
    val senderName: String,
    val emoji: String,
    val ts: Long,
)

object WatchPartyProtocol {
    fun normalizeRoomCode(raw: String): String =
        raw.uppercase().filter { it in 'A'..'Z' || it in '0'..'9' }

    fun formatRoomCode(raw: String): String {
        val clean = normalizeRoomCode(raw)
        return if (clean.length == 6) "${clean.take(3)}-${clean.drop(3)}" else clean
    }

    fun normalizeServerUrl(raw: String): String {
        val trimmed = raw.trim().trimEnd('/')
        val base = trimmed.ifBlank { DEFAULT_WATCH_PARTY_SERVER }
        return if (base.startsWith("http://") || base.startsWith("https://")) base else "https://$base"
    }

    fun toWebSocketUrl(httpUrl: String): String = when {
        httpUrl.startsWith("https://") -> "wss://" + httpUrl.removePrefix("https://")
        httpUrl.startsWith("http://") -> "ws://" + httpUrl.removePrefix("http://")
        else -> "ws://$httpUrl"
    }

    fun pickPlayable(items: List<Playable>, media: WatchPartyMedia): Playable? =
        items.firstOrNull { it.data == media.episodeUrl }
            ?: media.season?.let { s -> items.firstOrNull { it.season == s && it.episode == media.episode } }
            ?: items.firstOrNull()

    fun decideDriftSeek(
        localPos: Double?,
        hostPos: Double,
        hostPaused: Boolean,
        nowMs: Long,
        lastSeekAtMs: Long,
    ): Double? {
        val pos = localPos ?: return null
        if (nowMs - lastSeekAtMs < 2500L) return null
        val tolerance = if (hostPaused) 0.6 else 2.2
        return hostPos.takeIf { abs(pos - hostPos) > tolerance }
    }

    fun sameRepoUrl(a: String?, b: String?): Boolean {
        if (a.isNullOrBlank() || b.isNullOrBlank()) return false
        return normalizeRepoKey(a) == normalizeRepoKey(b)
    }

    private fun normalizeRepoKey(url: String): String = runCatching {
        val u = URI(RepositorySpecs.normalizeRepositoryInput(url).trimEnd('/'))
        val host = u.host?.lowercase()?.removePrefix("www.") ?: ""
        val path = u.path.orEmpty().trimEnd('/')
        "$host$path"
    }.getOrElse { url.trim().trimEnd('/').lowercase() }
}
