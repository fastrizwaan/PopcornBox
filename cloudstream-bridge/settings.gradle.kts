// PopcornBox CloudStream bridge.
//
// A small JVM sidecar that runs CloudStream (.cs3) plugins for PopcornBox. It
// builds on its own :core and :shared modules (from Devuz, GPL-3.0; see
// NOTICE.md): the Android/CloudStream look-alike classes, the .cs3 -> jar
// converter and the network stack. Everything it needs is in this folder.

rootProject.name = "popcornbox-cloudstream-bridge"

// The build is offline: every Maven artifact (Gradle plugins, the Kotlin
// compiler, the libraries) comes from maven-repo/, which flatpak-builder fills
// from maven-sources.json. Only tools/update-maven-sources.sh, which rewrites
// that list, passes -PonlineRepos (as can local builds outside Flatpak).
val onlineRepos = providers.gradleProperty("onlineRepos").isPresent
val offlineRepo = settingsDir.resolve("maven-repo")

pluginManagement {
    val onlineRepos = providers.gradleProperty("onlineRepos").isPresent
    repositories {
        if (onlineRepos) {
            gradlePluginPortal()
            mavenCentral()
            google()
        } else {
            maven(settingsDir.resolve("maven-repo"))
        }
    }
}

dependencyResolutionManagement {
    repositories {
        if (onlineRepos) {
            mavenCentral()
            google()
            maven("https://jitpack.io") {
                content { includeGroupByRegex("""com\.github\..*""") }
            }
        } else {
            maven(offlineRepo)
        }
    }
}

include(":shared", ":core", ":testplugin", ":teststubs", ":testpluginui")
