package com.lagradost.cloudstream3.utils

import android.content.Context
import android.content.SharedPreferences
import com.fasterxml.jackson.core.type.TypeReference
import com.lagradost.cloudstream3.mapper

object DataStore {
    const val PREFERENCES_NAME = "rebuild_preference"
    val mapper = com.lagradost.cloudstream3.mapper

    fun Context.getSharedPrefs(): SharedPreferences = getSharedPreferences(PREFERENCES_NAME, 0)
    fun Context.getDefaultSharedPrefs(): SharedPreferences = getSharedPrefs()

    fun getFolderName(folder: String, path: String): String = "${folder.trimEnd('/')}/$path"

    fun Context.getKeys(folder: String): List<String> {
        val prefix = folder.trimEnd('/') + "/"
        return getSharedPrefs().getAll().keys.filter { it.startsWith(prefix) }
    }

    fun Context.containsKey(path: String): Boolean = getSharedPrefs().contains(path)
    fun Context.containsKey(folder: String, path: String): Boolean = containsKey(getFolderName(folder, path))

    fun Context.removeKey(path: String) {
        getSharedPrefs().edit().remove(path).apply()
    }

    fun Context.removeKey(folder: String, path: String) = removeKey(getFolderName(folder, path))

    fun Context.removeKeys(folder: String): Int {
        val keys = getKeys(folder)
        val editor = getSharedPrefs().edit()
        keys.forEach { editor.remove(it) }
        editor.apply()
        return keys.size
    }

    fun <T> Context.setKey(path: String, value: T) {
        val json = mapper.writeValueAsString(value)
        getSharedPrefs().edit().putString(path, json).apply()
    }

    fun <T> Context.setKey(folder: String, path: String, value: T) = setKey(getFolderName(folder, path), value)

    fun <T : Any> Context.getKey(path: String, valueType: Class<T>): T? {
        val raw = getSharedPrefs().getString(path, null) ?: return null
        return runCatching { mapper.readValue(raw, valueType) }.getOrNull()
    }

    fun <T : Any> String.toKotlinObject(valueType: Class<T>): T = mapper.readValue(this, valueType)

    inline fun <reified T : Any> Context.getKey(path: String, defVal: T? = null): T? {
        val raw = getSharedPrefs().getString(path, null) ?: return defVal
        return runCatching { mapper.readValue(raw, object : TypeReference<T>() {}) }.getOrNull() ?: defVal
    }

    inline fun <reified T : Any> Context.getKey(folder: String, path: String, defVal: T? = null): T? =
        getKey(getFolderName(folder, path), defVal)
}
