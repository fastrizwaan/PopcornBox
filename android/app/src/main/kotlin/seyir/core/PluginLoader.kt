package seyir.core

import com.fasterxml.jackson.module.kotlin.jacksonObjectMapper
import com.fasterxml.jackson.module.kotlin.readValue
import com.lagradost.cloudstream3.plugins.BasePlugin
import java.io.File
import java.util.zip.ZipFile

data class PluginCandidate(val file: File, val manifest: BasePlugin.Manifest)

/** Finds plugin files and reads their manifests, as the desktop's PluginLoader; PluginSet loads them. */
class PluginLoader {
    private val mapper = jacksonObjectMapper()

    /** Readable plugins in [dir], of each name only the newest version. */
    fun discover(dir: File): List<PluginCandidate> =
        dir.listFiles { f -> f.isFile && f.extension == "jar" }.orEmpty().sortedBy { it.name }
            .mapNotNull { f -> runCatching { PluginCandidate(f, readManifest(f)) }.getOrNull() }
            .groupBy { it.manifest.name }.mapNotNull { (_, all) -> all.maxByOrNull { it.manifest.version ?: 0 } }
            .sortedBy { it.file.name }

    fun readManifest(file: File): BasePlugin.Manifest = ZipFile(file).use { zip ->
        val entry = zip.getEntry("manifest.json") ?: throw IllegalStateException("${file.name} has no manifest.json")
        zip.getInputStream(entry).use { mapper.readValue(it) }
    }

    fun validate(file: File): BasePlugin.Manifest {
        val manifest = readManifest(file)
        checkNotNull(manifest.pluginClassName) { "manifest.json has no pluginClassName" }
        ZipFile(file).use { checkNotNull(it.getEntry("classes.dex")) { "${file.name} is not an Android plugin" } }
        return manifest
    }

    companion object {
        val parentClassLoader: ClassLoader get() = PluginLoader::class.java.classLoader!!
    }
}
