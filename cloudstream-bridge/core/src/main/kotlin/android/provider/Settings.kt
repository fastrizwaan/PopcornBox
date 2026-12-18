package android.provider

import android.content.ContentResolver
import android.content.FileSharedPreferences

class Settings {
    object Secure {
        const val ANDROID_ID = "android_id"

        /** ANDROID_ID is a random id made once per installation, as on Android; other settings are unset. */
        @JvmStatic
        @Synchronized
        fun getString(resolver: ContentResolver?, name: String?): String? {
            if (name != ANDROID_ID) return null
            val prefs = FileSharedPreferences.forName("android_settings_secure")
            return prefs.getString(ANDROID_ID, null) ?: java.util.UUID.randomUUID().toString().replace("-", "").take(16)
                .also { prefs.edit().putString(ANDROID_ID, it).commit() }
        }
    }
}
