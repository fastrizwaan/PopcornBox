// PopcornBox CloudStream bridge.
//
// A small JVM sidecar that runs CloudStream (.cs3) plugins for PopcornBox. It
// builds against the plugin runtime of Devuz (https://github.com/devadobe11-pixel/Devuz,
// GPL-3.0): the Android/CloudStream look-alike classes, the .cs3 -> jar
// converter and the network stack. Devuz's :shared and :core modules are used
// straight from a Devuz checkout, by default ../Devuz (override with
// -PdevuzDir=<path>).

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

val devuzDir: String = providers.gradleProperty("devuzDir").orNull ?: "../Devuz"

dependencyResolutionManagement {
    repositories {
        mavenCentral()
        google()
        maven("https://jitpack.io") {
            content { includeGroupByRegex("""com\.github\..*""") }
        }
    }
    versionCatalogs {
        create("libs") { from(files("$devuzDir/gradle/libs.versions.toml")) }
    }
}

include(":shared", ":core", ":testplugin", ":teststubs", ":testpluginui")
project(":shared").projectDir = file("$devuzDir/shared")
project(":core").projectDir = file("$devuzDir/core")
