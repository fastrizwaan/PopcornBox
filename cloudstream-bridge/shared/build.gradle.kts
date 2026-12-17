// Shared CloudStream runtime pieces, from Devuz (GPL-3.0) at 6db5285; see ../NOTICE.md.
import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins {
    alias(libs.plugins.kotlin.jvm)
}

kotlin {
    jvmToolchain(21)
    compilerOptions {
        jvmTarget.set(JvmTarget.JVM_17)
    }
}

java {
    sourceCompatibility = JavaVersion.VERSION_17
    targetCompatibility = JavaVersion.VERSION_17
}

dependencies {
    api(libs.cloudstream.library)
    api(libs.nicehttp)
    api(libs.jackson.kotlin)
    api(libs.coroutines.core)
}
