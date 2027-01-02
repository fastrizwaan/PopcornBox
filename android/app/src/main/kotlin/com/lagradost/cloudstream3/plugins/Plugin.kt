package com.lagradost.cloudstream3.plugins

import android.content.Context
import android.content.res.Resources

/** The class CloudStream's app gives its plugins to extend. */
abstract class Plugin : BasePlugin() {
    /** The plugin's own, when its manifest asks for them. */
    var resources: Resources? = null
    var openSettings: ((Context) -> Unit)? = null

    @Throws(Throwable::class)
    open fun load(context: Context) {
        load()
    }

    companion object {
        @JvmField val `$stable`: Int = 0
    }
}
