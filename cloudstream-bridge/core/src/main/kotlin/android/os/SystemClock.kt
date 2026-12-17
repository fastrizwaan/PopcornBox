package android.os

/**
 * Minimal desktop stand-in for `android.os.SystemClock` so plugins using monotonic
 * timestamps or cooldown checks work on JVM desktop without `NoClassDefFoundError`.
 */
object SystemClock {
    private val bootNanos = System.nanoTime()

    @JvmStatic
    fun uptimeMillis(): Long = 1_000L + (System.nanoTime() - bootNanos) / 1_000_000L

    @JvmStatic
    fun elapsedRealtime(): Long = uptimeMillis()

    @JvmStatic
    fun elapsedRealtimeNanos(): Long = 1_000_000_000L + (System.nanoTime() - bootNanos)

    @JvmStatic
    fun currentThreadTimeMillis(): Long = uptimeMillis()

    @JvmStatic
    fun sleep(ms: Long) {
        if (ms > 0L) Thread.sleep(ms)
    }
}
