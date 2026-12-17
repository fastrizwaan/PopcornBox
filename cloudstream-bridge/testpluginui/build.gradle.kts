// An offline CloudStream plugin with an Android settings screen, built on classes
// the host lacks (androidx Fragment, an app settings helper), like many real
// plugins. Never shipped.
plugins {
    alias(libs.plugins.kotlin.jvm)
}

kotlin {
    jvmToolchain(21)
}

dependencies {
    compileOnly(project(":core"))
    compileOnly(project(":teststubs"))
}

tasks.jar {
    archiveFileName.set("testplugin-ui.jar")
}
