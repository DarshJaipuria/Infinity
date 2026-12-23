"""Desktop & Windows UI Automation (UIA) tools for Infinity.

Provides fast, update-resilient Windows app interaction via UIA (list_windows,
focus_window, inspect_ui, click_ui, type_ui, read_ui_text) plus keyboard shortcut search.
"""
import math
import os
import re
import time

import config
from core import desktop as _desktop
from core import uia_engine as _uia
from . import tool, hands


@tool(description="List all visible open desktop windows (e.g. Chrome, VS Code, Spotify, File Explorer).", category="desktop")
def list_windows() -> str:
    wins = _uia.list_open_windows(include_infinity=False)
    if not wins:
        return "No visible open windows detected."
    lines = [
        f"{i}. {w['title']}" + (" [minimized]" if w.get("minimized") else "")
        for i, w in enumerate(wins[:30], 1)
    ]
    return "Open Windows:\n" + "\n".join(lines)


@tool(description="Bring a window to the front by part of its title, e.g. 'Notepad', 'Chrome', 'VS Code', or 'Spotify'.", category="desktop")
def focus_window(app_name: str) -> str:
    hwnd, title = _uia.resolve_window(app_name)
    if not hwnd:
        hwnd = _desktop.find_window(app_name)
    if not hwnd:
        return f"No visible window with '{app_name}' in its title. Call list_windows() to see open apps."
    if _desktop.focus_window(hwnd):
        return f"Focused window: {_desktop.foreground_title() or title}"
    return f"Found '{title or app_name}' but Windows would not bring it to the front. Try again."


@tool(
    description=(
        "Inspect interactive buttons, tabs, menus, links, and text fields in an open Windows app "
        "(Chrome, VS Code, Spotify, File Explorer, etc.) using fast Windows UI Automation. "
        "Returns [#id] ControlType \"Name\" (x, y) refs you can pass to click_ui or type_ui."
    ),
    category="desktop",
)
def inspect_ui(app_name: str = "", filter_text: str = "", max_items: int = 35) -> str:
    return _uia.inspect_ui(app_name=app_name, filter_text=filter_text, max_items=max_items)


@tool(
    description=(
        "Click a button, tab, link, menu item, or control in an open Windows app by its accessibility "
        "name (e.g. 'Play', 'New Tab', 'Extensions', 'Save') or '#id' from inspect_ui. Works even on "
        "icon-only buttons and survives UI redesigns; falls back to OCR if needed."
    ),
    category="desktop",
)
def click_ui(target: str, app_name: str = "", control_type: str = "", index: int = 1) -> str:
    return _uia.click_ui(target=target, app_name=app_name, control_type=control_type, index=index)


@tool(
    description=(
        "Type text into a search box, address bar, or text input inside an open Windows app by its "
        "accessibility label (e.g. 'Address and search bar', 'Search') or '#id' from inspect_ui."
    ),
    category="desktop",
)
def type_ui(
    target: str,
    text: str,
    app_name: str = "",
    clear_first: bool = True,
    press_enter: bool = False,
) -> str:
    return _uia.type_ui(
        target=target,
        text=text,
        app_name=app_name,
        clear_first=clear_first,
        press_enter=press_enter,
    )


@tool(
    description=(
        "Read visible text and input values directly from an open Windows app using Windows UI Automation. "
        "Much faster and more accurate than screenshot OCR."
    ),
    category="desktop",
)
def read_ui_text(app_name: str = "", max_chars: int = 4000) -> str:
    return _uia.read_ui_text(app_name=app_name, max_chars=max_chars)


def _tokens(text):
    return re.findall(r"\b\w+\b", text.lower())


def _bm25(docs, query, k, k1=1.5, b=0.75):
    """Tiny Okapi BM25 (replaces the langchain + rank-bm25 dependency)."""
    toks = [_tokens(d) for d in docs]
    n = len(docs)
    avg = (sum(len(t) for t in toks) / n) if n else 0
    df = {}
    for t in toks:
        for w in set(t):
            df[w] = df.get(w, 0) + 1
    scored = []
    for i, t in enumerate(toks):
        score = 0.0
        for w in set(_tokens(query)):
            f = t.count(w)
            if f:
                idf = math.log(1 + (n - df[w] + 0.5) / (df[w] + 0.5))
                score += idf * f * (k1 + 1) / (f + k1 * (1 - b + b * len(t) / (avg or 1)))
        if score > 0:
            scored.append((score, i))
    return [docs[i] for _, i in sorted(scored, reverse=True)[:k]]


@tool(description="Look up a keyboard shortcut in the shortcut cheat sheet (data/Shortcuts.md), "
                  "e.g. 'open new browser tab'.", category="desktop")
def search_shortcut(query: str, return_matches: int = 4) -> str:
    path = os.path.join(config.DATA_DIR, "Shortcuts.md")
    if not os.path.isfile(path):
        return f"Shortcut sheet not found: {path}"
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        lines = [ln.strip() for ln in f if ln.strip()]
    hits = _bm25(lines, query, max(1, int(return_matches)))
    if not hits:
        return f"No shortcuts matched '{query}'."
    return "Matched Shortcuts:\n" + "\n".join(f"[Match {i}]:\n{h}" for i, h in enumerate(hits, 1))


# ---- compat adapters for the old coordinate-based tool names (not shown to the model) ----
@tool(description="Left-click at screen coordinates [x, y].", category="desktop", hidden=True, aliases=("left_click",))
def l_click(coordinates: list[int], reason: str = "", wait: int = 0) -> str:
    out = hands.click(int(coordinates[0]), int(coordinates[1]))
    time.sleep(min(max(int(wait), 0), 10))
    return out


@tool(description="Right-click at screen coordinates [x, y].", category="desktop", hidden=True, aliases=("r_click",))
def right_click_xy(coordinates: list[int], reason: str = "", wait: int = 0) -> str:
    out = hands.right_click(int(coordinates[0]), int(coordinates[1]))
    time.sleep(min(max(int(wait), 0), 10))
    return out


@tool(description="Press a keyboard shortcut given as a list of keys, optionally after focusing an app.",
      category="desktop", hidden=True)
def press_keyboard_buttons(shortcut: list[str], app_name: str = "", reason: str = "", wait: int = 0) -> str:
    if app_name:
        focus_window(app_name)
    out = hands.hotkey("+".join(str(k) for k in shortcut))
    time.sleep(min(max(int(wait), 0), 10))
    return out
