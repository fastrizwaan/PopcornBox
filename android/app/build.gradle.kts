import org.gradle.process.ExecOperations
import java.io.ByteArrayOutputStream
import java.util.zip.ZipEntry
import java.util.zip.ZipFile
import java.util.zip.ZipOutputStream
import javax.inject.Inject

plugins {
    id("com.android.application")
    id("com.chaquo.python")
    id("org.jetbrains.kotlin.plugin.compose")
}

val repo = rootDir.resolve("..").canonicalFile
val bridge = repo.resolve("cloudstream-bridge")

android {
    namespace = "io.github.fastrizwaan.popcornbox"
    compileSdk = 37

    defaultConfig {
        applicationId = "io.github.fastrizwaan.popcornbox"
        minSdk = 26
        targetSdk = 36
        versionCode = 1
        versionName = "0.1"
        // Many TV boxes run 32-bit Android on a 64-bit chip. For an emulator: -Pabis=x86_64
        ndk { abiFilters += (providers.gradleProperty("abis").orNull ?: "arm64-v8a,armeabi-v7a").split(",") }
    }

    buildFeatures {
        compose = true
        buildConfig = true
    }

    // The checks remove plugins and repositories: they are an app of their own, with its own data.
    flavorDimensions += "app"
    productFlavors {
        create("full") {
            dimension = "app"
            // Lets "adb shell am start" open screens and add repositories. Never in a build for others: any app could.
            buildConfigField("boolean", "DRIVEN", providers.gradleProperty("driven").isPresent.toString())
        }
        create("checks") {
            dimension = "app"
            applicationIdSuffix = ".test"
            buildConfigField("boolean", "DRIVEN", "true")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
        isCoreLibraryDesugaringEnabled = true
    }

    // Plugins find the host's classes by name: nothing may be renamed or removed.
    buildTypes {
        release {
            isMinifyEnabled = false
            // Android runs a debuggable app several times slower: this one is for measuring, and installs over the other.
            signingConfig = signingConfigs.getByName("debug")
        }
    }

    // Finds calls that older Android versions lack.
    lint {
        checkOnly += "NewApi"
        abortOnError = true
    }

    packaging {
        resources {
            excludes += listOf("META-INF/{AL2.0,LGPL2.1,DEPENDENCIES,LICENSE*,NOTICE*,*.md,INDEX.LIST}", "META-INF/versions/**",
                "META-INF/*.kotlin_module", "META-INF/maven/**")
            merges += "THIRD-PARTY.txt"
        }
    }
}

kotlin {
    compilerOptions { jvmTarget.set(org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17) }
}

chaquopy {
    defaultConfig {
        // The newest that still supports 32-bit devices.
        version = "3.11"
        // Compiling the modules while building makes the first start faster; it needs the same Python on this
        // computer: -PbuildPython=/path/to/python3.11
        providers.gradleProperty("buildPython").orNull?.let { buildPython(it) } ?: pyc { src = false }
    }
}

configurations.configureEach {
    // Android has its own org.json.
    exclude(group = "org.json", module = "json")
    resolutionStrategy.dependencySubstitution {
        // NiceHttp asks for the desktop variant.
        substitute(module("com.squareup.okhttp3:okhttp-jvm")).using(module("com.squareup.okhttp3:okhttp:5.3.2"))
    }
}

dependencies {
    coreLibraryDesugaring("com.android.tools:desugar_jdk_libs_nio:2.1.5")
    implementation(project(":jshost"))
    implementation(project(":bridge"))

    implementation(platform("androidx.compose:compose-bom:2026.09.00"))
    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.material:material-icons-core")
    implementation("androidx.activity:activity-compose:1.13.1")
    implementation("androidx.lifecycle:lifecycle-viewmodel-compose:2.11.1")
    implementation("io.coil-kt.coil3:coil-compose:3.6.3")
    implementation("io.coil-kt.coil3:coil-network-okhttp:3.6.3")
    // nextlib (GPL-3.0) is FFmpeg's sound decoders, for what devices cannot decode: its version names Media3's.
    for (part in listOf("exoplayer", "exoplayer-hls", "exoplayer-dash", "datasource-okhttp", "session", "ui")) implementation("androidx.media3:media3-$part:1.11.1")
    // The square code that a phone's camera opens.
    implementation("com.google.zxing:core:3.5.3")
    implementation("io.github.anilbeesetti:nextlib-media3ext:1.11.1-0.19.0")
}

/** Files of one task's output folder, which the Android plugin adds to the app. */
abstract class Staged : DefaultTask() {
    @get:OutputDirectory abstract val output: DirectoryProperty
    @get:Inject abstract val files: FileSystemOperations
}

/** The engine: the modules of ../src that engine.py needs, as the package "popcornbox". */
abstract class StageEngine : Staged() {
    @get:InputDirectory @get:PathSensitive(PathSensitivity.RELATIVE) abstract val source: DirectoryProperty

    @TaskAction fun stage() {
        val dir = source.get().asFile
        val from = Regex("""from \.(\w+)?(?:\.\w+)* import (\([^)]*\)|[^\n]*)""")
        val found = linkedSetOf("engine", "custom_plugins_runner")
        val open = ArrayDeque(found)
        while (open.isNotEmpty()) {
            for (m in from.findAll(dir.resolve(open.removeFirst() + ".py").readText())) {
                val names = if (m.groupValues[1].isNotEmpty()) listOf(m.groupValues[1]) else Regex("""#.*""").replace(m.groupValues[2], "")
                    .trim('(', ')', ' ').split(',').map { it.trim().substringBefore(' ') }
                names.filter { dir.resolve("$it.py").isFile && found.add(it) }.forEach { open.add(it) }
            }
        }
        files.sync {
            from(dir) { include(found.map { "$it.py" } + listOf("__init__.py", "tmdb_networks.tsv")); into("popcornbox") }
            into(output)
        }
        val init = output.get().asFile.resolve("popcornbox/__init__.py")
        if (!init.exists()) init.writeText("")
        logger.lifecycle("engine: ${found.size} modules")
    }
}

val stageEngine = tasks.register<StageEngine>("stageEngine") {
    source = repo.resolve("src")
    output = layout.buildDirectory.dir("engine")
}

// Chaquopy takes a folder but not the task that fills it, and says nothing when the folder is missing.
chaquopy.sourceSets.getByName("main") { srcDir("build/engine") }
tasks.configureEach {
    if (name.startsWith("merge") && name.endsWith("PythonSources")) {
        dependsOn(stageEngine)
        val merged = layout.buildDirectory.dir("python/sources")
        doLast { check(merged.get().asFile.walk().any { it.name == "engine.py" }) { "the engine is not in the app" } }
    }
}

/** The runner bundle, and the CloudStream test plugin (built by cloudstream-bridge) as the .cs3 a repository offers. */
abstract class StageAssets : Staged() {
    @get:Optional @get:InputFile abstract val bundle: RegularFileProperty
    @get:InputFiles abstract val testPlugin: ConfigurableFileCollection
    @get:Internal abstract val sdk: DirectoryProperty
    @get:Inject abstract val exec: ExecOperations

    @TaskAction fun stage() {
        val out = output.get().asFile
        files.delete { delete(out) }
        bundle.orNull?.asFile?.let { it.copyTo(out.resolve("nuvio_runner.bundle.js")); return }
        val jar = testPlugin.files.firstOrNull { it.isFile }
        if (jar == null) {
            logger.warn("No CloudStream test plugin: build cloudstream-bridge's :testplugin:jar to have the app check one")
            return
        }
        val dex = temporaryDir.resolve("dex").apply { deleteRecursively(); mkdirs() }
        val tools = sdk.get().asFile
        exec.exec {
            commandLine("${System.getProperty("java.home")}/bin/java", "-cp", tools.resolve("build-tools/36.0.0/lib/d8.jar").path, "com.android.tools.r8.D8",
                "--release", "--min-api", "26", "--lib", tools.resolve("platforms/android-37.0/android.jar").path, "--output", dex.path, jar.path)
            errorOutput = ByteArrayOutputStream() // the library's classes are not given: a warning for each
        }
        val cs3 = out.resolve("site/cs/PopcornBoxTest.cs3").apply { parentFile.mkdirs() }
        ZipOutputStream(cs3.outputStream()).use { zip ->
            zip.putNextEntry(ZipEntry("classes.dex")); dex.resolve("classes.dex").inputStream().use { it.copyTo(zip) }
            ZipFile(jar).use { j ->
                zip.putNextEntry(ZipEntry("manifest.json")); j.getInputStream(j.getEntry("manifest.json")).use { it.copyTo(zip) }
            }
        }
    }
}

val stageAssets = tasks.register<StageAssets>("stageAssets") {
    bundle = repo.resolve("src/nuvio_runner.bundle.js")
    sdk = androidComponents.sdkComponents.sdkDirectory
}
val stageTestPlugin = tasks.register<StageAssets>("stageTestPlugin") {
    testPlugin.from(bridge.resolve("testplugin/build/libs/testplugin.jar"))
    sdk = androidComponents.sdkComponents.sdkDirectory
}

androidComponents.onVariants { variant ->
    variant.sources.assets!!.addGeneratedSourceDirectory(stageAssets, Staged::output)
    if (variant.flavorName == "checks") variant.sources.assets!!.addGeneratedSourceDirectory(stageTestPlugin, Staged::output)
}
