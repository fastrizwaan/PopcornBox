package android.webkit

import android.content.Context

interface ValueCallback<T> {
    fun onReceiveValue(value: T)
}

open class WebSettings {
    open var javaScriptEnabled: Boolean = true
    open var domStorageEnabled: Boolean = true
    open var blockNetworkImage: Boolean = false
    open var allowFileAccess: Boolean = false
    open var allowContentAccess: Boolean = false
    open var userAgentString: String = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
}

open class WebView(context: Context? = null) {
    private val webSettings = WebSettings()

    open fun getSettings(): WebSettings = webSettings
    open fun addJavascriptInterface(obj: Any?, name: String?) {}
    open fun loadUrl(url: String?) {}
    open fun loadDataWithBaseURL(baseUrl: String?, data: String?, mimeType: String?, encoding: String?, historyUrl: String?) {}
    open fun evaluateJavascript(script: String?, resultCallback: ValueCallback<String?>?) {
        resultCallback?.onReceiveValue(null)
    }
    open fun setWebViewClient(client: Any?) {}
    open fun setWebChromeClient(client: Any?) {}
    open fun stopLoading() {}
    open fun destroy() {}
}
