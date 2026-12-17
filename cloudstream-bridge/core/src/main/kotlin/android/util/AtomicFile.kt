package android.util

import java.io.File
import java.io.FileInputStream
import java.io.FileOutputStream

/** Minimal JVM shim for `android.util.AtomicFile`. */
@Suppress("unused")
open class AtomicFile(private val baseName: File) {
    private val newName = File("${baseName.path}.new")

    open fun getBaseFile(): File = baseName

    open fun delete() {
        baseName.delete()
        newName.delete()
    }

    open fun startWrite(): FileOutputStream {
        baseName.parentFile?.mkdirs()
        return FileOutputStream(newName)
    }

    open fun finishWrite(str: FileOutputStream?) {
        str ?: return
        runCatching { str.fd.sync() }
        str.close()
        if (!newName.renameTo(baseName)) {
            baseName.writeBytes(newName.readBytes())
            newName.delete()
        }
    }

    open fun failWrite(str: FileOutputStream?) {
        str ?: return
        runCatching { str.close() }
        newName.delete()
    }

    open fun openRead(): FileInputStream = FileInputStream(baseName)

    open fun readFully(): ByteArray = openRead().use { it.readBytes() }
}
