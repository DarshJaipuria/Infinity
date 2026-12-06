"""Persistent UI settings store for Infinity's Dynamic Dock, Mini-Widgets, and GUI options.

Stores JSON in ``<project_root>/data/ui_settings.json`` so everything stays self-contained
inside the ``ui/`` package without requiring changes to core config files.
"""
from __future__ import annotations

import copy
import json
import os
import shlex
import shutil
import subprocess
import sys
import webbrowser
from typing import Any

_ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_DATA_DIR = os.path.join(_ROOT_DIR, "data")
SETTINGS_PATH = os.path.join(_DATA_DIR, "ui_settings.json")

VALID_EDGES = ("top", "left", "right")
ALL_WIDGET_IDS = ("ask", "media", "automations", "timer", "stopwatch", "weather", "battery", "system", "apps")

DEFAULT_SETTINGS: dict[str, Any] = {
    "dock_enabled": True,
    "dock_edge": "top",
    "dock_offset": 0.85,          # 0.0..1.0 along docked edge (0.85 = Top-Right, clear of browser tabs)
    "bezel_push_only": True,      # Require cursor pushed to screen bezel (<=3px) on idle sleek bar
    "hover_delay_ms": 350,        # Delay before hover opens Mini-HUD (100..1000 ms)
    "auto_hide_on_blur": True,
    "click_through_automation": True,
    "enabled_widgets": list(ALL_WIDGET_IDS),
    "known_widgets": list(ALL_WIDGET_IDS),
    "active_widget_index": 0,
    "weather_city": "",
    "pinned_apps": [
        {"name": "Notepad", "path": "notepad.exe"},
        {"name": "Calculator", "path": "calc.exe"},
    ],
}


def _sanitize(raw: Any) -> dict[str, Any]:
    cfg = copy.deepcopy(DEFAULT_SETTINGS)
    if not isinstance(raw, dict):
        return cfg

    cfg["dock_enabled"] = bool(raw.get("dock_enabled", cfg["dock_enabled"]))

    edge = str(raw.get("dock_edge", cfg["dock_edge"])).strip().lower()
    cfg["dock_edge"] = edge if edge in VALID_EDGES else "top"

    try:
        off = float(raw.get("dock_offset", cfg["dock_offset"]))
    except (TypeError, ValueError):
        off = float(cfg["dock_offset"])
    cfg["dock_offset"] = round(max(0.0, min(1.0, off)), 4)

    cfg["bezel_push_only"] = bool(raw.get("bezel_push_only", cfg["bezel_push_only"]))

    try:
        hd = int(raw.get("hover_delay_ms", cfg["hover_delay_ms"]))
    except (TypeError, ValueError):
        hd = int(cfg["hover_delay_ms"])
    cfg["hover_delay_ms"] = max(100, min(1000, hd))

    cfg["auto_hide_on_blur"] = bool(raw.get("auto_hide_on_blur", cfg["auto_hide_on_blur"]))
    cfg["click_through_automation"] = bool(
        raw.get("click_through_automation", cfg["click_through_automation"])
    )

    cfg["weather_city"] = str(raw.get("weather_city", "")).strip()[:64]

    known_raw = raw.get("known_widgets")
    known = set(w for w in known_raw if isinstance(w, str)) if isinstance(known_raw, list) else set()

    ew = raw.get("enabled_widgets")
    if isinstance(ew, list):
        cleaned = [w for w in ew if isinstance(w, str) and w in ALL_WIDGET_IDS]
        # Auto-enable newly introduced built-in widgets once when upgrading an older settings file
        if known_raw is None:
            for new_w in ("weather",):
                if new_w not in cleaned:
                    cleaned.append(new_w)
            if "media" not in cleaned:
                cleaned.insert(0, "media")
            if "ask" not in cleaned:
                cleaned.insert(0, "ask")
        else:
            for new_w in ALL_WIDGET_IDS:
                if new_w not in known and new_w not in cleaned:
                    if new_w == "ask":
                        cleaned.insert(0, "ask")
                    elif new_w == "media":
                        pos = 1 if ("ask" in cleaned and cleaned[0] == "ask") else 0
                        cleaned.insert(pos, "media")
                    else:
                        cleaned.append(new_w)
        seen: set[str] = set()
        deduped = [w for w in cleaned if not (w in seen or seen.add(w))]
        cfg["enabled_widgets"] = deduped or [ALL_WIDGET_IDS[0]]

    cfg["known_widgets"] = list(ALL_WIDGET_IDS)

    try:
        idx = int(raw.get("active_widget_index", 0))
    except (TypeError, ValueError):
        idx = 0
    cfg["active_widget_index"] = max(0, idx % len(cfg["enabled_widgets"]))

    apps = raw.get("pinned_apps")
    if isinstance(apps, list):
        fixed_apps = []
        for i in range(2):
            default_item = DEFAULT_SETTINGS["pinned_apps"][i]
            item = apps[i] if i < len(apps) and isinstance(apps[i], dict) else default_item
            name = str(item.get("name", "")).strip() or default_item["name"]
            path = str(item.get("path", "")).strip()
            fixed_apps.append({"name": name[:28], "path": path})
        cfg["pinned_apps"] = fixed_apps

    return cfg


def load_settings(path: str = SETTINGS_PATH) -> dict[str, Any]:
    if not os.path.isfile(path):
        return copy.deepcopy(DEFAULT_SETTINGS)
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return _sanitize(data)
    except Exception:
        return copy.deepcopy(DEFAULT_SETTINGS)


def save_settings(cfg: dict[str, Any], path: str = SETTINGS_PATH) -> dict[str, Any]:
    clean = _sanitize(cfg)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(clean, f, indent=2, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception:
        pass
    return clean


def reset_settings(path: str = SETTINGS_PATH) -> dict[str, Any]:
    return save_settings(copy.deepcopy(DEFAULT_SETTINGS), path=path)


def launch_app(raw_path: str) -> tuple[bool, str]:
    """Launch a pinned app path, shortcut (.lnk), Windows command, or URL."""
    target = (raw_path or "").strip()
    if not target:
        return False, "No app path configured"

    if len(target) >= 2 and target[0] == target[-1] and target[0] in ('"', "'"):
        target = target[1:-1].strip()

    if target.lower().startswith(("http://", "https://")):
        try:
            webbrowser.open(target)
            return True, "Opened link"
        except Exception as e:
            return False, str(e)

    expanded = os.path.expandvars(os.path.expanduser(target))

    if os.path.exists(expanded):
        try:
            if sys.platform == "win32":
                os.startfile(expanded)  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", expanded])
            else:
                subprocess.Popen(["xdg-open", expanded])
            return True, "Launched"
        except Exception as e:
            return False, str(e)

    try:
        parts = shlex.split(expanded, posix=(sys.platform != "win32"))
        parts = [p.strip('"').strip("'") for p in parts if p.strip()]
        if not parts:
            return False, "Empty command"
        exe = shutil.which(parts[0]) or parts[0]
        kwargs: dict[str, Any] = {}
        if sys.platform == "win32":
            kwargs["creationflags"] = (
                getattr(subprocess, "DETACHED_PROCESS", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | getattr(subprocess, "CREATE_NO_WINDOW", 0)
            )
            if len(parts) == 1 and not os.path.exists(exe):
                try:
                    os.startfile(parts[0])  # type: ignore[attr-defined]
                    return True, "Launched"
                except Exception:
                    pass
        subprocess.Popen([exe, *parts[1:]], **kwargs)
        return True, "Launched"
    except FileNotFoundError:
        return False, f"Not found: {target}"
    except Exception as e:
        return False, str(e)
