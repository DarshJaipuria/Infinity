"""Windows UI Automation (UIA) Engine for Infinity.

Uses ``pywinauto`` (``backend="uia"``) to inspect live control trees, click exact
buttons/tabs/menu items (even icon-only controls), type into input boxes, and read
text directly from already-logged-in Windows apps (Chrome, Edge, VS Code, Spotify,
File Explorer, Notepad, etc.) in milliseconds—without pixel-guessing or spinning up
a separate browser.

Key safeguards:
  * Thread-safe COM initialization for Infinity's background worker thread.
  * Strict breadth-first traversal bounds (max depth, max nodes, hard timeout) so
    massive Chromium/Electron trees (Chrome, VS Code, Spotify) stay fast and never freeze.
  * Automatically skips Infinity's own Glass GUI / Dock windows when inspecting the
    active desktop app.
  * Automatic fallback to OCR (``core.screen``) for games or custom-drawn canvases.
"""
from __future__ import annotations

from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
import ctypes
from ctypes import wintypes
import re
import sys
import time
from typing import Any, Optional

from core import safety

try:
    from core import desktop as _desktop
except Exception:
    _desktop = None

_INTERACTIVE_TYPES = {
    "Button",
    "Edit",
    "Document",
    "MenuItem",
    "TabItem",
    "Hyperlink",
    "ListItem",
    "TreeItem",
    "CheckBox",
    "RadioButton",
    "ComboBox",
    "Slider",
    "SplitButton",
    "DataItem",
    "Menu",
    "Spinner",
}

_TEXT_TYPES = {
    "Text",
    "Edit",
    "Document",
    "Button",
    "Hyperlink",
    "ListItem",
    "TreeItem",
    "TabItem",
    "MenuItem",
    "DataItem",
    "HeaderItem",
    "StatusBar",
}

_INPUT_TYPES = {"Edit", "Document", "ComboBox", "Spinner"}

_IGNORE_WINDOW_TITLES = {
    "infinity",
    "infinity dock",
    "program manager",
    "windows input experience",
    "msctfime ui",
    "default ime",
}

_LAST_REFS: dict[int, "UIElementInfo"] = {}
_LAST_HWND: Optional[int] = None


@dataclass
class UIElementInfo:
    ref: int
    control_type: str
    name: str
    automation_id: str
    value: str
    rect: tuple[int, int, int, int]
    cx: int
    cy: int
    wrapper: Any = None


def uia_available() -> tuple[bool, str]:
    """Return (available, reason) for Windows UIA backend."""
    if sys.platform != "win32":
        return False, "Windows UI Automation is only available on Windows."
    try:
        import pywinauto  # noqa: F401
        return True, ""
    except Exception as e:
        return False, f"pywinauto not installed ({e}). Install with: python -m pip install pywinauto"


@contextmanager
def _com_scope():
    """Safely initialize COM on Infinity's worker thread for UIA calls."""
    inited = False
    comtypes_mod = None
    if sys.platform == "win32":
        try:
            import comtypes
            comtypes_mod = comtypes
            try:
                comtypes.CoInitialize()
                inited = True
            except OSError:
                inited = False
        except Exception:
            pass
    try:
        yield
    finally:
        if inited and comtypes_mod is not None:
            try:
                comtypes_mod.CoUninitialize()
            except Exception:
                pass


def list_open_windows(include_infinity: bool = False) -> list[dict[str, Any]]:
    """Return visible top-level Windows windows in Z-order (topmost first)."""
    if sys.platform != "win32":
        return []
    user32 = ctypes.windll.user32
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    results: list[dict[str, Any]] = []

    def _cb(hwnd, _lparam):
        try:
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0 or length > 512:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value.strip()
            if not title:
                return True
            t_low = title.lower()
            if not include_infinity and t_low in _IGNORE_WINDOW_TITLES:
                return True
            if not include_infinity and (t_low == "infinity" or t_low.startswith("infinity dock")):
                return True
            rect = wintypes.RECT()
            if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                w = rect.right - rect.left
                h = rect.bottom - rect.top
                if w < 40 or h < 30:
                    return True
            results.append({
                "hwnd": int(hwnd),
                "title": title,
                "minimized": bool(user32.IsIconic(hwnd)),
            })
        except Exception:
            pass
        return True

    try:
        user32.EnumWindows(WNDENUMPROC(_cb), 0)
    except Exception:
        pass
    return results


def resolve_window(app_name: str = "") -> tuple[Optional[int], str]:
    """Find target window (hwnd, title).

    If ``app_name`` is empty, selects the foreground window—automatically skipping
    Infinity's own GUI/Dock so inspecting the desktop targets the user's actual app.
    """
    if sys.platform != "win32":
        return None, ""

    query = (app_name or "").strip().lower()
    want_infinity = "infinity" in query
    wins = list_open_windows(include_infinity=want_infinity)

    if query:
        exact = [w for w in wins if w["title"].lower() == query]
        if exact:
            return exact[0]["hwnd"], exact[0]["title"]
        sub = [w for w in wins if query in w["title"].lower()]
        if sub:
            non_min = [w for w in sub if not w["minimized"]]
            pick = non_min[0] if non_min else sub[0]
            return pick["hwnd"], pick["title"]
        aliases = {
            "vs code": "visual studio code",
            "vscode": "visual studio code",
            "file explorer": "file explorer",
            "edge": "microsoft edge",
            "chrome": "google chrome",
        }
        mapped = aliases.get(query, "")
        if mapped:
            sub2 = [w for w in wins if mapped in w["title"].lower()]
            if sub2:
                return sub2[0]["hwnd"], sub2[0]["title"]
        return None, ""

    try:
        fg = int(ctypes.windll.user32.GetForegroundWindow())
        for w in wins:
            if w["hwnd"] == fg:
                return w["hwnd"], w["title"]
    except Exception:
        pass

    for w in wins:
        if not w["minimized"]:
            return w["hwnd"], w["title"]
    if wins:
        return wins[0]["hwnd"], wins[0]["title"]
    return None, ""


def _safe_elem_meta(wrapper: Any) -> Optional[tuple[str, str, str, str, tuple[int, int, int, int]]]:
    """Safely extract (control_type, name, automation_id, value, rect) from a UIA wrapper."""
    try:
        ei = wrapper.element_info
        ctype = str(getattr(ei, "control_type", "") or "").strip()
        name = str(getattr(ei, "name", "") or "").strip()
        aid = str(getattr(ei, "automation_id", "") or "").strip()
        r = ei.rectangle
        rect = (int(r.left), int(r.top), int(r.right), int(r.bottom))
        if rect[2] - rect[0] <= 0 or rect[3] - rect[1] <= 0:
            return None
        val = ""
        if ctype in ("Edit", "ComboBox", "Document", "Spinner"):
            try:
                if hasattr(wrapper, "get_value"):
                    val = str(wrapper.get_value() or "").strip()
            except Exception:
                val = ""
        return ctype, name, aid, val, rect
    except Exception:
        return None


def _connect_window(hwnd: int):
    from pywinauto import Desktop

    return Desktop(backend="uia").window(handle=hwnd).wrapper_object()


def _collect_elements(
    hwnd: int,
    *,
    allowed_types: set[str],
    max_items: int = 40,
    max_depth: int = 7,
    max_nodes: int = 450,
    timeout_sec: float = 3.0,
    filter_text: str = "",
) -> list[UIElementInfo]:
    """Fast breadth-first bounded UIA tree scan."""
    root = _connect_window(hwnd)
    deadline = time.monotonic() + timeout_sec
    q: deque[tuple[Any, int]] = deque([(root, 0)])
    visited = 0
    filt = (filter_text or "").strip().lower()
    out: list[UIElementInfo] = []
    seen_sig: set[tuple[str, str, int, int]] = set()

    while q and visited < max_nodes and len(out) < max_items:
        if safety.killed() or time.monotonic() > deadline:
            break
        node, depth = q.popleft()
        visited += 1

        if depth > 0:
            meta = _safe_elem_meta(node)
            if meta is not None:
                ctype, name, aid, val, rect = meta
                if ctype in allowed_types and (name or val or aid):
                    if not filt or filt in name.lower() or filt in aid.lower() or filt in ctype.lower() or filt in val.lower():
                        cx = (rect[0] + rect[2]) // 2
                        cy = (rect[1] + rect[3]) // 2
                        sig = (ctype, name[:60], cx // 4, cy // 4)
                        if sig not in seen_sig:
                            seen_sig.add(sig)
                            out.append(UIElementInfo(
                                ref=len(out) + 1,
                                control_type=ctype,
                                name=name[:120],
                                automation_id=aid[:60],
                                value=val[:120],
                                rect=rect,
                                cx=cx,
                                cy=cy,
                                wrapper=node,
                            ))

        if depth < max_depth:
            try:
                children = node.children()
            except Exception:
                children = []
            for ch in children[:80]:
                q.append((ch, depth + 1))

    return out


def score_match(query: str, elem: UIElementInfo, control_type: str = "") -> float:
    """Score how well a UIElementInfo matches a natural-language target query."""
    q = (query or "").strip().lower()
    if not q:
        return 0.0

    name = (elem.name or "").strip().lower()
    aid = (elem.automation_id or "").strip().lower()
    ctype = (elem.control_type or "").strip().lower()
    want_type = (control_type or "").strip().lower()

    score = 0.0
    if name == q:
        score = 100.0
    elif name.startswith(q):
        score = 88.0
    elif re.search(rf"\b{re.escape(q)}\b", name):
        score = 80.0
    elif q in name:
        score = 70.0
    elif aid and (aid == q or q in aid):
        score = 62.0
    else:
        q_toks = set(re.findall(r"[a-z0-9]+", q))
        n_toks = set(re.findall(r"[a-z0-9]+", f"{name} {aid}"))
        if q_toks and n_toks:
            overlap = len(q_toks & n_toks) / len(q_toks)
            if overlap >= 0.5:
                score = 35.0 + 30.0 * overlap

    if score <= 0:
        return 0.0

    if want_type:
        if ctype == want_type or want_type in ctype:
            score += 18.0
        else:
            score -= 20.0
    elif elem.control_type in ("Button", "MenuItem", "TabItem", "Hyperlink", "Edit"):
        score += 4.0

    return max(0.0, score)


def inspect_ui(
    app_name: str = "",
    filter_text: str = "",
    max_items: int = 35,
) -> str:
    """Inspect interactive UI elements of the active or named Windows app via UIA."""
    global _LAST_REFS, _LAST_HWND

    ok, why = uia_available()
    if not ok:
        return f"Error: {why}"

    hwnd, title = resolve_window(app_name)
    if not hwnd:
        return (
            f"No matching open window found for '{app_name}'."
            if app_name else "No open user window found."
        )

    cap = max(5, min(80, int(max_items)))
    with _com_scope():
        elems = _collect_elements(
            hwnd,
            allowed_types=_INTERACTIVE_TYPES,
            max_items=cap,
            max_depth=7,
            max_nodes=480,
            timeout_sec=3.0,
            filter_text=filter_text,
        )

    _LAST_HWND = hwnd
    _LAST_REFS = {e.ref: e for e in elems}

    if not elems:
        return (
            f"Window '{title}' exposed 0 matching UIA controls"
            + (f" for filter '{filter_text}'" if filter_text else "")
            + ". (It may be a custom canvas/game — try read_screen_text or describe_screen.)"
        )

    lines = [f"Window: {title} ({len(elems)} controls via Windows UIA)"]
    for e in elems:
        label = e.name or e.automation_id or "(unnamed)"
        val_part = f' value="{e.value[:40]}"' if e.value and e.value != label else ""
        lines.append(f"  [#{e.ref}] {e.control_type} \"{label}\"{val_part} ({e.cx}, {e.cy})")
    return "\n".join(lines)


def _find_best_element(
    target: str,
    app_name: str = "",
    control_type: str = "",
    index: int = 1,
    allowed_types: Optional[set[str]] = None,
) -> tuple[Optional[UIElementInfo], Optional[int], str]:
    """Resolve a target by ``#ref`` from last inspect_ui OR live UIA search."""
    hwnd, title = resolve_window(app_name)
    if not hwnd:
        return None, None, f"No matching open window found for '{app_name}'." if app_name else "No open user window found."

    raw = (target or "").strip()

    m_ref = re.fullmatch(r"#?(\d+)", raw)
    if m_ref and _LAST_HWND == hwnd:
        ref_id = int(m_ref.group(1))
        cached = _LAST_REFS.get(ref_id)
        if cached is not None:
            return cached, hwnd, title

    types = allowed_types or _INTERACTIVE_TYPES
    elems = _collect_elements(
        hwnd,
        allowed_types=types,
        max_items=80,
        max_depth=8,
        max_nodes=550,
        timeout_sec=3.5,
    )

    scored = []
    for e in elems:
        sc = score_match(raw, e, control_type=control_type)
        if sc > 0:
            scored.append((sc, e))
    scored.sort(key=lambda pair: pair[0], reverse=True)

    if not scored:
        return None, hwnd, title

    idx = max(1, int(index)) - 1
    if idx >= len(scored):
        idx = len(scored) - 1
    return scored[idx][1], hwnd, title


def _fallback_ocr_click(target: str, index: int = 1) -> Optional[str]:
    """Automatic fallback to screen OCR when a window doesn't expose UIA controls."""
    try:
        from core import screen
        from tools.hands import click as hands_click

        _, path = screen.capture()
        matches = screen.find_text(target, path)
        if not matches:
            return None
        idx = max(1, int(index)) - 1
        if idx >= len(matches):
            return None
        m = matches[idx]
        hands_click(m["x"], m["y"])
        return f"Clicked '{m['line']}' at ({m['x']}, {m['y']}) [OCR fallback]"
    except Exception:
        return None


def click_ui(
    target: str,
    app_name: str = "",
    control_type: str = "",
    index: int = 1,
    fallback_ocr: bool = True,
) -> str:
    """Click a UI element in the active or named app using Windows UIA (with OCR fallback)."""
    raw = (target or "").strip()
    if not raw:
        return "Error: target element name or #ref is required."
    if raw.lower().startswith("send"):
        return "Blocked: Infinity never clicks Send. The user sends emails themselves."

    ok, why = uia_available()
    if not ok:
        if fallback_ocr:
            fb = _fallback_ocr_click(raw, index=index)
            if fb:
                return fb
        return f"Error: {why}"

    with _com_scope():
        elem, hwnd, title = _find_best_element(
            raw, app_name=app_name, control_type=control_type, index=index
        )
        if elem is None:
            if fallback_ocr:
                if hwnd and _desktop:
                    try:
                        _desktop.focus_window(hwnd)
                    except Exception:
                        pass
                fb = _fallback_ocr_click(raw, index=index)
                if fb:
                    return fb
            return (
                f"Not found via UIA: '{raw}' in '{title}'. "
                "Call inspect_ui() to see available control names, or describe_screen()."
            )

        if elem.name.strip().lower().startswith("send"):
            return "Blocked: Infinity never clicks Send. The user sends emails themselves."

        if hwnd and _desktop:
            try:
                _desktop.focus_window(hwnd)
            except Exception:
                pass

        w = elem.wrapper
        invoked_via = ""
        if w is not None:
            for method_name in ("invoke", "toggle", "select"):
                if hasattr(w, method_name):
                    try:
                        getattr(w, method_name)()
                        invoked_via = f"UIA {method_name}"
                        break
                    except Exception:
                        pass

        if not invoked_via:
            try:
                from tools.hands import click as hands_click
                hands_click(elem.cx, elem.cy)
                invoked_via = f"UIA coords ({elem.cx}, {elem.cy})"
            except Exception as e:
                return f"Error clicking '{elem.name or raw}': {e}"

        label = elem.name or elem.automation_id or raw
        return f"Clicked {elem.control_type} '{label}' in '{title}' [{invoked_via}]"


def type_ui(
    target: str,
    text: str,
    app_name: str = "",
    clear_first: bool = True,
    press_enter: bool = False,
) -> str:
    """Focus a UIA input/search/edit control by label (or #ref) and type text into it."""
    raw = (target or "").strip()
    if not raw:
        return "Error: target input field name or #ref is required."

    ok, why = uia_available()
    if not ok:
        return f"Error: {why}"

    with _com_scope():
        elem, hwnd, title = _find_best_element(
            raw,
            app_name=app_name,
            control_type="",
            index=1,
            allowed_types=_INPUT_TYPES | {"Button", "ComboBox", "ListItem"},
        )
        if elem is None:
            return f"Input control '{raw}' not found via UIA in '{title}'. Call inspect_ui() to check its label."

        if hwnd and _desktop:
            try:
                _desktop.focus_window(hwnd)
            except Exception:
                pass

        try:
            if elem.wrapper is not None and hasattr(elem.wrapper, "set_focus"):
                elem.wrapper.set_focus()
        except Exception:
            pass

        try:
            from tools.hands import click as hands_click
            hands_click(elem.cx, elem.cy)
            time.sleep(0.12)
        except Exception:
            pass

        if clear_first and _desktop is not None:
            try:
                _desktop.hotkey(_desktop.VK_CONTROL, _desktop.VK_A)
                time.sleep(0.05)
                _desktop.press(_desktop.VK_DELETE)
                time.sleep(0.05)
            except Exception:
                pass

        typed = False
        if _desktop is not None:
            try:
                _desktop.type_text(str(text), delay=0.01)
                typed = True
            except Exception:
                typed = False

        if not typed:
            try:
                from tools.hands import type_text as hands_type
                hands_type(str(text))
                typed = True
            except Exception as e:
                return f"Error typing into '{elem.name or raw}': {e}"

        if press_enter and _desktop is not None:
            time.sleep(0.08)
            _desktop.press(_desktop.VK_RETURN)

        label = elem.name or elem.automation_id or raw
        suffix = " and pressed Enter" if press_enter else ""
        return f"Typed into {elem.control_type} '{label}' in '{title}'{suffix}."


def read_ui_text(app_name: str = "", max_chars: int = 4000) -> str:
    """Read visible text directly from a window's Windows UIA tree (faster & cleaner than OCR)."""
    ok, why = uia_available()
    if not ok:
        return f"Error: {why}"

    hwnd, title = resolve_window(app_name)
    if not hwnd:
        return (
            f"No matching open window found for '{app_name}'."
            if app_name else "No open user window found."
        )

    with _com_scope():
        elems = _collect_elements(
            hwnd,
            allowed_types=_TEXT_TYPES,
            max_items=120,
            max_depth=8,
            max_nodes=600,
            timeout_sec=3.5,
        )

    if not elems:
        return f"No readable UIA text found in '{title}'. Try read_screen_text() for OCR."

    seen_lines: set[str] = set()
    lines: list[str] = [f"Window: {title}"]
    total = len(lines[0])
    limit = max(300, min(12000, int(max_chars)))

    for e in elems:
        parts = []
        if e.name:
            parts.append(e.name)
        if e.value and e.value != e.name:
            parts.append(e.value)
        line = " — ".join(parts).strip()
        if not line or line in seen_lines:
            continue
        seen_lines.add(line)
        if total + len(line) + 1 > limit:
            lines.append("... (truncated)")
            break
        lines.append(line)
        total += len(line) + 1

    return "\n".join(lines)
