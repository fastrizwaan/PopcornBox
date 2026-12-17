package seyir.core

import com.fasterxml.jackson.module.kotlin.jacksonObjectMapper
import com.fasterxml.jackson.module.kotlin.readValue
import com.googlecode.d2j.DexLabel
import com.googlecode.d2j.DexType
import com.googlecode.d2j.Field
import com.googlecode.d2j.Method
import com.googlecode.d2j.Proto
import com.googlecode.d2j.reader.DexFileReader
import com.googlecode.d2j.reader.Op
import com.googlecode.d2j.visitors.DexClassVisitor
import com.googlecode.d2j.visitors.DexCodeVisitor
import com.googlecode.d2j.visitors.DexFileVisitor
import com.googlecode.d2j.visitors.DexFieldVisitor
import com.googlecode.d2j.visitors.DexMethodVisitor
import com.lagradost.cloudstream3.plugins.BasePlugin
import java.io.ByteArrayInputStream
import java.io.DataInputStream
import java.io.File
import java.util.zip.ZipFile

/**
 * Bir eklentinin Seyir'de çalışıp çalışmayacağına dair statik denetimin sonucu.
 *
 * @property missingClasses jar'da, JDK'da ve Seyir'in kendi sınıf yolunda bulunmayan sınıflar (nokta biçiminde, sıralı)
 * @property requiresResources manifest Android arayüz kaynaklarını (`requiresResources`) istiyorsa true
 */
data class CompatibilityReport(
    val missingClasses: List<String>,
    val requiresResources: Boolean = false,
) {
    /** Eksik sınıf yok ve Android kaynağı istenmiyorsa eklenti yüklenebilir. */
    val compatible: Boolean get() = missingClasses.isEmpty() && !requiresResources

    /** Eksik sınıflar paketlerine göre gruplanmış (paket → sınıf adları). */
    val missingByPackage: Map<String, List<String>>
        get() = missingClasses.groupBy { it.substringBeforeLast('.', "") }.toSortedMap()

    /** İletide göstermek için ilk [limit] eksik sınıf; fazlası varsa sonuna "(+N)" eklenir. */
    fun describeMissing(limit: Int = 3): String {
        val shown = missingClasses.take(limit).joinToString(", ")
        val more = missingClasses.size - limit
        return if (more > 0) "$shown (+$more)" else shown
    }
}

/** Bir sınıfın (iç ad: `java/lang/String`) çalışma ortamında bulunup bulunmadığını söyler. */
fun interface ClassResolver {
    fun exists(internalName: String): Boolean
}

/**
 * Eklenti jar'ının başvurduğu sınıfları sabit havuzdan (constant pool) okuyup eksik olanları bulan
 * statik denetim. Eklentinin hiçbir kodu çalıştırılmaz; yalnızca sınıf dosyaları okunur.
 *
 * Bir sınıf şu üç yerden birinde varsa karşılanmış sayılır: jar'ın kendisi, JDK (platform sınıf
 * yükleyicisi) ya da eklentilerin üst yükleyicisi olan Seyir'in kendi sınıf yolu
 * ([PluginLoader.parentClassLoader]). Yöntem ve alan düzeyinde denetim yapılmaz; yalnız sınıflara bakılır.
 */
object PluginCompatibility {
    private val mapper = jacksonObjectMapper()

    /** Gerçek çalışma ortamını (JDK + Seyir sınıf yolu) kullanan çözümleyici. */
    val runtimeResolver: ClassResolver by lazy {
        val platform = ClassLoader.getPlatformClassLoader()
        val parent = PluginLoader.parentClassLoader
        ClassResolver { name -> existsIn(platform, name) || existsIn(parent, name) }
    }

    fun check(jar: File, resolver: ClassResolver = runtimeResolver): CompatibilityReport {
        val own = HashSet<String>()
        val referenced = HashSet<String>()
        var requiresResources = false
        ZipFile(jar).use { zip ->
            val dexEntries = zip.entries().asSequence()
                .filter { !it.isDirectory && DEX_ENTRY.matches(it.name) }
                .toList()
            if (dexEntries.isNotEmpty()) {
                for (entry in dexEntries) {
                    val dexBytes = zip.getInputStream(entry).use { it.readBytes() }
                    collectDexReferences(dexBytes, own, referenced)
                }
            } else {
                collectJarReferences(zip, own, referenced)
            }
            val manifestFlag = zip.getEntry("manifest.json")?.let { entry ->
                runCatching { zip.getInputStream(entry).use { mapper.readValue<BasePlugin.Manifest>(it).requiresResources == true } }
                    .getOrDefault(false)
            } ?: false
            // Some CS3 toolchains emit requiresResources=true with only an empty resources.arsc and no res/ layouts
            requiresResources = manifestFlag && hasResFiles(zip)
        }
        val missing = referenced.asSequence()
            .filter { it !in own }
            .filter { !resolver.exists(it) }
            .filter { !isDex2jarArtifact(it) }
            .filter { !isOptionalAndroidUiClass(it) }
            .map { it.replace('/', '.') }
            .toSortedSet()
            .toList()
        return CompatibilityReport(missing, requiresResources)
    }

    /** True only when manifest sets `requiresResources=true` and the archive ships non-empty `res/` entries. */
    fun requiresUiResources(archive: File, manifestFlag: Boolean?): Boolean {
        if (manifestFlag != true) return false
        return runCatching { ZipFile(archive).use(::hasResFiles) }.getOrDefault(false)
    }

    internal fun hasResFiles(zip: ZipFile): Boolean =
        zip.entries().asSequence().any { !it.isDirectory && it.name.startsWith("res/") }

    private val DEX_ENTRY = Regex("""classes\d*\.dex""")

    private fun collectJarReferences(zip: ZipFile, own: MutableSet<String>, referenced: MutableSet<String>) {
        val classEntries = zip.entries().asSequence()
            .filter { !it.isDirectory && it.name.endsWith(".class") && !it.name.startsWith("META-INF/") }
            .toList()
        classEntries.forEach { own += it.name.removeSuffix(".class") }
        for (entry in classEntries) {
            // Bozuk bir sınıf dosyası denetimin tamamını düşürmesin; o sınıf atlanır
            runCatching { referenced += referencedClasses(zip.getInputStream(entry).use { it.readBytes() }) }
        }
    }

    /** CloudStream `.cs3` içindeki `classes.dex`'i bytecode'a çevirmeden (dex2jar/IR olmadan) doğrudan tarar. */
    private fun collectDexReferences(dexBytes: ByteArray, own: MutableSet<String>, referenced: MutableSet<String>) {
        val codeVisitor = object : DexCodeVisitor() {
            override fun visitTypeStmt(op: Op, a: Int, b: Int, type: String) = addDexType(type, referenced)
            override fun visitFilledNewArrayStmt(op: Op, args: IntArray, type: String) = addDexType(type, referenced)
            override fun visitConstStmt(op: Op, ra: Int, value: Any?) {
                if (value is DexType) addDexType(value.desc, referenced)
            }
            override fun visitFieldStmt(op: Op, a: Int, b: Int, field: Field) {
                addDexType(field.owner, referenced)
                addDexType(field.type, referenced)
            }
            override fun visitMethodStmt(op: Op, args: IntArray, method: Method) {
                addDexType(method.owner, referenced)
                method.parameterTypes?.forEach { addDexType(it, referenced) }
                addDexType(method.returnType, referenced)
            }
            override fun visitMethodStmt(op: Op, args: IntArray, method: Method, proto: Proto) {
                addDexType(method.owner, referenced)
                method.parameterTypes?.forEach { addDexType(it, referenced) }
                addDexType(method.returnType, referenced)
                proto.parameterTypes?.forEach { addDexType(it, referenced) }
                addDexType(proto.returnType, referenced)
            }
            override fun visitTryCatch(start: DexLabel, end: DexLabel, handler: Array<DexLabel>, types: Array<String?>) {
                types.forEach { addDexType(it, referenced) }
            }
        }
        val methodVisitor = object : DexMethodVisitor() {
            override fun visitCode(): DexCodeVisitor = codeVisitor
        }
        val classVisitor = object : DexClassVisitor() {
            override fun visitField(accessFlags: Int, field: Field, value: Any?): DexFieldVisitor? {
                addDexType(field.owner, referenced)
                addDexType(field.type, referenced)
                if (value is DexType) addDexType(value.desc, referenced)
                return null
            }
            override fun visitMethod(accessFlags: Int, method: Method): DexMethodVisitor {
                addDexType(method.owner, referenced)
                method.parameterTypes?.forEach { addDexType(it, referenced) }
                addDexType(method.returnType, referenced)
                return methodVisitor
            }
        }
        val fileVisitor = object : DexFileVisitor() {
            override fun visit(accessFlags: Int, className: String, superName: String?, interfaceNames: Array<String>?): DexClassVisitor? {
                val internal = dexToInternalName(className) ?: return null
                if (Cs3Converter.isReplacedAndroidBundle(internal)) return null
                own += internal
                addDexType(superName, referenced)
                interfaceNames?.forEach { addDexType(it, referenced) }
                return classVisitor
            }
        }
        DexFileReader(dexBytes).accept(
            fileVisitor,
            DexFileReader.SKIP_DEBUG or
                DexFileReader.SKIP_ANNOTATION or
                DexFileReader.SKIP_FIELD_CONSTANT or
                DexFileReader.IGNORE_READ_EXCEPTION,
        )
    }

    private fun dexToInternalName(desc: String?): String? =
        if (desc != null && desc.startsWith('L') && desc.endsWith(';') && desc.length > 2) desc.substring(1, desc.length - 1)
        else null

    private fun addDexType(desc: String?, into: MutableSet<String>) {
        if (desc.isNullOrEmpty()) return
        if (desc.indexOf('L') >= 0 && desc.endsWith(';')) addDescriptorClasses(desc, into)
        else if ('/' in desc && !desc.startsWith('[')) into += desc
    }

    // Android UI/Compose/WebView-dialog classes used only by optional plugin settings dialogs or WebView fallbacks.
    private val OPTIONAL_ANDROID_UI_PREFIXES = listOf(
        "androidx/",
        "com/google/android/material/",
        "android/annotation/",
        "android/view/",
        "android/widget/",
        "android/graphics/",
        "android/animation/",
        "android/text/",
        "android/content/res/",
        "android/content/DialogInterface",
        "android/content/Intent",
        "android/content/ClipData",
        "android/content/ClipboardManager",
        "android/content/ComponentName",
        "android/content/pm/PackageManager",
        "android/app/Dialog",
        "android/app/AlertDialog",
        "android/app/Application",
        "android/app/UiModeManager",
        "android/app/ActivityManager",
        "android/media/AudioManager",
        "android/os/Handler",
        "android/os/Looper",
        "android/os/Bundle",
        "android/os/IBinder",
        "android/os/Message",
        "android/os/SystemClock",
        "android/util/AttributeSet",
        "android/util/DisplayMetrics",
        "android/util/TypedValue",
        "android/webkit/Web",
        "android/webkit/ConsoleMessage",
        "android/webkit/ValueCallback",
        "android/webkit/DownloadListener",
        "android/webkit/JsResult",
    )

    internal fun isOptionalAndroidUiClass(internalName: String): Boolean =
        OPTIONAL_ANDROID_UI_PREFIXES.any { internalName.startsWith(it) }

    private val platformLoader: ClassLoader by lazy { ClassLoader.getPlatformClassLoader() }

    /**
     * dex2jar'ın bazı çıktılarında sabit havuzda `java/util/Object` gibi bir sınıf girdisi bulunur: yalnız
     * StackMapTable çerçevelerinde geçen, hiçbir komutun kullanmadığı bir artıktır (tür çıkarımında `Object`
     * yanlış pakete yazılmış). Çerçeve girdilerini ayırt eden bir okuyucu gerekmeden şu kural yeter: `java.*`
     * ya da `javax.*` altında olup basit adı bir `java.lang` sınıfıyla (`Object`, `String`, ...) aynı olan
     * sınıf gerçek bir eksiklik sayılmaz. Gerçek bir JDK'da böyle bir sınıf yoktur; eklenti derlenirken de
     * başvurulamaz, yani kasıtlı bir kullanımı olamaz.
     */
    internal fun isDex2jarArtifact(internalName: String): Boolean {
        if (!internalName.startsWith("java/") && !internalName.startsWith("javax/")) return false
        val pkg = internalName.substringBeforeLast('/', "")
        if (pkg == "java/lang") return false
        val simple = internalName.substringAfterLast('/')
        return existsIn(platformLoader, "java/lang/$simple")
    }

    /**
     * Tek bir sınıf dosyasının sabit havuzundan başvurulan sınıfları (iç adlarıyla) çıkarır: sınıf
     * girdileri ile alan/yöntem tanımlayıcılarında (descriptor) geçen sınıf adları. Dizi türleri
     * açılır, ilkel türler elenir.
     */
    fun referencedClasses(classBytes: ByteArray): Set<String> {
        val input = DataInputStream(ByteArrayInputStream(classBytes))
        require(input.readInt() == 0xCAFEBABE.toInt()) { "Sınıf dosyası değil" }
        input.skipBytes(4) // küçük ve büyük sürüm numaraları
        val count = input.readUnsignedShort()
        val utf8 = arrayOfNulls<String>(count)
        val classNames = ArrayList<Int>()
        val descriptors = ArrayList<Int>() // tanımlayıcı içeren Utf8 girdilerinin dizinleri
        var i = 1
        while (i < count) {
            when (val tag = input.readUnsignedByte()) {
                1 -> utf8[i] = input.readUTF()
                3, 4 -> input.skipBytes(4)
                5, 6 -> { input.skipBytes(8); i++ } // long ve double iki yer kaplar
                7 -> classNames += input.readUnsignedShort()
                8, 19, 20 -> input.skipBytes(2)
                16 -> descriptors += input.readUnsignedShort() // MethodType: tanımlayıcı
                9, 10, 11, 17, 18 -> input.skipBytes(4)
                12 -> { input.skipBytes(2); descriptors += input.readUnsignedShort() } // NameAndType: ad, tanımlayıcı
                15 -> input.skipBytes(3)
                else -> throw IllegalArgumentException("Bilinmeyen sabit havuzu etiketi: $tag")
            }
            i++
        }
        val result = LinkedHashSet<String>()
        for (index in classNames) {
            val name = utf8.getOrNull(index) ?: continue
            if (name.startsWith("[")) addDescriptorClasses(name, result) else result += name
        }
        for (index in descriptors) utf8.getOrNull(index)?.let { addDescriptorClasses(it, result) }
        return result
    }

    /** Tanımlayıcıdaki `Lpaket/Sınıf;` parçalarını toplar (`(ILjava/lang/String;)V` → java/lang/String). */
    private fun addDescriptorClasses(descriptor: String, into: MutableSet<String>) {
        var i = 0
        while (i < descriptor.length) {
            if (descriptor[i] == 'L') {
                val end = descriptor.indexOf(';', i)
                if (end < 0) return
                into += descriptor.substring(i + 1, end)
                i = end + 1
            } else i++
        }
    }

    private fun existsIn(loader: ClassLoader?, internalName: String): Boolean {
        if (loader == null) return false
        // Sınıf dosyası kaynağı her zaman görünür; sınıfı yüklemeden ve ilklendirmeden bakmak yeter
        if (loader.getResource("$internalName.class") != null) return true
        return runCatching { Class.forName(internalName.replace('/', '.'), false, loader) }.isSuccess
    }
}
