// PopcornBox CloudStream bridge.
//
// A small JVM sidecar that runs CloudStream (.cs3) plugins for PopcornBox. It
// builds on its own :core and :shared modules (from Devuz, GPL-3.0; see
// NOTICE.md): the Android/CloudStream look-alike classes, the .cs3 -> jar
// converter and the network stack. Everything it needs is in this folder.

rootProject.name = "popcornbox-cloudstream-bridge"

pluginManagement {
    repositories {
        gradlePluginPortal()
        mavenCentral()
        google()
    }
}

plugins {
    id("org.gradle.toolchains.foojay-resolver-convention") version "1.0.0"
}

dependencyResolutionManagement {
    repositories {
        mavenCentral()
        google()
        maven("https://jitpack.io") {
            content { includeGroupByRegex("""com\.github\..*""") }
        }
    }
}

include(":shared", ":core", ":testplugin", ":teststubs", ":testpluginui")
