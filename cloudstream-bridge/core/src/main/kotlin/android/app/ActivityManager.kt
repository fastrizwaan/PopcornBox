package android.app

open class ActivityManager {
    open class MemoryInfo {
        @JvmField var availMem: Long = Runtime.getRuntime().freeMemory()
        @JvmField var totalMem: Long = Runtime.getRuntime().maxMemory().coerceAtLeast(2L * 1024 * 1024 * 1024)
        @JvmField var lowMemory: Boolean = false
    }

    open fun isLowRamDevice(): Boolean = false

    open fun getMemoryInfo(outInfo: MemoryInfo) {
        outInfo.availMem = Runtime.getRuntime().freeMemory()
        outInfo.totalMem = Runtime.getRuntime().maxMemory().coerceAtLeast(2L * 1024 * 1024 * 1024)
        outInfo.lowMemory = false
    }
}
