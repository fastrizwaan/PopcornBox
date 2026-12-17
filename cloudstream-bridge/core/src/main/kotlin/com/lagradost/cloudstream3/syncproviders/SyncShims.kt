package com.lagradost.cloudstream3.syncproviders

import com.fasterxml.jackson.annotation.JsonProperty
import com.lagradost.cloudstream3.syncproviders.providers.AniListApi
import com.lagradost.cloudstream3.syncproviders.providers.SimklApi
import com.lagradost.cloudstream3.utils.UiText

data class AuthUser(
    val name: String? = null,
    val id: Int = 0,
    val profilePicture: String? = null,
)

abstract class AuthAPI {
    open val name: String = "NONE"
    open val idPrefix: String = "NONE"
    open val hasOAuth2: Boolean = false
    open val hasPin: Boolean = false
    open fun authUser(): AuthUser? = null
}

abstract class SyncAPI : AuthAPI() {
    open var requireLibraryRefresh: Boolean = true
    open val mainUrl: String = "NONE"
    open val syncIdName: SyncIdName? = null

    open suspend fun library(): LibraryMetadata? = null

    data class LibraryList(
        val name: UiText = UiText(""),
        val items: List<LibraryItem> = emptyList(),
    )

    data class LibraryItem(
        val name: String = "",
        val url: String = "",
        val apiName: String = "",
        val posterUrl: String? = null,
        val syncId: String? = null,
    )

    data class LibraryMetadata(
        val allLibraryLists: List<LibraryList> = emptyList(),
        val supportedSyncNames: Set<SyncIdName> = emptySet(),
    )

    data class SyncResult(val name: String? = null, val id: String? = null)
    data class AbstractSyncStatus(val status: Int = 0)
    data class SyncSearchResult(val name: String = "", val apiName: String = "", val syncId: String = "", val url: String = "")
}

open class SyncRepo(open val api: SyncAPI) {
    val syncIdName: SyncIdName? = api.syncIdName
    var requireLibraryRefresh: Boolean = api.requireLibraryRefresh

    open fun authUser(): AuthUser? = api.authUser()
    open suspend fun library(): Result<SyncAPI.LibraryMetadata?> = runCatching { api.library() }
}

abstract class AccountManager {
    companion object {
        const val NONE_ID: Int = -1
        val aniListApi: AniListApi = AniListApi()
        val simklApi: SimklApi = SimklApi()
    }
}
