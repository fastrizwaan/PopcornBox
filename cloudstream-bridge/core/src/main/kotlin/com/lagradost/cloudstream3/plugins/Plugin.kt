package com.lagradost.cloudstream3.plugins

import android.content.Context

/**
 * CloudStream uygulamasındaki Plugin sınıfının masaüstü karşılığı. Eklentiler bundan türer ve
 * `load(context)` içinde `registerMainAPI` / `registerExtractorAPI` çağırır.
 */
abstract class Plugin : BasePlugin() {
    var openSettings: ((Context) -> Unit)? = null

    private val desktopResources by lazy {
        android.content.res.Resources(
            android.content.res.AssetManager(this::class.java.classLoader ?: ClassLoader.getSystemClassLoader()),
        )
    }

    /** Returns plugin-scoped assets/ resources for extensions calling `resources.assets`. */
    open fun getResources(): android.content.res.Resources = desktopResources

    /** Eklenti yüklenirken çağrılır. */
    @Throws(Throwable::class)
    open fun load(context: Context) {
        load()
    }

    companion object {
        @JvmField val `$stable`: Int = 0
    }
}
