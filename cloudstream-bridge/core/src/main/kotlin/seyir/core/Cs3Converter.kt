package seyir.core

import org.objectweb.asm.ClassReader
import org.objectweb.asm.ClassWriter
import org.objectweb.asm.commons.ClassRemapper
import org.objectweb.asm.commons.Remapper
import popcornbox.dex.DexConverter
import java.io.File
import java.util.zip.ZipEntry
import java.util.zip.ZipFile
import java.util.zip.ZipOutputStream

/**
 * CloudStream'in Android eklentisini (`.cs3`: içinde `classes.dex` ve `manifest.json` bulunan zip)
 * Seyir'in yükleyebileceği bir jar'a çevirir: dex bayt kodu dex2jar ile JVM sınıflarına dönüştürülür,
 * manifest ve `assets/` dosyaları kopyalanır. Android'e özgü kaynaklar (`resources.arsc`, `res/`) taşınmaz.
 */
object Cs3Converter {
    fun convert(cs3: File, target: File) {
        ZipFile(cs3).use { zip ->
            val dex = zip.getEntry("classes.dex") ?: throw IllegalArgumentException("${cs3.name} içinde classes.dex yok")
            val manifest = zip.getEntry("manifest.json") ?: throw IllegalArgumentException("${cs3.name} içinde manifest.json yok")
            ZipOutputStream(target.outputStream()).use { out ->
                out.putNextEntry(ZipEntry("manifest.json"))
                zip.getInputStream(manifest).use { it.copyTo(out) }
                out.closeEntry()
                val written = hashSetOf("manifest.json")
                DexConverter.convert(zip.getInputStream(dex).use { it.readBytes() }) { className, bytes ->
                    val name = "$className.class"
                    if (!isReplacedAndroidBundle(name) && written.add(name)) {
                        out.putNextEntry(ZipEntry(name))
                        out.write(fixDex2jarLookalikes(bytes))
                        out.closeEntry()
                    }
                }
                copyAssets(zip, out, written)
            }
        }
    }

    internal fun copyAssets(source: ZipFile, out: ZipOutputStream, written: MutableSet<String> = hashSetOf()) {
        for (entry in source.entries()) {
            if (entry.isDirectory || !entry.name.startsWith("assets/") || !written.add(entry.name)) continue
            out.putNextEntry(ZipEntry(entry.name))
            source.getInputStream(entry).use { it.copyTo(out) }
            out.closeEntry()
        }
    }

    // Rewrites dex2jar StackMapTable/constant-pool artifacts like java/util/Object -> java/lang/Object at the bytecode level.
    internal fun fixDex2jarLookalikes(classBytes: ByteArray): ByteArray {
        val refs = runCatching { PluginCompatibility.referencedClasses(classBytes) }.getOrNull() ?: return classBytes
        if (refs.none { PluginCompatibility.isDex2jarArtifact(it) }) return classBytes
        return runCatching {
            val reader = ClassReader(classBytes)
            val writer = ClassWriter(reader, 0)
            reader.accept(ClassRemapper(writer, dex2jarRemapper), 0)
            writer.toByteArray()
        }.getOrDefault(classBytes)
    }

    private val dex2jarRemapper = object : Remapper() {
        override fun map(internalName: String): String =
            if (PluginCompatibility.isDex2jarArtifact(internalName)) {
                "java/lang/${internalName.substringAfterLast('/')}"
            } else {
                internalName
            }
    }

    // Only strip exact classes replaced by :core shims; keep bundled helpers like CfWebViewDialog/CfPrefs/CfTools intact.
    internal fun isReplacedAndroidBundle(entryName: String): Boolean {
        val clean = entryName.removeSuffix(".class")
        val bare = clean.substringBefore('$')
        return bare == "com/phisher98/cf/CfSilentSolver" ||
            bare == "com/phisher98/cf/CfSite" ||
            bare == "com/phisher98/donation/DonationManager"
    }
}
