# PopcornBox on Android

Two apps from one code base, for phones and TVs:

- **full** is PopcornBox: catalogs, search, pages with seasons, streams, a
  player, the library, addons, plugins and settings. `app/src/full`
- **checks** is a page that shows whether the engine and both kinds of plugins
  work on a device. It removes plugins and repositories, so it has its own data.
  `app/src/checks`

| Part | What it is |
| --- | --- |
| Engine | `../src/engine.py` and the modules it needs, in embedded Python 3.11 (the newest that still runs on 32-bit TV boxes) |
| Nuvio plugins | `jshost`: the same runner bundle as on the desktop, in QuickJS, with the web's functions in `web.js`. No files, and no access to the device's own addresses |
| CloudStream plugins | `bridge`: the sources of `../cloudstream-bridge` that need no desktop, and a loader that runs a `.cs3` directly |

## Build

Needs the Android SDK (platform 37.0, build tools 36.0.0), JDK 21 and Gradle 9.4.1:

    export ANDROID_HOME=~/Android/Sdk JAVA_HOME=/path/to/jdk-21
    gradle :jshost:test          # the Nuvio host, on this computer
    gradle :bridge:lintRelease :app:lintFullRelease   # calls that older Android versions lack
    gradle :app:assembleFullRelease                   # app/build/outputs/apk/full/release
    gradle :app:assembleChecksRelease                 # app/build/outputs/apk/checks/release

The release builds are signed with the debug key. Android runs a debug build
several times slower, so measure with these.

The CloudStream check needs `cloudstream-bridge/testplugin/build/libs/testplugin.jar`
(`:testplugin:jar` there); without it that check says it is not in this build.
For an emulator add `-Pabis=x86_64`.

## Run without touching the device

The checks:

    adb shell am start -S -n io.github.fastrizwaan.popcornbox.test/popcornbox.app.MainActivity
    adb logcat -s PopcornBoxTest

with `--es nuvio ADDRESS --es tmdb NUMBER` or `--es cloudstream ADDRESS --es
plugin NAME` for a repository. The app, when built with `-Pdriven=1`, takes the
extras of `HomeActivity.drive`, such as `--es open tmdb:10378 --es title "Big
Buck Bunny" --es find play`, and logs as `PopcornBox`. Do not give that build to
others: any app on the device could send them.

## Not done yet

- Torrents: they are not searched, as nothing here could play them.
- Downloads, accounts and syncing, and most of the desktop's settings.
- A plugin is not checked before it is installed: one that needs something the
  app lacks fails when it is loaded or used.
- CloudStream's splitting of the first TLS packet (against blocked sites) is not
  known to work with Android's own TLS.
- Nuvio plugins use the device's DNS, not the encrypted DNS setting.
- WebAssembly is interpreted, without imported functions and with at most 32 MB:
  a module that computes much is slow, above all in a debug build.
- `crypto.subtle` has hashes, HMAC, AES and PBKDF2.
