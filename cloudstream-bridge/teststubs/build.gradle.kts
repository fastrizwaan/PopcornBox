// Compile-time stand-ins for Android classes the host does not have. The UI test
// plugin compiles against them; they are never on the bridge's class path.
plugins {
    alias(libs.plugins.kotlin.jvm)
}

kotlin {
    jvmToolchain(21)
}
