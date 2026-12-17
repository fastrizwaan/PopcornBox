package com.lagradost.cloudstream3.syncproviders.providers

import com.fasterxml.jackson.annotation.JsonProperty
import com.lagradost.cloudstream3.syncproviders.SyncAPI
import com.lagradost.cloudstream3.syncproviders.SyncIdName

open class SimklApi : SyncAPI() {
    override val name: String = "Simkl"
    override val idPrefix: String = "simkl"
    override val syncIdName: SyncIdName = SyncIdName.Simkl
}

open class AniListApi : SyncAPI() {
    override val name: String = "AniList"
    override val idPrefix: String = "anilist"
    override val syncIdName: SyncIdName = SyncIdName.Anilist

    data class Title(
        @JsonProperty("english") val english: String? = null,
        @JsonProperty("romaji") val romaji: String? = null,
    ) {
        companion object { @JvmField val `$stable`: Int = 0 }
    }

    data class CoverImage(
        @JsonProperty("medium") val medium: String? = null,
        @JsonProperty("large") val large: String? = null,
        @JsonProperty("extraLarge") val extraLarge: String? = null,
    ) {
        companion object { @JvmField val `$stable`: Int = 0 }
    }

    data class MediaTitle(
        @JsonProperty("romaji") val romaji: String? = null,
        @JsonProperty("english") val english: String? = null,
        @JsonProperty("native") val native: String? = null,
        @JsonProperty("userPreferred") val userPreferred: String? = null,
    ) {
        companion object { @JvmField val `$stable`: Int = 0 }
    }

    data class MediaCoverImage(
        @JsonProperty("extraLarge") val extraLarge: String? = null,
        @JsonProperty("large") val large: String? = null,
        @JsonProperty("medium") val medium: String? = null,
        @JsonProperty("color") val color: String? = null,
    ) {
        companion object { @JvmField val `$stable`: Int = 0 }
    }

    data class RecommendedMedia(
        @JsonProperty("id") val id: Int? = null,
        @JsonProperty("title") val title: MediaTitle? = null,
        @JsonProperty("coverImage") val coverImage: MediaCoverImage? = null,
    ) {
        companion object { @JvmField val `$stable`: Int = 0 }
    }

    data class Recommendation(
        @JsonProperty("mediaRecommendation") val mediaRecommendation: RecommendedMedia? = null,
    ) {
        companion object { @JvmField val `$stable`: Int = 0 }
    }

    data class RecommendationEdge(
        @JsonProperty("node") val node: Recommendation,
    ) {
        companion object { @JvmField val `$stable`: Int = 0 }
    }

    data class RecommendationConnection(
        @JsonProperty("edges") val edges: List<RecommendationEdge> = emptyList(),
        @JsonProperty("nodes") val nodes: List<Recommendation> = emptyList(),
    ) {
        companion object { @JvmField val `$stable`: Int = 0 }
    }

    data class SeasonNextAiringEpisode(
        @JsonProperty("episode") val episode: Int? = null,
        @JsonProperty("timeUntilAiring") val timeUntilAiring: Int? = null,
    ) {
        companion object { @JvmField val `$stable`: Int = 0 }
    }

    data class LikePageInfo(
        @JsonProperty("total") val total: Int? = null,
        @JsonProperty("currentPage") val currentPage: Int? = null,
        @JsonProperty("lastPage") val lastPage: Int? = null,
        @JsonProperty("perPage") val perPage: Int? = null,
        @JsonProperty("hasNextPage") val hasNextPage: Boolean? = null,
    ) {
        companion object { @JvmField val `$stable`: Int = 0 }
    }
}
