package popcornbox.app

import android.graphics.Typeface
import android.os.Bundle
import android.text.InputType
import android.util.Log
import android.view.WindowManager
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity
import com.lagradost.cloudstream3.CommonActivity
import popcornbox.bridge.PluginSet
import java.util.concurrent.Executors

private const val LOG = "PopcornBoxTest"

/** One page that works with a remote or a finger: the checks, and a plugin repository of each kind to try. */
class MainActivity : AppCompatActivity() {
    private val worker = Executors.newSingleThreadExecutor()
    private lateinit var output: TextView
    private val buttons = mutableListOf<Button>()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        PluginSet.activity = this
        CommonActivity.setActivityInstance(this)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        val space = (24 * resources.displayMetrics.density).toInt()
        val page = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(space, 2 * space, space, 2 * space) }
        fun label(text: String) = page.addView(TextView(this).apply { this.text = text; textSize = 18f; setPadding(0, space, 0, 0) })
        fun field(hint: String, value: String = "") = EditText(this).apply {
            this.hint = hint
            setText(value)
            isSingleLine = true
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
            page.addView(this)
        }
        fun button(text: String, work: (Checks) -> Unit) = page.addView(Button(this).apply {
            this.text = text
            setOnClickListener { run(work) }
            buttons += this
        })

        button("Run the checks", ::builtIn)
        output = TextView(this).apply { typeface = Typeface.MONOSPACE; textSize = 14f; setTextIsSelectable(false); setPadding(0, space, 0, 0) }
        page.addView(output)
        label("Try a Nuvio repository")
        val nuvio = field("Address of its manifest.json", intent.getStringExtra("nuvio").orEmpty())
        val film = field("TMDB number of a film", intent.getStringExtra("tmdb") ?: "27205")
        val tryNuvio = { c: Checks -> one("Nuvio repository") { c.nuvio(nuvio.text.toString().trim(), film.text.toString().trim()) } }
        button("Add it and search streams", tryNuvio)
        label("Try a CloudStream repository")
        val cloud = field("Address of its repo.json", intent.getStringExtra("cloudstream").orEmpty())
        val plugin = field("Name of a plugin in it", intent.getStringExtra("plugin").orEmpty())
        val tryCloud = { c: Checks -> one("CloudStream repository") { c.cloudstream(cloud.text.toString().trim(), plugin.text.toString().trim()) } }
        button("Install the plugin and search streams", tryCloud)

        setContentView(ScrollView(this).apply { addView(page) })
        buttons.first().requestFocus()
        run { checks ->
            if (nuvio.text.isBlank() && cloud.text.isBlank()) builtIn(checks)
            // Given with "adb shell am start", so that a test needs no typing with a remote.
            if (nuvio.text.isNotBlank()) tryNuvio(checks)
            if (cloud.text.isNotBlank()) tryCloud(checks)
        }
    }

    override fun onDestroy() {
        PluginSet.activity = null
        CommonActivity.setActivityInstance(null)
        worker.shutdownNow()
        super.onDestroy()
    }

    private fun builtIn(checks: Checks) {
        say("Android ${android.os.Build.VERSION.RELEASE}, ${android.os.Build.SUPPORTED_ABIS.joinToString()}")
        checks.builtIn().forEach { (name, check) -> one(name, check) }
        say("The checks are done.")
    }

    private fun one(name: String, check: () -> String) {
        val start = System.nanoTime()
        val result = try {
            "OK      $name: ${check()}"
        } catch (t: Throwable) {
            Log.e(LOG, name, t)
            "FAILED  $name: ${t.message ?: t}"
        }
        say("$result (${"%.1f".format((System.nanoTime() - start) / 1e9)} s)")
    }

    private fun run(work: (Checks) -> Unit) {
        buttons.forEach { it.isEnabled = false }
        output.text = ""
        worker.execute {
            try {
                work(Checks(application as PopcornApp, ::say))
            } finally {
                runOnUiThread { buttons.forEach { it.isEnabled = true }; buttons.first().requestFocus() }
            }
        }
    }

    /** On the screen and in the log: adb logcat -s PopcornBoxTest */
    private fun say(line: String) {
        Log.i(LOG, line)
        runOnUiThread { output.append(line + "\n") }
    }
}
