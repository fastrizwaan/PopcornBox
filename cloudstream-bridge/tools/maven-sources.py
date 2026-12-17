#!/usr/bin/env python3
"""Writes maven-sources.json, the flatpak-builder sources for every Maven
artifact the bridge build needs, from a Gradle cache (modules-2/files-2.1).

Each artifact becomes a "file" source with its URL and sha256, put under
maven-repo/ in Maven layout; flatpak-builder downloads it once (cached in
.flatpak-builder/downloads) and checks the hash, and Gradle reads maven-repo/
offline. The URL is the first repository that serves the same file: its
published SHA-1 (or, without one, its bytes) must match the one Gradle used,
whose SHA-1 is the name of its cache folder. Repositories can serve different
files under one name (e.g. Gradle plugin markers on Maven Central).

Usage: maven-sources.py GRADLE_CACHE_FILES_DIR OUTPUT_JSON
"""
import hashlib
import json
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPOS = [
    "https://repo.maven.apache.org/maven2/",
    "https://dl.google.com/dl/android/maven2/",
    "https://plugins.gradle.org/m2/",
    "https://jitpack.io/",
]


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "flatpak-maven-sources"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.read() if resp.status == 200 else None
    except Exception:
        return None


def same_file(url, sha1):
    published = fetch(url + ".sha1")
    if published is not None:
        return published.decode(errors="replace").split()[0].strip().lower() == sha1 if published.strip() else False
    data = fetch(url)
    return data is not None and hashlib.sha1(data).hexdigest() == sha1


def entry(path, root):
    group, module, version, sha1, name = path.relative_to(root).parts
    sha1 = sha1.rjust(40, "0")
    rel = f"{group.replace('.', '/')}/{module}/{version}"
    repos = REPOS[3:] + REPOS[:3] if group.startswith("com.github.") else REPOS
    for repo in repos:
        url = f"{repo}{rel}/{name}"
        if same_file(url, sha1):
            return {
                "type": "file",
                "url": url,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "dest": f"maven-repo/{rel}",
                "dest-filename": name,
            }
    raise SystemExit(f"No repository serves {rel}/{name}")


def main():
    root, out = Path(sys.argv[1]), Path(sys.argv[2])
    files = sorted(p for p in root.glob("*/*/*/*/*") if p.is_file())
    with ThreadPoolExecutor(16) as pool:
        sources = list(pool.map(lambda p: entry(p, root), files))
    out.write_text(json.dumps(sources, indent=4) + "\n")
    print(f"{out}: {len(sources)} artifacts")


main()
