package android.content

import seyir.core.AppDirs
import java.io.File

/**
 * Desktop replacement for android.content.Context used by CloudStream plugins.
 */
open class Context {
    private val fallbackResources by lazy {
        android.content.res.Resources(
            android.content.res.AssetManager(this::class.java.classLoader ?: ClassLoader.getSystemClassLoader()),
        )
    }

    open fun getApplicationContext(): Context = this

    open fun getResources(): android.content.res.Resources = fallbackResources

    open fun getContentResolver(): ContentResolver = ContentResolver()

    open fun getPackageName(): String = "com.lagradost.cloudstream3"

    open fun getPackageManager(): android.content.pm.PackageManager = android.content.pm.PackageManager()

    open fun getSharedPreferences(name: String, mode: Int): SharedPreferences =
        FileSharedPreferences.forName(name)

    open fun getFilesDir(): File = File(AppDirs.data, "plugin-files").apply { mkdirs() }

    open fun getCacheDir(): File = File(AppDirs.data, "cache/plugins").apply { mkdirs() }

    open fun getSystemService(name: String): Any? = when (name) {
        "activity" -> android.app.ActivityManager()
        "audio" -> android.media.AudioManager()
        "uimode" -> android.app.UiModeManager()
        else -> null
    }
}
