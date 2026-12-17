package android.util

/**
 * Minimal desktop stand-in for `android.util.LruCache` backed by an access-ordered [LinkedHashMap].
 */
open class LruCache<K : Any, V : Any>(private var maxSize: Int) {
    private val map: LinkedHashMap<K, V>
    private var size: Int = 0
    private var putCount: Int = 0
    private var createCount: Int = 0
    private var evictionCount: Int = 0
    private var hitCount: Int = 0
    private var missCount: Int = 0

    init {
        require(maxSize > 0) { "maxSize <= 0" }
        map = LinkedHashMap(0, 0.75f, true)
    }

    open fun resize(maxSize: Int) {
        require(maxSize > 0) { "maxSize <= 0" }
        synchronized(this) { this.maxSize = maxSize }
        trimToSize(maxSize)
    }

    fun get(key: K): V? {
        var mapValue: V?
        synchronized(this) {
            mapValue = map[key]
            if (mapValue != null) {
                hitCount++
                return mapValue
            }
            missCount++
        }
        val created = create(key) ?: return null
        synchronized(this) {
            createCount++
            val existing = map.put(key, created)
            mapValue = existing
            if (existing != null) {
                map.put(key, existing)
            } else {
                size += safeSizeOf(key, created)
            }
        }
        if (mapValue != null) {
            entryRemoved(false, key, created, mapValue)
            return mapValue
        }
        trimToSize(maxSize)
        return created
    }

    fun put(key: K, value: V): V? {
        val previous: V?
        synchronized(this) {
            putCount++
            size += safeSizeOf(key, value)
            previous = map.put(key, value)
            if (previous != null) size -= safeSizeOf(key, previous)
        }
        if (previous != null) entryRemoved(false, key, previous, value)
        trimToSize(maxSize)
        return previous
    }

    open fun trimToSize(maxSize: Int) {
        while (true) {
            var key: K
            var value: V
            synchronized(this) {
                check(!(size < 0 || (map.isEmpty() && size != 0))) { "${javaClass.name}.sizeOf() is reporting inconsistent results!" }
                if (size <= maxSize || map.isEmpty()) return
                val toEvict = map.entries.iterator().next()
                key = toEvict.key
                value = toEvict.value
                map.remove(key)
                size -= safeSizeOf(key, value)
                evictionCount++
            }
            entryRemoved(true, key, value, null)
        }
    }

    fun remove(key: K): V? {
        val previous: V?
        synchronized(this) {
            previous = map.remove(key)
            if (previous != null) size -= safeSizeOf(key, previous)
        }
        if (previous != null) entryRemoved(false, key, previous, null)
        return previous
    }

    protected open fun entryRemoved(evicted: Boolean, key: K, oldValue: V, newValue: V?) {}

    protected open fun create(key: K): V? = null

    private fun safeSizeOf(key: K, value: V): Int {
        val result = sizeOf(key, value)
        check(result >= 0) { "Negative size: $key=$value" }
        return result
    }

    protected open fun sizeOf(key: K, value: V): Int = 1

    fun evictAll() = trimToSize(-1)

    @Synchronized fun size(): Int = size
    @Synchronized fun maxSize(): Int = maxSize
    @Synchronized fun hitCount(): Int = hitCount
    @Synchronized fun missCount(): Int = missCount
    @Synchronized fun createCount(): Int = createCount
    @Synchronized fun putCount(): Int = putCount
    @Synchronized fun evictionCount(): Int = evictionCount
    @Synchronized fun snapshot(): MutableMap<K, V> = LinkedHashMap(map)
}
