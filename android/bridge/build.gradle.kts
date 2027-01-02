// CloudStream plugins: the desktop's bridge (../cloudstream-bridge) and what it needs on Android. A module of its own, as
// the app's Compose compiler must not change these classes.
import javax.inject.Inject

plugins {
    id("com.android.library")
}

val bridge = rootDir.resolve("../cloudstream-bridge").canonicalFile

android {
    namespace = "popcornbox.bridge"
    compileSdk = 37
    defaultConfig { minSdk = 26 }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
        isCoreLibraryDesugaringEnabled = true
    }

    // The bridge is desktop code: this finds calls that older Android versions lack.
    lint {
        checkOnly += "NewApi"
        checkGeneratedSources = true
        abortOnError = true
    }
}

kotlin {
    compilerOptions { jvmTarget.set(org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17) }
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

    // What CloudStream plugins are compiled against: the same versions as cloudstream-bridge.
    api("com.github.recloudstream.cloudstream:library-android:5024ace292")
    api("com.github.Blatzar:NiceHttp:0.4.18")
    api("com.squareup.okhttp3:okhttp-dnsoverhttps:5.3.2")
    api("org.jsoup:jsoup:1.22.1")
    api("com.fasterxml.jackson.module:jackson-module-kotlin:2.13.1")
    api("com.google.code.gson:gson:2.11.0")
    api("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.11.0")
    api("com.github.teamnewpipe:NewPipeExtractor:v0.26.3")
    // Their own settings screens use these; without them such plugins do not load.
    api("androidx.appcompat:appcompat:1.7.1")
    api("androidx.preference:preference-ktx:1.2.1")
    api("com.google.android.material:material:1.13.0")
}

/** Files of one task's output folder, which the Android plugin adds to the app. */
abstract class Staged : DefaultTask() {
    @get:OutputDirectory abstract val output: DirectoryProperty
    @get:Inject abstract val files: FileSystemOperations
}

/** The bridge's own sources that do not need a desktop: see README.md. */
abstract class StageBridge : Staged() {
    @get:InputFiles @get:PathSensitive(PathSensitivity.RELATIVE) abstract val sources: ConfigurableFileCollection
    @get:Internal abstract val root: DirectoryProperty

    @TaskAction fun stage() {
        files.sync {
            into(output)
            for (f in sources.files) from(f) {
                into(f.relativeTo(root.get().asFile).invariantSeparatorsPath.substringAfter("src/main/").substringAfter('/').substringBeforeLast('/'))
                // What Android, or its older versions, lack: see Compat.kt. Lint (NewApi) finds such calls.
                filter {
                    it.replace("Thread.ofVirtual()", "seyir.core.Threads()").replace("input.readNBytes(", "seyir.core.readNBytes(input, ")
                        .replace("input.skipNBytes(", "seyir.core.skipNBytes(input, ").replace("buffer.toString(Charsets.ISO_8859_1)", "buffer.toString(\"ISO-8859-1\")")
                }
            }
        }
    }
}

val stageBridge = tasks.register<StageBridge>("stageBridge") {
    root = bridge
    val seyir = "src/main/kotlin/seyir/core"
    sources.from(
        listOf("Bridge", "Cookies").map { bridge.resolve("src/main/kotlin/popcornbox/bridge/$it.kt") },
        listOf("AppDirs", "AtomicFile", "ChallengeSolver", "CloudflareChallenge", "DomainTracker", "NoSolve", "SeyirLog", "net/HostPause", "net/Network",
            "net/NewPipeDownloader", "player/SubtitleEncoding", "relay/HostPolicy", "relay/HttpWire", "relay/PlaylistRewriter",
            "relay/StreamRelay", "relay/UpstreamRequest", "hls/HlsVariantFetcher").map { bridge.resolve("core/$seyir/$it.kt") },
        bridge.resolve("shared/$seyir/hls").listFiles(), bridge.resolve("shared/$seyir/net").listFiles(),
        fileTree(bridge.resolve("core/src/main/kotlin/com")) { exclude("**/plugins/Plugin.kt") },
        fileTree(bridge.resolve("core/src/main/java/com")))
}

androidComponents.onVariants { variant ->
    variant.sources.kotlin!!.addGeneratedSourceDirectory(stageBridge, Staged::output)
    variant.sources.java!!.addGeneratedSourceDirectory(stageBridge, Staged::output)
}
