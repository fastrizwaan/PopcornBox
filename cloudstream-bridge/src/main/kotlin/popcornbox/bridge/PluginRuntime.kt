// Plugin class loading and the install-time linkage check.
//
// Ported from Stream Goat (https://github.com/sherazi5110/stream-goat, GPL-3.0,
// app/.../linux/PluginClassLoader.kt and CompatChecker.kt) onto Devuz's runtime:
// generated placeholder classes for Android types a plugin's own screens use,
// the Compose `$stable` patch, and a method/field-level check that tells
// screen-only and caught references from ones that stop browsing or playback.

package popcornbox.bridge

import android.content.Context
import androidx.appcompat.app.AppCompatActivity
import com.lagradost.cloudstream3.APIHolder
import com.lagradost.cloudstream3.MainAPI
import com.lagradost.cloudstream3.plugins.BasePlugin
import com.lagradost.cloudstream3.plugins.Plugin
import com.lagradost.cloudstream3.utils.extractorApis
import org.objectweb.asm.ClassReader
import org.objectweb.asm.ClassVisitor
import org.objectweb.asm.ClassWriter
import org.objectweb.asm.MethodVisitor
import org.objectweb.asm.Opcodes
import org.objectweb.asm.Type
import org.objectweb.asm.tree.AbstractInsnNode
import org.objectweb.asm.tree.ClassNode
import org.objectweb.asm.tree.FieldInsnNode
import org.objectweb.asm.tree.MethodInsnNode
import org.objectweb.asm.tree.MethodNode
import org.objectweb.asm.tree.TypeInsnNode
import seyir.core.PluginLoader
import java.io.File
import java.io.InputStream
import java.lang.reflect.Modifier
import java.net.URLClassLoader
import java.security.CodeSigner
import java.security.CodeSource
import java.util.zip.ZipEntry
import java.util.zip.ZipFile

/** The host's classes: CloudStream's library, Devuz's Android and app shims, this bridge. */
internal val hostLoader: ClassLoader get() = PluginLoader.parentClassLoader

/**
 * Last resort of every plugin loader: an empty placeholder for any Android or CloudStream app class the host lacks
 * (Fragment, View, R, settings helpers...). A plugin whose settings screen uses them still loads and its providers
 * work; only calling into a placeholder fails, as it would have anyway.
 */
object StubClassLoader : ClassLoader("popcornbox-stubs", null) {
    private val prefixes = listOf("android.", "androidx.", "com.google.android.", "dalvik.", "com.lagradost.cloudstream3.")
    private val interfaceHints = listOf("Listener", "Callback", "Watcher", "Observer", "Provider\$Factory")
    private val generated = sortedSetOf<String>()

    fun generatedNames(): List<String> = synchronized(generated) { generated.toList() }

    override fun findClass(name: String): Class<*> {
        if (prefixes.none { name.startsWith(it) }) throw ClassNotFoundException(name)
        val writer = ClassWriter(0)
        val internal = name.replace('.', '/')
        if (interfaceHints.any { name.substringAfterLast('.').contains(it) }) {
            writer.visit(Opcodes.V11, Opcodes.ACC_PUBLIC or Opcodes.ACC_INTERFACE or Opcodes.ACC_ABSTRACT,
                internal, null, "java/lang/Object", null)
        } else {
            writer.visit(Opcodes.V11, Opcodes.ACC_PUBLIC, internal, null, "java/lang/Object", null)
            writer.visitMethod(Opcodes.ACC_PUBLIC, "<init>", "()V", null, null).apply {
                visitCode()
                visitVarInsn(Opcodes.ALOAD, 0)
                visitMethodInsn(Opcodes.INVOKESPECIAL, "java/lang/Object", "<init>", "()V", false)
                visitInsn(Opcodes.RETURN)
                visitMaxs(1, 1)
                visitEnd()
            }
        }
        writer.visitEnd()
        val bytes = writer.toByteArray()
        synchronized(generated) { generated += name }
        return defineClass(name, bytes, 0, bytes.size)
    }
}

/**
 * One loader per plugin jar. Lookup order: host, the plugin's own classes, placeholders.
 * It reads the jar itself: a `jar:` URL's stream comes from a cache kept by path for the whole process, which after
 * an update still holds the old jar.
 */
class PluginJarLoader(val jar: File) : URLClassLoader("plugin:${jar.name}", arrayOf(jar.toURI().toURL()), hostLoader) {
    private val zip = ZipFile(jar)
    private val source = CodeSource(jar.toURI().toURL(), null as Array<CodeSigner>?)

    private fun bytes(entry: String): ByteArray? =
        zip.getEntry(entry)?.let { found -> zip.getInputStream(found).use { it.readBytes() } }

    override fun findClass(name: String): Class<*> {
        val bytes = bytes(name.replace('.', '/') + ".class") ?: return StubClassLoader.loadClass(name)
        val code = if (ComposeStable.mentions(bytes)) ComposeStable.patch(bytes) { zip.getEntry("$it.class") != null } else bytes
        val pkg = name.substringBeforeLast('.', "")
        if (pkg.isNotEmpty() && getDefinedPackage(pkg) == null) {
            runCatching { definePackage(pkg, null, null, null, null, null, null, null) }
        }
        return defineClass(name, code, 0, code.size, source)
    }

    override fun getResourceAsStream(name: String): InputStream? =
        parent.getResourceAsStream(name) ?: bytes(name)?.inputStream()

    override fun close() {
        super.close()
        zip.close()
    }
}

/**
 * Plugins built with Jetpack Compose read Compose's `$stable` flag from host classes they extend (`MainAPI.$stable`).
 * The host is not built with Compose, so such a read becomes the constant 0 ("stable"); Compose never runs here.
 */
object ComposeStable {
    private val marker = "\$stable".toByteArray()

    fun mentions(bytes: ByteArray): Boolean {
        outer@ for (i in 0..bytes.size - marker.size) {
            for (j in marker.indices) if (bytes[i + j] != marker[j]) continue@outer
            return true
        }
        return false
    }

    fun patch(bytes: ByteArray, own: (String) -> Boolean): ByteArray {
        val reader = ClassReader(bytes)
        val writer = ClassWriter(reader, 0)
        reader.accept(object : ClassVisitor(Opcodes.ASM9, writer) {
            override fun visitMethod(access: Int, name: String?, descriptor: String?, signature: String?,
                                     exceptions: Array<out String>?): MethodVisitor =
                object : MethodVisitor(Opcodes.ASM9, super.visitMethod(access, name, descriptor, signature, exceptions)) {
                    override fun visitFieldInsn(opcode: Int, owner: String, fieldName: String, fieldDescriptor: String) {
                        if (opcode == Opcodes.GETSTATIC && fieldName == "\$stable" && fieldDescriptor == "I" && !own(owner)) {
                            super.visitInsn(Opcodes.ICONST_0)
                        } else {
                            super.visitFieldInsn(opcode, owner, fieldName, fieldDescriptor)
                        }
                    }
                }
        }, 0)
        return writer.toByteArray()
    }
}

class LoadedJar(
    val manifest: BasePlugin.Manifest,
    val file: File,
    val instance: BasePlugin,
    val classLoader: PluginJarLoader,
    val apis: List<MainAPI>,
)

/**
 * Loads plugin jars with [PluginJarLoader], like Devuz's PluginLoader (which it uses to read manifests).
 * CloudStream passes its main activity to `load(context)`, and plugins cast it (`context as AppCompatActivity`).
 */
class PluginSet(private val manifests: PluginLoader, private val context: Context = AppCompatActivity()) {
    private val loaded = mutableListOf<LoadedJar>()
    val plugins: List<LoadedJar> get() = synchronized(loaded) { loaded.toList() }

    fun load(file: File): LoadedJar {
        val manifest = manifests.readManifest(file)
        val className = manifest.pluginClassName ?: throw IllegalStateException("manifest.json has no pluginClassName")
        val classLoader = PluginJarLoader(file)
        try {
            val instance = classLoader.loadClass(className).getDeclaredConstructor().newInstance() as BasePlugin
            val identity = file.absolutePath
            instance.filename = identity
            if (instance is Plugin) instance.load(context) else instance.load()
            val apis = APIHolder.apis.filter { it.sourcePlugin == identity } +
                APIHolder.allProviders.filter { it.sourcePlugin == identity && it !in APIHolder.apis }
            return LoadedJar(manifest, file, instance, classLoader, apis.distinct()).also { synchronized(loaded) { loaded += it } }
        } catch (t: Throwable) {
            unregister(file.absolutePath)
            classLoader.close()
            throw t
        }
    }

    fun unload(plugin: LoadedJar) {
        runCatching { plugin.instance.beforeUnload() }
        unregister(plugin.file.absolutePath)
        synchronized(loaded) { loaded.remove(plugin) }
        runCatching { plugin.classLoader.close() }
    }

    private fun unregister(path: String) {
        APIHolder.apis.filter { it.sourcePlugin == path }.forEach { runCatching { APIHolder.removePluginMapping(it) } }
        APIHolder.allProviders.removeAll { it.sourcePlugin == path }
        extractorApis.removeAll { it.sourcePlugin == path }
    }
}

/**
 * Static linkage check of a plugin jar: every class, method and field it uses outside itself must exist in the host.
 * Nothing from the plugin is loaded or run. A missing piece only matters when it is not inside the plugin's own
 * catch-all and not part of one of its Android screens (settings, dialogs): with placeholders those still load.
 */
object Linkage {
    data class Issue(val kind: String, val owner: String, val member: String, val usedIn: String, val handled: Boolean = false) {
        val screenOnly: Boolean get() = isScreenCode(usedIn.substringBeforeLast('.')) || isUiApi(owner)
        val matters: Boolean get() = !handled && !screenOnly
        override fun toString() =
            "$kind ${owner.replace('/', '.')}${if (member.isNotEmpty()) ".$member" else ""} (in ${usedIn.replace('/', '.')})"
    }

    data class Report(val issues: List<Issue>, val requiresResources: Boolean) {
        val blocking: List<Issue> get() = issues.filter { it.matters }
        val warnings: List<Issue> get() = issues.filter { !it.matters }
        val compatible: Boolean get() = blocking.isEmpty()
    }

    private val screenWords = listOf("Settings", "Dialog", "Fragment", "Composable", "Compose", "Adapter", "Preference",
        "BackButton", "AppRestart", "Activity", "BottomSheet")
    private val screenEndings = listOf("View", "Layout", "Widget", "Screen", "Sheet", "Ui", "UI", "Button", "Holder")
    private val uiPrefixes = listOf("android/view/", "android/widget/", "androidx/fragment/", "androidx/appcompat/",
        "androidx/compose/", "androidx/recyclerview/", "androidx/preference/", "com/google/android/material/",
        "android/app/Dialog", "android/app/AlertDialog", "android/content/DialogInterface", "androidx/activity/",
        "androidx/core/content/res/", "androidx/constraintlayout/", "androidx/cardview/", "androidx/lifecycle/")

    fun isUiApi(internalName: String): Boolean = uiPrefixes.any { internalName.startsWith(it) }

    fun isScreenCode(internalName: String): Boolean {
        val pkg = internalName.substringBeforeLast('/', "").lowercase()
        if (listOf("ui", "compose", "settings", "views", "widget", "widgets", "dialogs").any { "/$pkg/".contains("/$it/") }) return true
        val simple = internalName.substringAfterLast('/').substringBefore('$')
        return simple == "R" || internalName.substringAfterLast('/').startsWith("R$") ||
            screenWords.any { simple.contains(it) } || screenEndings.any { simple.endsWith(it) }
    }

    fun check(jar: File): Report = ZipFile(jar).use { zip ->
        val requiresResources = zip.entries().asSequence().any { !it.isDirectory && it.name.startsWith("res/") }
        val entries = zip.entries().asSequence()
            .filter { it.name.endsWith(".class") && !it.name.startsWith("META-INF/") }.toList()
        fun read(entry: ZipEntry, options: Int): ClassNode? = runCatching {
            val bytes = zip.getInputStream(entry).use { it.readBytes() }
            ClassNode().also { ClassReader(bytes).accept(it, options or ClassReader.SKIP_FRAMES or ClassReader.SKIP_DEBUG) }
        }.getOrNull()
        // Members of all classes, but the code of one at a time: a big plugin's code takes hundreds of MB.
        val own = entries.mapNotNull { read(it, ClassReader.SKIP_CODE) }.associateBy { it.name }
        val issues = linkedSetOf<Issue>()
        for (cls in entries.asSequence().mapNotNull { read(it, 0) }) {
            (listOfNotNull(cls.superName) + cls.interfaces).forEach { checkClass(it, own, cls.name, issues) }
            for (method in cls.methods) {
                val where = "${cls.name}.${method.name}"
                val caught = handledRanges(method)
                for ((index, insn) in method.instructions.withIndex()) {
                    val found = linkedSetOf<Issue>()
                    when (insn) {
                        is MethodInsnNode -> if (!insn.owner.startsWith("[") &&
                            checkClass(insn.owner, own, where, found) && resolveMethod(insn.owner, insn.name, insn.desc, own) == false
                        ) found += Issue("missing method", insn.owner, insn.name + insn.desc, where)
                        is FieldInsnNode -> if (!(insn.name == "\$stable" && insn.desc == "I" && insn.owner !in own) &&
                            checkClass(insn.owner, own, where, found) && resolveField(insn.owner, insn.name, own) == false
                        ) found += Issue("missing field", insn.owner, insn.name, where)
                        is TypeInsnNode -> Type.getObjectType(insn.desc).let { t ->
                            val name = if (t.sort == Type.ARRAY) t.elementType.takeIf { it.sort == Type.OBJECT }?.internalName else t.internalName
                            if (name != null) checkClass(name, own, where, found)
                        }
                    }
                    if (found.isEmpty()) continue
                    val inCatch = caught.any { index in it }
                    found.forEach { issues += if (inCatch) it.copy(handled = true) else it }
                }
            }
        }
        // Used outside a catch-all somewhere: not handled.
        issues.removeAll { it.handled && it.copy(handled = false) in issues }
        Report(issues.toList(), requiresResources)
    }

    /** Instructions inside a handler that catches everything and does not rethrow (runCatching, catch Throwable). */
    private fun handledRanges(method: MethodNode): List<IntRange> {
        val insns = method.instructions
        return method.tryCatchBlocks.filter { tc ->
            tc.type == null || tc.type in setOf("java/lang/Throwable", "java/lang/Error", "java/lang/LinkageError", "java/lang/NoClassDefFoundError")
        }.filter { tc ->
            var n: AbstractInsnNode? = tc.handler
            var steps = 0
            while (n != null && steps++ < 400) {
                val op = n.opcode
                if (op == Opcodes.ATHROW) return@filter false
                if (op == Opcodes.GOTO || op in Opcodes.IRETURN..Opcodes.RETURN) return@filter true
                n = n.next
            }
            true
        }.map { tc -> insns.indexOf(tc.start) until insns.indexOf(tc.end) }
    }

    private fun load(name: String): Class<*>? =
        runCatching { Class.forName(name.replace('/', '.'), false, hostLoader) }.getOrNull()

    private fun checkClass(name: String, own: Map<String, ClassNode>, where: String, issues: MutableSet<Issue>): Boolean {
        if (name in own || load(name) != null || isDex2jarArtifact(name)) return true
        issues += Issue("missing class", name, "", where)
        return false
    }

    /** dex2jar sometimes leaves `java/util/Object`-like names in frames only; no real JDK class has such a name. */
    private fun isDex2jarArtifact(name: String): Boolean {
        if (!(name.startsWith("java/") || name.startsWith("javax/"))) return false
        val simple = name.substringAfterLast('/')
        return load("java/lang/$simple") != null
    }

    private fun resolveMethod(owner: String, name: String, desc: String, own: Map<String, ClassNode>): Boolean? {
        own[owner]?.let { node ->
            if (node.methods.any { it.name == name && it.desc == desc }) return true
            val supers = listOfNotNull(node.superName) + node.interfaces
            return supers.map { resolveMethod(it, name, desc, own) }
                .let { r -> if (r.any { it == true }) true else if (r.any { it == null }) null else false }
        }
        val cls = load(owner) ?: return null
        if (name == "<init>") return cls.declaredConstructors.any { Type.getConstructorDescriptor(it) == desc }
        return hierarchy(cls).any { c ->
            c.declaredMethods.any { it.name == name && Type.getMethodDescriptor(it) == desc } ||
                (c == java.lang.invoke.MethodHandle::class.java && c.declaredMethods.any { it.name == name && Modifier.isNative(it.modifiers) })
        } || (cls.isInterface && Any::class.java.declaredMethods.any { it.name == name && Type.getMethodDescriptor(it) == desc })
    }

    private fun resolveField(owner: String, name: String, own: Map<String, ClassNode>): Boolean? {
        own[owner]?.let { node ->
            if (node.fields.any { it.name == name }) return true
            val supers = listOfNotNull(node.superName) + node.interfaces
            return supers.map { resolveField(it, name, own) }
                .let { r -> if (r.any { it == true }) true else if (r.any { it == null }) null else false }
        }
        val cls = load(owner) ?: return null
        return hierarchy(cls).any { c -> c.declaredFields.any { it.name == name } }
    }

    private fun hierarchy(cls: Class<*>): Sequence<Class<*>> = sequence {
        val seen = HashSet<Class<*>>()
        val queue = ArrayDeque(listOf(cls))
        while (queue.isNotEmpty()) {
            val c = queue.removeFirst()
            if (!seen.add(c)) continue
            yield(c)
            c.superclass?.let { queue += it }
            queue += c.interfaces
        }
    }
}
