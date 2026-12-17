package android.media

/** Minimal desktop stand-in for `android.media.AudioManager`. */
open class AudioManager {
    open fun getStreamVolume(streamType: Int): Int = 10

    open fun getStreamMaxVolume(streamType: Int): Int = 15

    open fun setStreamVolume(streamType: Int, index: Int, flags: Int) {}

    companion object {
        const val STREAM_MUSIC = 3
        const val FLAG_SHOW_UI = 1
    }
}
