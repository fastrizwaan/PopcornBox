// The plugin runtime (Android and CloudStream shims, .cs3 -> jar conversion,
// networking), from Devuz (GPL-3.0) at 6db5285; see ../NOTICE.md.
plugins {
    alias(libs.plugins.kotlin.jvm)
}

kotlin {
    jvmToolchain(21)
}

dependencies {
    api(project(":shared"))
    // Every API plugins see when they are compiled and run
    api(libs.cloudstream.library)
    api(libs.nicehttp)
    api(libs.jsoup)
    api(libs.jackson.kotlin)
    api(libs.gson)
    api(libs.coroutines.core)
    implementation(libs.coroutines.swing)
    // jsoup 1.22 type annotations; some plugins do not load without them
    api(libs.jspecify)
    // Android cipher names (e.g. AES/CBC/PKCS7Padding) the desktop JDK lacks
    api(libs.bouncycastle)
    // The version the CloudStream library's YouTube extractor uses
    implementation(libs.newpipe)
    // Turns CloudStream's Android plugins (.cs3, classes.dex inside) into JVM classes
    implementation(libs.dex2jar.translator)
    implementation(libs.jna)
}
