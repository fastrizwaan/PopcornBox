package android.content

import com.fasterxml.jackson.module.kotlin.jacksonObjectMapper
import com.fasterxml.jackson.module.kotlin.readValue
import seyir.core.AppDirs
import seyir.core.AtomicFile
import java.io.File
import java.util.concurrent.ConcurrentHashMap

interface SharedPreferences {
    fun getAll(): Map<String, *>
    fun getString(key: String, defValue: String?): String?
    fun getStringSet(key: String, defValues: Set<String>?): Set<String>?
    fun getInt(key: String, defValue: Int): Int
    fun getLong(key: String, defValue: Long): Long
    fun getFloat(key: String, defValue: Float): Float
    fun getBoolean(key: String, defValue: Boolean): Boolean
    fun contains(key: String): Boolean
    fun edit(): Editor
    fun registerOnSharedPreferenceChangeListener(listener: OnSharedPreferenceChangeListener) {}
    fun unregisterOnSharedPreferenceChangeListener(listener: OnSharedPreferenceChangeListener) {}

    interface OnSharedPreferenceChangeListener {
        fun onSharedPreferenceChanged(sharedPreferences: SharedPreferences, key: String?)
    }

    interface Editor {
        fun putString(key: String, value: String?): Editor
        fun putStringSet(key: String, values: Set<String>?): Editor
        fun putInt(key: String, value: Int): Editor
        fun putLong(key: String, value: Long): Editor
        fun putFloat(key: String, value: Float): Editor
        fun putBoolean(key: String, value: Boolean): Editor
        fun remove(key: String): Editor
        fun clear(): Editor
        fun commit(): Boolean
        fun apply()
    }
}

internal class FileSharedPreferences(private val file: File) : SharedPreferences {
    private val lock = Any()
    private val values = LinkedHashMap<String, Any?>()

    init {
        if (file.isFile) {
            runCatching {
                val loaded: Map<String, Any?> = mapper.readValue(file)
                values.putAll(loaded)
            }
        }
    }

    override fun getAll(): Map<String, *> = synchronized(lock) { LinkedHashMap(values) }
    override fun getString(key: String, defValue: String?): String? = synchronized(lock) { values[key] as? String ?: defValue }
    @Suppress("UNCHECKED_CAST")
    override fun getStringSet(key: String, defValues: Set<String>?): Set<String>? = synchronized(lock) {
        (values[key] as? Collection<*>)?.filterIsInstance<String>()?.toSet() ?: defValues
    }
    override fun getInt(key: String, defValue: Int): Int = synchronized(lock) { (values[key] as? Number)?.toInt() ?: defValue }
    override fun getLong(key: String, defValue: Long): Long = synchronized(lock) { (values[key] as? Number)?.toLong() ?: defValue }
    override fun getFloat(key: String, defValue: Float): Float = synchronized(lock) { (values[key] as? Number)?.toFloat() ?: defValue }
    override fun getBoolean(key: String, defValue: Boolean): Boolean = synchronized(lock) { values[key] as? Boolean ?: defValue }
    override fun contains(key: String): Boolean = synchronized(lock) { values.containsKey(key) }
    override fun edit(): SharedPreferences.Editor = EditorImpl()

    private inner class EditorImpl : SharedPreferences.Editor {
        private val pending = LinkedHashMap<String, Any?>()
        private val removals = HashSet<String>()
        private var clearAll = false

        override fun putString(key: String, value: String?) = apply { if (value == null) remove(key) else { pending[key] = value; removals.remove(key) } }
        override fun putStringSet(key: String, values: Set<String>?) = apply { if (values == null) remove(key) else { pending[key] = values.toList(); removals.remove(key) } }
        override fun putInt(key: String, value: Int) = apply { pending[key] = value; removals.remove(key) }
        override fun putLong(key: String, value: Long) = apply { pending[key] = value; removals.remove(key) }
        override fun putFloat(key: String, value: Float) = apply { pending[key] = value; removals.remove(key) }
        override fun putBoolean(key: String, value: Boolean) = apply { pending[key] = value; removals.remove(key) }
        override fun remove(key: String) = apply { removals += key; pending.remove(key) }
        override fun clear() = apply { clearAll = true; pending.clear(); removals.clear() }
        override fun apply() { commit() }

        override fun commit(): Boolean = synchronized(lock) {
            if (clearAll) values.clear()
            removals.forEach { values.remove(it) }
            values.putAll(pending)
            runCatching<Unit> {
                AtomicFile.replace(file) { it.writeBytes(mapper.writeValueAsBytes(values)) }
            }.isSuccess
        }
    }

    companion object {
        private val mapper = jacksonObjectMapper()
        private val instances = ConcurrentHashMap<String, FileSharedPreferences>()

        fun forName(name: String): SharedPreferences {
            val safe = name.replace(Regex("[^A-Za-z0-9._-]"), "_").ifBlank { "default" }
            return instances.computeIfAbsent(safe) {
                FileSharedPreferences(File(AppDirs.data, "plugin-prefs/$safe.json"))
            }
        }
    }
}
