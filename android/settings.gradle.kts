// PopcornBox for Android: so far a test app that runs the engine, a Nuvio and
// a CloudStream plugin on a phone or TV. See README.md.
pluginManagement {
    repositories {
        google()
        mavenCentral()
        gradlePluginPortal()
    }
}

dependencyResolutionManagement {
    repositories {
        google()
        mavenCentral()
        maven("https://jitpack.io") { content { includeGroupByRegex("""com\.github\..*""") } }
    }
}

rootProject.name = "popcornbox-android"
include(":jshost", ":bridge", ":app")
