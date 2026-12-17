package seyir.core.hls

/** Kullanıcının kalite isteği. */
sealed interface QualityTarget {
    /** Mevcut en yüksek katman (mpv'nin varsayılanı). */
    data object Highest : QualityTarget

    /** Mevcut en düşük görüntülü katman (veri tasarrufu). */
    data object Lowest : QualityTarget

    /** Yüksekliği [height]'i aşmayan en yüksek katman; hiçbiri yoksa en düşük katman. */
    data class MaxHeight(val height: Int) : QualityTarget
}

/** Ayarlardaki "Varsayılan kalite" seçenekleri; [id] ayar dosyasında saklanır. */
enum class QualityPreference(val id: String, val target: QualityTarget) {
    HIGHEST("highest", QualityTarget.Highest),
    P1080("p1080", QualityTarget.MaxHeight(1080)),
    P720("p720", QualityTarget.MaxHeight(720)),
    P480("p480", QualityTarget.MaxHeight(480)),
    LOWEST("lowest", QualityTarget.Lowest);

    companion object {
        /** Bilinmeyen ya da boş değerde varsayılan olan [HIGHEST] döner. */
        fun fromId(id: String?): QualityPreference = entries.firstOrNull { it.id == id } ?: HIGHEST
    }
}

/** Ham katmanlardan kullanıcıya gösterilecek katman listesi ve seçim mantığı. */
object HlsQuality {
    fun estimateHeight(bandwidth: Long): Int = when {
        bandwidth >= 14_000_000 -> 2160
        bandwidth >= 6_500_000 -> 1080
        bandwidth >= 3_000_000 -> 720
        bandwidth >= 1_400_000 -> 480
        bandwidth >= 700_000 -> 360
        else -> 240
    }

    fun layers(variants: List<HlsVariant>): List<HlsVariant> =
        variants
            .filter { !it.audioOnly && it.bandwidth > 0 }
            .groupBy { it.effectiveHeight }
            .map { (_, group) -> group.maxBy { it.bandwidth } }
            .sortedByDescending { it.effectiveHeight }

    fun choose(layers: List<HlsVariant>, target: QualityTarget): HlsVariant? {
        if (layers.isEmpty()) return null
        val sorted = layers.sortedByDescending { it.effectiveHeight }
        return when (target) {
            QualityTarget.Highest -> sorted.first()
            QualityTarget.Lowest -> sorted.last()
            is QualityTarget.MaxHeight -> sorted.firstOrNull { it.effectiveHeight <= target.height } ?: sorted.last()
        }
    }

    fun mpvArgs(layers: List<HlsVariant>, target: QualityTarget): List<String> {
        if (target == QualityTarget.Highest) return emptyList()
        val chosen = choose(layers, target) ?: return emptyList()
        return listOf("--hls-bitrate=${chosen.bandwidth}")
    }
}
