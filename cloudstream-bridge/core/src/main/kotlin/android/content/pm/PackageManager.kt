package android.content.pm

/**
 * Desktop replacement for android.content.pm.PackageManager: plugins ask it while they load whether they run on a TV.
 */
open class PackageManager {
    open fun hasSystemFeature(featureName: String): Boolean = false
}
