"""Desktop helpers ported from functions/desktop_functions.py.

The mouse/keyboard tools themselves live in hands.py and eyes.py (kill-switch guarded);
this module adds the pieces that only existed in the old functions/ layer.
"""
import math
import os
import re
import time

import config
from core import desktop as _desktop
from . import tool, hands


@tool(description="Bring a window to the front by part of its title, e.g. 'Notepad' or 'Chrome'.", category="desktop")
def focus_window(app_name: str) -> str:
    hwnd = _desktop.find_window(app_name)
    if not hwnd:
        return f"No visible window with '{app_name}' in its title."
    if _desktop.focus_window(hwnd):
        return f"Focused window: {_desktop.foreground_title()}"
    return f"Found '{app_name}' but Windows would not bring it to the front. Try again."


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
