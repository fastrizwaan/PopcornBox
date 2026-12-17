package seyir.core

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.withTimeout
import kotlin.coroutines.CoroutineContext
import kotlin.coroutines.EmptyCoroutineContext

/**
 * Runs [block] on [Dispatchers.IO] for up to [timeoutMillis], throwing `TimeoutCancellationException` if it stalls.
 * Because the child job runs under [scope], blocking plugin calls that ignore cancellation cannot freeze the caller.
 */
suspend fun <T> withHardTimeout(
    scope: CoroutineScope,
    timeoutMillis: Long,
    extraContext: CoroutineContext = EmptyCoroutineContext,
    block: suspend () -> T,
): T {
    val work = scope.async(Dispatchers.IO + extraContext) { runCatching { block() } }
    try {
        return withTimeout(timeoutMillis) { work.await() }.getOrThrow()
    } finally {
        work.cancel()
    }
}
