plugins {
    alias(libs.plugins.kotlin.jvm)
    application
}

// Devuz ships its own org.json (Android behaviour); NiceHttp's org.json:json
// must not reach the class path (same rule as Devuz's root build).
allprojects {
    configurations.configureEach { exclude(group = "org.json", module = "json") }
}

kotlin {
    jvmToolchain(21)
}

dependencies {
    implementation(project(":core"))
    // Plugin class loading and the linkage check (PluginRuntime.kt).
    implementation("org.ow2.asm:asm:9.9")
    implementation("org.ow2.asm:asm-tree:9.9")
    testImplementation(kotlin("test"))
}

application {
    mainClass.set("popcornbox.bridge.MainKt")
    applicationName = "popcornbox-cloudstream-bridge"
    applicationDefaultJvmArgs = listOf("-Dfile.encoding=UTF-8", "-Dstdout.encoding=UTF-8")
}

tasks.test {
    useJUnitPlatform()
    dependsOn(":testplugin:jar")
    systemProperty("bridge.testPlugin", project(":testplugin").layout.buildDirectory.file("libs/testplugin.jar").get().asFile.absolutePath)
}
