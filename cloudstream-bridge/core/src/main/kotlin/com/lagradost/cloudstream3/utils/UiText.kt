package com.lagradost.cloudstream3.utils

import android.content.Context

open class UiText(private val text: String = "") {
    open fun asString(context: Context?): String = text
    override fun toString(): String = text

    companion object {
        @JvmField val `$stable`: Int = 0
    }
}
