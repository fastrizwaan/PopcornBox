package com.lagradost.cloudstream3

import android.app.Activity
import seyir.core.SeyirLog

object CommonActivity {
    var activity: Activity? = null

    fun setActivityInstance(newActivity: Activity?) {
        activity = newActivity
    }

    fun showToast(message: CharSequence? = null, duration: Int? = null) {
        if (!message.isNullOrBlank()) SeyirLog.d("CommonActivity", message.toString())
    }
}
