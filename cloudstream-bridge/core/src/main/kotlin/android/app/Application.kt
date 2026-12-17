package android.app

import android.content.Context
import android.content.ContextWrapper
import android.os.Bundle

/** Minimal desktop stand-in for `android.app.Application`. */
open class Application : ContextWrapper(Context()) {
    interface ActivityLifecycleCallbacks {
        fun onActivityCreated(activity: Activity, savedInstanceState: Bundle?) {}
        fun onActivityStarted(activity: Activity) {}
        fun onActivityResumed(activity: Activity) {}
        fun onActivityPaused(activity: Activity) {}
        fun onActivityStopped(activity: Activity) {}
        fun onActivitySaveInstanceState(activity: Activity, outState: Bundle) {}
        fun onActivityDestroyed(activity: Activity) {}
    }

    override fun getApplicationContext(): Context = this

    open fun registerActivityLifecycleCallbacks(callback: ActivityLifecycleCallbacks) {}

    open fun unregisterActivityLifecycleCallbacks(callback: ActivityLifecycleCallbacks) {}
}
