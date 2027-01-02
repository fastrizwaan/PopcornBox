// Runs Nuvio scrapers in QuickJS. Plain JVM code, so that it is tested on a
// computer; the app gets the Android variants of the same libraries.
plugins {
    id("org.jetbrains.kotlin.jvm")
}

kotlin {
    compilerOptions { jvmTarget.set(org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17) }
}

java {
    sourceCompatibility = JavaVersion.VERSION_17
    targetCompatibility = JavaVersion.VERSION_17
}

dependencies {
    implementation("io.github.dokar3:quickjs-kt:1.1.5")
    implementation("com.squareup.okhttp3:okhttp:5.3.2")
    implementation("com.google.code.gson:gson:2.11.0")
    implementation("run.endive:runtime:1.3.1")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-core:1.11.0")
    testImplementation(kotlin("test"))
}

tasks.test {
    useJUnitPlatform()
    val bundle = rootDir.resolve("../src/nuvio_runner.bundle.js")
    inputs.file(bundle)
    systemProperty("runner.bundle", bundle.absolutePath)
    testLogging { events("passed", "failed"); exceptionFormat = org.gradle.api.tasks.testing.logging.TestExceptionFormat.FULL }
}
