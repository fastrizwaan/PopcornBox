package android.content

/** Minimal desktop stand-in for `android.content.DialogInterface` listeners used by plugins. */
interface DialogInterface {
    fun cancel()
    fun dismiss()

    fun interface OnClickListener {
        fun onClick(dialog: DialogInterface, which: Int)
    }

    fun interface OnMultiChoiceClickListener {
        fun onClick(dialog: DialogInterface, which: Int, isChecked: Boolean)
    }

    fun interface OnDismissListener {
        fun onDismiss(dialog: DialogInterface)
    }

    fun interface OnCancelListener {
        fun onCancel(dialog: DialogInterface)
    }

    companion object {
        const val BUTTON_POSITIVE = -1
        const val BUTTON_NEGATIVE = -2
        const val BUTTON_NEUTRAL = -3
    }
}
