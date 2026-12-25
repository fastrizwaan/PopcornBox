package com.phisher98.donation

object DonationManager {
    @JvmField val `$stable`: Int = 0

    var isDialogShowing: Boolean = false

    fun checkAndShow(providerName: String? = null) {
        // Desktop no-op: skips Android DialogFragment donation popups bundled in Phisher plugins.
    }
}
