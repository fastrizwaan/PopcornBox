#!/usr/bin/env python3
"""
Isolated Subprocess Runner for PopcornBox Custom Plugins.

Executes user-supplied Python scrapers out of the GTK process, so crashes,
segfaults, sys.exit(), hangs and memory corruption cannot take the app down.
Inside the Flatpak the app starts this runner with `flatpak-spawn --sandbox`:
it then has network access but sees none of the user's files, not even the
app's own data. The plugin's source therefore arrives on stdin with the
request ("code" + "filename"); "file_path" is still read when no code is sent.

Request (JSON on stdin):
    {"action": "inspect" | "get_streams" | "get_catalog_items" | "get_item_ids"
               | "get_item_meta",
     "code": "<plugin source>", "filename": "example.py",   # or "file_path"
     "class_name": "Scraper", "kwargs": {...}, "deadline": 25}
Reply (JSON on stdout): the action's result, or {"error": ..., "success": false}.
"""

import sys
import os
import json
import inspect
import threading
import types
from pathlib import Path

# The JSON reply goes to the real stdout; anything a plugin prints goes to
# stderr so it cannot corrupt the reply.
_REPLY_STREAM = sys.stdout
if __name__ == "__main__":
    sys.stdout = sys.stderr

# Add runner directory to sys.path and initialize DoH (secure DNS)
runner_dir = str(Path(__file__).resolve().parent)
if __name__ == "__main__":
    if runner_dir not in sys.path:
        sys.path.insert(0, runner_dir)

    try:
        import doh
        doh.enable_global_doh()
    except Exception:
        pass

if "popcornbox" not in sys.modules:
    try:
        import popcornbox
    except ImportError:
        pkg = types.ModuleType("popcornbox")
        pkg.__path__ = [runner_dir]
        sys.modules["popcornbox"] = pkg


CAPABILITIES = ("stream", "catalog")
# Class attributes the app reads from a plugin besides the documented ones are
# passed along too, as long as they are plain JSON data.
_META_SKIP = {"get_streams", "get_catalog_items", "get_item_ids", "get_item_meta"}


def _start_watchdog(deadline):
    """End this process when the request runs past its deadline.

    The parent cannot always kill a sandboxed runner (flatpak-spawn does not
    pass signals on to the sandbox), so the runner limits itself."""
    try:
        seconds = float(deadline)
    except (TypeError, ValueError):
        return
    if seconds <= 0:
        return
    timer = threading.Timer(seconds, lambda: os._exit(124))
    timer.daemon = True
    timer.start()
    try:
        import resource
        cpu = int(seconds) + 5
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 1))
    except Exception:
        pass


def _load_module(file_path: str = None, code: str = None, filename: str = None):
    """Load a plugin module from its source text (or from file_path)."""
    if code is None:
        path = Path(file_path or "").resolve()
        if not path.is_file():
            raise FileNotFoundError(f"Plugin file not found: {file_path}")
        code = path.read_text(encoding="utf-8")
        filename = filename or path.name
    filename = os.path.basename(filename or "plugin.py")
    stem = Path(filename).stem

    module_name = f"popcornbox_isolated_plugin_{stem}"
    module = types.ModuleType(module_name)
    module.__file__ = filename
    sys.modules[module_name] = module
    exec(compile(code, filename, "exec"), module.__dict__)
    return module


def _find_scraper_classes(module, target_class_name: str = None):
    """Locate scraper classes within the loaded module."""
    candidates = []
    for attr_name in dir(module):
        attr = getattr(module, attr_name)
        if not inspect.isclass(attr) or attr_name == "BaseCustomScraper":
            continue
        if target_class_name and attr_name == target_class_name:
            return [attr]
        if target_class_name:
            continue
        # Match standard custom plugin criteria
        if (
            hasattr(attr, "get_streams")
            or getattr(attr, "is_scraper", False)
            or attr_name == "Scraper"
        ):
            candidates.append(attr)
    return candidates


def _defines(cls, method: str) -> bool:
    """Whether cls has the method from a class other than BaseCustomScraper."""
    for klass in cls.__mro__:
        if method in vars(klass):
            return klass.__name__ != "BaseCustomScraper" and callable(vars(klass)[method])
    return False


def _capabilities(cls, instance) -> list:
    declared = getattr(instance, "capabilities", None)
    if isinstance(declared, str):
        declared = [declared]
    if isinstance(declared, (list, tuple, set)):
        wanted = {str(c).strip().lower() for c in declared}
        return [c for c in CAPABILITIES if c in wanted]
    caps = []
    if _defines(cls, "get_streams"):
        caps.append("stream")
    sections = getattr(instance, "catalog_sections", None)
    if sections and isinstance(sections, (list, tuple)) and callable(getattr(instance, "get_catalog_items", None)):
        caps.append("catalog")
    return caps


def _json_attrs(instance) -> dict:
    """Public, JSON-serializable data attributes of a plugin instance."""
    out = {}
    for name in dir(instance):
        if name.startswith("_") or name in _META_SKIP:
            continue
        try:
            value = getattr(instance, name)
        except Exception:
            continue
        if callable(value):
            continue
        try:
            json.dumps(value)
        except (TypeError, ValueError):
            continue
        out[name] = value
    return out


def inspect_plugin(module, filename: str) -> list[dict]:
    """Return metadata for every scraper class in a loaded plugin module."""
    stem = Path(filename or "plugin.py").stem
    results = []
    for cls in _find_scraper_classes(module):
        try:
            instance = cls()
            attrs = _json_attrs(instance)
            results.append({
                **attrs,
                "class_name": cls.__name__,
                "id": str(getattr(instance, "id", None) or f"custom.{stem}"),
                "name": getattr(instance, "name", None) or stem.replace("_", " ").title(),
                "version": str(getattr(instance, "version", None) or "1.0.0"),
                "description": getattr(instance, "description", "") or "",
                "author": getattr(instance, "author", "") or "",
                "media_types": list(getattr(instance, "media_types", None) or ["movie", "series"]),
                "catalog_sections": list(getattr(instance, "catalog_sections", None) or []),
                "capabilities": _capabilities(cls, instance),
                "methods": [m for m in ("get_streams", "get_catalog_items", "get_item_ids", "get_item_meta")
                            if callable(getattr(instance, m, None))],
            })
        except Exception as e:
            sys.stderr.write(f"Error instantiating {cls.__name__} in {filename}: {e}\n")
    return results


def _call(method, kwargs: dict, first_key: str):
    """Call a plugin method with the keyword arguments it accepts."""
    params = inspect.signature(method).parameters
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return method(**kwargs)
    bound = {k: v for k, v in kwargs.items() if k in params}
    if not bound and len(params) >= 1:
        return method(kwargs.get(first_key))
    return method(**bound)


def _instance(module, class_name: str):
    classes = _find_scraper_classes(module, class_name)
    if not classes:
        raise ValueError("No scraper class found in plugin")
    return classes[0]()


def run_get_streams(module, class_name: str, kwargs: dict) -> list[dict]:
    instance = _instance(module, class_name)
    if not hasattr(instance, "get_streams"):
        raise AttributeError(f"{type(instance).__name__} has no get_streams method")
    return _call(instance.get_streams, kwargs, "imdb_id") or []


def run_get_catalog_items(module, class_name: str, kwargs: dict) -> list[dict]:
    instance = _instance(module, class_name)
    if not hasattr(instance, "get_catalog_items"):
        return []
    return _call(instance.get_catalog_items, kwargs, "catalog_id") or []


def run_get_item_ids(module, class_name: str, kwargs: dict):
    instance = _instance(module, class_name)
    if not callable(getattr(instance, "get_item_ids", None)):
        return None
    return instance.get_item_ids(kwargs.get("item_id"))


def run_get_item_meta(module, class_name: str, kwargs: dict):
    instance = _instance(module, class_name)
    if not callable(getattr(instance, "get_item_meta", None)):
        return None
    return instance.get_item_meta(kwargs.get("item_id"))


def _reply(data, code: int):
    try:
        text = json.dumps(data, default=str)
    except (TypeError, ValueError) as e:
        text, code = json.dumps({"error": f"Plugin returned data that is not JSON: {e}", "success": False}), 1
    _REPLY_STREAM.write(text)
    _REPLY_STREAM.flush()
    sys.stderr.flush()
    # os._exit: plugin threads left running must not keep the process alive.
    os._exit(code)


def run_action(payload: dict):
    """The result of one request. ValueError for one that makes no sense."""
    action = payload.get("action")
    file_path = payload.get("file_path")
    code = payload.get("code")
    filename = payload.get("filename") or (os.path.basename(file_path) if file_path else None)
    class_name = payload.get("class_name")
    kwargs = payload.get("kwargs", {}) or {}
    if code is None and not file_path:
        raise ValueError("missing 'code' or 'file_path'")
    module = _load_module(file_path, code, filename)
    if action == "inspect":
        return inspect_plugin(module, filename)
    if action == "get_streams":
        return run_get_streams(module, class_name, kwargs)
    if action == "get_catalog_items":
        return run_get_catalog_items(module, class_name, kwargs)
    if action == "get_item_ids":
        return run_get_item_ids(module, class_name, kwargs)
    if action == "get_item_meta":
        return run_get_item_meta(module, class_name, kwargs)
    raise ValueError(f"Unknown action: {action}")


def main():
    try:
        raw_input = sys.stdin.read()
        if not raw_input.strip():
            sys.stderr.write("Empty JSON payload on stdin\n")
            _reply({"error": "empty request", "success": False}, 1)

        payload = json.loads(raw_input)
        _start_watchdog(payload.get("deadline"))
        data = run_action(payload)
        _reply(data, 0)

    except BaseException as e:  # SystemExit from a plugin included
        sys.stderr.write(f"Runner execution failed: {e!r}\n")
        _reply({"error": str(e) or repr(e), "success": False}, 1)


if __name__ == "__main__":
    main()
