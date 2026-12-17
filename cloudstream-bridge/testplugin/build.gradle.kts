// A tiny CloudStream plugin with fixed, offline data. Used by the bridge's
// own tests and PopcornBox's integration test; never shipped.
plugins {
    alias(libs.plugins.kotlin.jvm)
}

kotlin {
    jvmToolchain(21)
}

dependencies {
    compileOnly(project(":core"))
}

tasks.jar {
    archiveFileName.set("testplugin.jar")
}
