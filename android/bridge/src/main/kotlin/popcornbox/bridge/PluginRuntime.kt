// Loads CloudStream plugins on Android, under the names Bridge.kt knows from
// the desktop's PluginRuntime.kt. Android runs a plugin's dex file as it is,
// so nothing is converted and no Android classes are imitated.

package popcornbox.bridge

import android.content.Context
import android.content.res.AssetManager
import android.content.res.Resources
import com.lagradost.cloudstream3.APIHolder
import com.lagradost.cloudstream3.CloudStreamApp
import com.lagradost.cloudstream3.MainAPI
import com.lagradost.cloudstream3.plugins.BasePlugin
import com.lagradost.cloudstream3.plugins.Plugin
import com.lagradost.cloudstream3.utils.extractorApis
import dalvik.system.DexClassLoader
import seyir.core.PluginLoader
import java.io.File
import java.util.zip.ZipFile

/** The desktop's are in Main.kt. */
const val PROTOCOL_VERSION = 1
const val DEFAULT_TIMEOUT_MS = 45_000L
const val LINK_CACHE_MS = 20 * 60_000L

class LoadedJar(val manifest: BasePlugin.Manifest, val file: File, val instance: BasePlugin, val apis: List<MainAPI>)

class PluginSet(private val manifests: PluginLoader) {
    private val loaded = mutableListOf<LoadedJar>()
    val plugins: List<LoadedJar> get() = synchronized(loaded) { loaded.toList() }

    fun load(file: File): LoadedJar {
        val manifest = manifests.readManifest(file)
        val className = manifest.pluginClassName ?: throw IllegalStateException("manifest.json has no pluginClassName")
        // Android refuses code from a file the app could still change.
        check(file.setReadOnly()) { "cannot make ${file.name} read-only" }
        val context: Context = CloudStreamApp.context!!
        val loader = DexClassLoader(file.absolutePath, null, null, PluginLoader.parentClassLoader)
        try {
            val instance = loader.loadClass(className).getDeclaredConstructor().newInstance() as BasePlugin
            instance.filename = file.absolutePath
            if (instance is Plugin) {
                if (manifest.requiresResources) instance.resources = resources(file, context)
                instance.load(activity ?: context)
            } else instance.load()
            val apis = (APIHolder.apis + APIHolder.allProviders).filter { it.sourcePlugin == file.absolutePath }.distinct()
            return LoadedJar(manifest, file, instance, apis).also { synchronized(loaded) { loaded += it } }
        } catch (t: Throwable) {
            unregister(file.absolutePath)
            throw t
        }
    }

    fun unload(plugin: LoadedJar) {
        runCatching { plugin.instance.beforeUnload() }
        unregister(plugin.file.absolutePath)
        synchronized(loaded) { loaded.remove(plugin) }
    }

    private fun unregister(path: String) {
        APIHolder.apis.filter { it.sourcePlugin == path }.forEach { runCatching { APIHolder.removePluginMapping(it) } }
        APIHolder.allProviders.removeAll { it.sourcePlugin == path }
        extractorApis.removeAll { it.sourcePlugin == path }
    }

    /** The plugin's own images and layouts, as CloudStream's app opens them. */
    @Suppress("DEPRECATION")
    private fun resources(file: File, context: Context): Resources {
        val assets = AssetManager::class.java.getDeclaredConstructor().newInstance()
        AssetManager::class.java.getMethod("addAssetPath", String::class.java).invoke(assets, file.absolutePath)
        return Resources(assets, context.resources.displayMetrics, context.resources.configuration)
    }

    companion object {
        /** Plugins cast what load() gets to an activity. */
        @Volatile var activity: Context? = null
    }
}

/**
 * The desktop checks before installing that every method a plugin uses exists. Here that is not done yet, so nothing is
 * reported missing: a plugin that needs more than the app has fails when it is loaded or used.
 */
object Linkage {
    class Report(val blocking: List<String> = emptyList(), val warnings: List<String> = emptyList(), val requiresResources: Boolean) {
        val compatible get() = blocking.isEmpty()
    }

    fun check(file: File): Report = ZipFile(file).use { Report(requiresResources = it.getEntry("resources.arsc") != null) }
}
