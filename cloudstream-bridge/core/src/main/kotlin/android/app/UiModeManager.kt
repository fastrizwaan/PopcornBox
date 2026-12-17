package android.app

/** Minimal desktop stand-in for `android.app.UiModeManager`. */
open class UiModeManager {
    open fun getCurrentModeType(): Int = UI_MODE_TYPE_NORMAL

    companion object {
        const val UI_MODE_TYPE_UNDEFINED = 0
        const val UI_MODE_TYPE_NORMAL = 1
        const val UI_MODE_TYPE_DESK = 2
        const val UI_MODE_TYPE_CAR = 3
        const val UI_MODE_TYPE_TELEVISION = 4
    }
}
