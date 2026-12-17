package android.content.res

/** Minimal Android Resources shim exposing [AssetManager] for asset-based plugins. */
open class Resources(private val assetManager: AssetManager = AssetManager()) {
    open fun getAssets(): AssetManager = assetManager
}
