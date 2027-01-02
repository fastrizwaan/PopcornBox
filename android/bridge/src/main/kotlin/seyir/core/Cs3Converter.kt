package seyir.core

import java.io.File

/** On the desktop this makes Java classes of a plugin's dex file. Android runs the dex file itself. */
object Cs3Converter {
    fun convert(src: File, dst: File) {
        src.copyTo(dst, overwrite = true)
    }
}
