package seyir.shared

import com.fasterxml.jackson.annotation.JsonIgnoreProperties
import java.io.File
import java.text.Normalizer

@JsonIgnoreProperties(ignoreUnknown = true)
data class RepositoryPlugin(
    val url: String,
    val internalName: String,
    val name: String? = null,
    val version: Int = 0,
    val status: Int = 1,
    val description: String? = null,
    val language: String? = null,
    val iconUrl: String? = null,
    val tvTypes: List<String> = emptyList(),
    val authors: List<String> = emptyList(),
    val sha256: String? = null,
)

data class PluginRepository(
    val url: String,
    val name: String,
    val description: String?,
    val plugins: List<RepositoryPlugin>,
)

object RepositorySpecs {
    const val CLOUDSTREAM_REPO_SCHEME = "cloudstreamrepo://"
    const val SHORTCODE_BASE_URL = "https://cutt.ly"
    private val SHORTCODE_PATTERN = Regex("^[A-Za-z0-9_-]+$")
    private val WINDOWS_DRIVE = Regex("^[A-Za-z]:[\\\\/]")
    private val SHA256_HEX = Regex("^[0-9a-fA-F]{64}$")

    fun normalizeRepositoryInput(input: String): String {
        val trimmed = input.trim()
        if (trimmed.isEmpty()) return ""
        val stripped = if (trimmed.startsWith(CLOUDSTREAM_REPO_SCHEME, ignoreCase = true)) {
            trimmed.substring(CLOUDSTREAM_REPO_SCHEME.length).trim()
        } else {
            trimmed
        }
        if (stripped.startsWith("http://", true) || stripped.startsWith("https://", true) || stripped.startsWith("file:", true)) {
            return stripped
        }
        if (stripped.startsWith("/") || stripped.startsWith("\\") || stripped.startsWith(".") || WINDOWS_DRIVE.containsMatchIn(stripped) || File(stripped).exists()) {
            return stripped
        }
        return if (isShortcode(stripped)) stripped else "https://$stripped"
    }

    fun isShortcode(value: String): Boolean = SHORTCODE_PATTERN.matches(value.trim())

    fun checksumMatches(expected: String?, actual: String): Boolean {
        val wanted = expected?.trim() ?: return true
        return SHA256_HEX.matches(wanted) && wanted.equals(actual, ignoreCase = true)
    }

    fun repositoryUrls(input: String): List<String> {
        val trimmed = input.trim().trimEnd('/')
        val github = Regex("""^https?://(?:www\.)?github\.com/([^/]+)/([^/]+?)(?:\.git)?(?:/.*)?$""").find(trimmed)
        if (github != null) {
            val (owner, repo) = github.destructured
            val raw = "https://raw.githubusercontent.com/$owner/$repo"
            return listOf("$raw/builds/repo.json", "$raw/master/repo.json", "$raw/main/repo.json", "$raw/builds/plugins.json")
        }
        val forgejo = if (!trimmed.contains("/raw/") && !trimmed.endsWith(".json", ignoreCase = true)) {
            Regex("""^https?://(?:www\.)?(codeberg\.org|codefloe\.com)/([^/]+)/([^/]+?)(?:\.git)?(?:/.*)?$""").find(trimmed)
        } else null
        if (forgejo != null) {
            val (host, owner, repo) = forgejo.destructured
            val raw = "https://$host/$owner/$repo/raw/branch"
            return listOf("$raw/builds/repo.json", "$raw/main/repo.json", "$raw/master/repo.json", "$raw/builds/plugins.json")
        }
        return listOf(trimmed)
    }

    fun safeFileName(name: String): String =
        Normalizer.normalize(name.replace('ı', 'i'), Normalizer.Form.NFD)
            .replace(Regex("""\p{M}+"""), "")
            .replace(Regex("""[^A-Za-z0-9._-]"""), "_")
}
