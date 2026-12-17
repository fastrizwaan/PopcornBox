package android.content

open class ContextWrapper(private val base: Context) : Context() {
    override fun getApplicationContext(): Context = base.getApplicationContext()
    override fun getPackageName(): String = base.getPackageName()
    override fun getSharedPreferences(name: String, mode: Int): SharedPreferences =
        base.getSharedPreferences(name, mode)
    override fun getFilesDir() = base.getFilesDir()
    override fun getCacheDir() = base.getCacheDir()
    override fun getSystemService(name: String): Any? = base.getSystemService(name)
}
