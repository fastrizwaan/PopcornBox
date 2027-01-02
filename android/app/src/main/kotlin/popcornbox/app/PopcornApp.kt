package popcornbox.app

import android.app.Application
import com.chaquo.python.PyObject
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import com.google.gson.Gson
import com.google.gson.JsonElement
import com.google.gson.JsonParser
import com.lagradost.cloudstream3.CloudStreamApp
import java.io.File

const val TAG = "PopcornBox"

interface AddingListener { fun added(text: String) }

class PopcornApp : Application() {
    override fun onCreate() {
        super.onCreate()
        // Before any bridge class is used.
        System.setProperty("seyir.data", File(filesDir, "bridge").apply { mkdirs() }.path)
        CloudStreamApp.context = this
        // The CloudStream library keeps its own, for the WebView that solves pages made by scripts.
        // It wraps it in a weak reference itself, and takes anything but a context for none.
        com.lagradost.api.setContext(this)
        check(com.lagradost.api.getContext() === this)
    }

    private val gson = Gson()

    /** Starts Python and the engine the first time: off the main thread. */
    private val python: PyObject by lazy {
        if (!Python.isStarted()) Python.start(AndroidPlatform(this))
        Python.getInstance().getModule("popcornbox_android").also {
            val bundle = assets.open("nuvio_runner.bundle.js").use { s -> s.readBytes().decodeToString() }
            it.callAttr("start", File(filesDir, "engine").path, File(cacheDir, "engine").path, JsHost(bundle), BridgeHost())
        }
    }

    /** One engine method: see src/engine.py. */
    fun engine(method: String, vararg params: Pair<String, Any?>): JsonElement {
        val request = gson.toJson(mapOf("method" to method, "params" to params.toMap().filterValues { it != null }))
        val answer = JsonParser.parseString(python.callAttr("call", request).toString()).asJsonObject
        if (!answer["ok"].asBoolean) throw IllegalStateException(answer["error"].asString)
        return answer["result"]
    }

    /** Serves a page on the home network that adds addons and plugins; its address. */
    fun openAdding(listener: AddingListener): String = python.callAttr("open_adding", listener).toString()
    fun closeAdding() { python.callAttr("close_adding") }

    /** The address of the test repositories in the app's assets. */
    val site: String by lazy {
        val dir = File(cacheDir, "site").apply { deleteRecursively() }
        for (folder in listOf("nuvio", "cs")) for (name in assets.list("site/$folder").orEmpty()) {
            assets.open("site/$folder/$name").use { from -> File(dir, folder).apply { mkdirs() }.resolve(name).outputStream().use(from::copyTo) }
        }
        python.callAttr("serve", dir.path).toString()
    }
}
