package android.content.res

import java.io.File
import java.io.FileNotFoundException
import java.io.InputStream
import java.net.URLClassLoader
import java.util.jar.JarFile

/**
 * Desktop replacement for android.content.res.AssetManager reading bundled `assets/` entries
 * from a plugin's class loader.
 */
open class AssetManager(private val classLoader: ClassLoader = AssetManager::class.java.classLoader) {
    open fun open(fileName: String): InputStream {
        val clean = normalize(fileName)
            ?: throw FileNotFoundException(fileName)
        return classLoader.getResourceAsStream("assets/$clean")
            ?: throw FileNotFoundException(fileName)
    }

    open fun list(path: String): Array<String> {
        val clean = normalize(path) ?: return emptyArray()
        val prefix = if (clean.isEmpty()) "assets/" else "assets/$clean/"
        val urls = (classLoader as? URLClassLoader)?.urLs ?: return emptyArray()
        val names = linkedSetOf<String>()
        for (url in urls) {
            val file = runCatching { File(url.toURI()) }.getOrNull()?.takeIf { it.isFile } ?: continue
            runCatching {
                JarFile(file).use { jar ->
                    val entries = jar.entries()
                    while (entries.hasMoreElements()) {
                        val entry = entries.nextElement()
                        if (entry.name.startsWith(prefix) && entry.name.length > prefix.length) {
                            val child = entry.name.removePrefix(prefix).substringBefore('/')
                            if (child.isNotEmpty()) names += child
                        }
                    }
                }
            }
        }
        return names.toTypedArray()
    }

    private fun normalize(path: String): String? {
        val clean = path.replace('\\', '/').trim('/')
        if (clean.split('/').any { it == ".." }) return null
        return clean
    }
}
