package android.os

/**
 * Minimal desktop stand-in for `android.os.Process` so plugins calling `myPid()`, `myTid()`,
 * or `setThreadPriority(...)` pass static checks and run safely on JVM desktop.
 */
open class Process {
    companion object {
        const val THREAD_PRIORITY_DEFAULT: Int = 0
        const val THREAD_PRIORITY_LOWEST: Int = 19
        const val THREAD_PRIORITY_BACKGROUND: Int = 10
        const val THREAD_PRIORITY_FOREGROUND: Int = -2
        const val THREAD_PRIORITY_DISPLAY: Int = -4
        const val THREAD_PRIORITY_URGENT_DISPLAY: Int = -8
        const val THREAD_PRIORITY_AUDIO: Int = -16
        const val THREAD_PRIORITY_URGENT_AUDIO: Int = -19
        const val THREAD_PRIORITY_MORE_FAVORABLE: Int = -1
        const val THREAD_PRIORITY_LESS_FAVORABLE: Int = 1

        const val SYSTEM_UID: Int = 1000
        const val FIRST_APPLICATION_UID: Int = 10000
        const val LAST_APPLICATION_UID: Int = 19999
        const val INVALID_UID: Int = -1
        const val INVALID_PID: Int = -1

        private val startedAtMs = System.currentTimeMillis()

        @JvmStatic
        fun myPid(): Int = ProcessHandle.current().pid().toInt()

        @JvmStatic
        @Suppress("DEPRECATION")
        fun myTid(): Int = Thread.currentThread().id.toInt()

        @JvmStatic
        fun myUid(): Int = FIRST_APPLICATION_UID

        @JvmStatic
        fun getElapsedCpuTime(): Long = (System.currentTimeMillis() - startedAtMs).coerceAtLeast(0L)

        @JvmStatic
        fun setThreadPriority(priority: Int) {}

        @JvmStatic
        fun setThreadPriority(tid: Int, priority: Int) {}

        @JvmStatic
        fun getThreadPriority(tid: Int): Int = THREAD_PRIORITY_DEFAULT

        @JvmStatic
        fun is64Bit(): Boolean = System.getProperty("os.arch")?.contains("64") != false

        @JvmStatic
        fun killProcess(pid: Int) {}
    }
}
