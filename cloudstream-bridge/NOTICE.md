# popcornbox-cloudstream-bridge: notices

The bridge is part of PopcornBox and is licensed under the GNU GPL, version 3.

It builds on:

- **Devuz** (GPL-3.0), https://github.com/devadobe11-pixel/Devuz: the `core` and
  `shared` modules (.cs3 conversion, Android and CloudStream app shims, networking,
  domain tracking, stream relay), copied into `core/` and `shared/` from commit
  6db5285 (its license and notices are in `third_party/`).
- **Stream Goat** (GPL-3.0), https://github.com/sherazi5110/stream-goat:
  `src/main/kotlin/popcornbox/bridge/PluginRuntime.kt` ports its plugin class
  loader (placeholder Android classes, the Compose `$stable` patch) and its
  linkage check from `PluginClassLoader.kt` and `CompatChecker.kt`.
- **dex2jar** (Apache License 2.0), https://github.com/ThexXTURBOXx/dex2jar:
  `core/src/main/java/popcornbox/dex/` holds changed versions of its conversion
  steps that need far less memory for large methods (from 2.4.28).
- **CloudStream** (GPL-3.0), https://github.com/recloudstream/cloudstream: the
  extension library plugins are compiled against.

`maven-sources.json` lists the unmodified Maven artifacts the build uses
(Gradle plugins, the Kotlin compiler and the libraries listed in
`third_party/THIRD_PARTY_NOTICES.Devuz.md`); flatpak-builder downloads them
for the offline build. Each keeps its own license, as published with it.
