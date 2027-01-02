# PopcornBox on Android: the test app

One page that shows whether PopcornBox's engine and both kinds of plugins work
on a phone or TV. It is not the app's interface; that comes after this works.

It runs by itself when opened: the engine, a catalog from the internet, a Nuvio
test plugin and a CloudStream test plugin. Below that, a repository of each
kind can be tried.

| Part | What it is |
| --- | --- |
| Engine | `../src/engine.py` and the modules it needs, in embedded Python 3.11 (the newest that still runs on 32-bit TV boxes) |
| Nuvio plugins | `jshost`: the same runner bundle as on the desktop, in QuickJS, with the web's functions in `web.js`. No files, and no access to the device's own addresses |
| CloudStream plugins | the sources of `../cloudstream-bridge` that need no desktop, and a loader that runs a `.cs3` directly |

## Build

Needs the Android SDK (platform 37.0, build tools 36.0.0), JDK 21 and Gradle 9.4.1:

    export ANDROID_HOME=~/Android/Sdk JAVA_HOME=/path/to/jdk-21
    gradle :jshost:test          # the Nuvio host, on this computer
    gradle :app:lintDebug        # calls that older Android versions lack
    gradle :app:assembleDebug    # app/build/outputs/apk/debug/app-debug.apk

The CloudStream check needs `cloudstream-bridge/testplugin/build/libs/testplugin.jar`
(`:testplugin:jar` there); without it that check says it is not in this build.
For an emulator add `-Pabis=x86_64`.

## Run

    adb install -r app/build/outputs/apk/debug/app-debug.apk
    adb shell am start -S -n io.github.fastrizwaan.popcornbox.test/popcornbox.app.MainActivity
    adb logcat -s PopcornBoxTest

Without typing on a TV: add `--es nuvio ADDRESS --es tmdb NUMBER` or
`--es cloudstream ADDRESS --es plugin NAME` to `am start`.

## Not done yet

- A plugin is not checked before it is installed: one that needs something the
  app lacks fails when it is loaded or used.
- CloudStream's splitting of the first TLS packet (against blocked sites) is not
  known to work with Android's own TLS.
- Nuvio plugins use the device's DNS, not the encrypted DNS setting.
- WebAssembly is interpreted, without imported functions and with at most 32 MB:
  a module that computes much is slow, above all in a debug build.
- `crypto.subtle` has hashes, HMAC, AES and PBKDF2.
