"""Safe PowerShell & Windows OS Control tools for Infinity.

All commands pass through ``core/safety.py``'s 3-tier safety gate:
  * Tier 1 (Read-only / safe): auto-runs immediately (e.g. Get-Process, git status, clipboard, snap_window)
  * Tier 2 (Mutating / destructive): renders an inline Approve / Deny preview card in chat
  * Tier 3 (Hard-blocked): sensitive Windows paths, critical processes, disk wipes, RCE rejected immediately
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from typing import Any, Optional

import config
from core import safety
from core import uia_engine as _uia
from . import control, tool

try:
    from core import desktop as _desktop
except Exception:
    _desktop = None

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)


def _run_interruptible(
    argv: list[str],
    *,
    cwd: Optional[str] = None,
    timeout: int = 30,
    max_chars: int = 6000,
) -> tuple[int, str, str, bool]:
    """Run a subprocess with no console flash while polling Infinity's kill-switch."""
    kwargs: dict[str, Any] = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if cwd:
        kwargs["cwd"] = cwd
    if sys.platform == "win32":
        kwargs["creationflags"] = _CREATE_NO_WINDOW

    proc = subprocess.Popen(argv, **kwargs)
    deadline = time.monotonic() + max(3, min(120, int(timeout)))

    aborted = False
    while proc.poll() is None:
        if safety.killed():
            aborted = True
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            break
        if time.monotonic() > deadline:
            try:
                proc.kill()
            except Exception:
                pass
            return -1, "", f"Command timed out after {timeout}s.", False
        time.sleep(0.08)

    try:
        out, err = proc.communicate(timeout=2.0)
    except Exception:
        out, err = "", ""

    out = (out or "").strip()
    err = (err or "").strip()
    if len(out) > max_chars:
        out = out[:max_chars] + f"\n... (truncated, {len(out)} total chars)"
    if len(err) > max_chars // 2:
        err = err[: max_chars // 2] + "\n... (stderr truncated)"
    return proc.returncode if proc.returncode is not None else -1, out, err, aborted


def _resolve_cwd(raw_cwd: str) -> tuple[Optional[str], Optional[str]]:
    if not (raw_cwd or "").strip():
        return config.BASE_DIR, None
    p = os.path.abspath(os.path.expandvars(os.path.expanduser(raw_cwd.strip())))
    if not os.path.isdir(p):
        return None, f"Error: working directory not found: {p}"
    return p, None


# ----------------------------------------------------------------- 1. Safe PowerShell
@tool(
    description=(
        "Run a Windows PowerShell command protected by Infinity's 3-tier safety gate. "
        "Read-only commands (Get-Process, Get-ChildItem, ipconfig, systeminfo, etc.) auto-run; "
        "mutating commands show an inline Approve/Deny preview card; dangerous system commands are hard-blocked."
    ),
    category="os_control",
)
def run_powershell(command: str, cwd: str = "", timeout: int = 30) -> str:
    work_dir, err = _resolve_cwd(cwd)
    if err:
        return err

    decision = safety.classify_powershell(command, work_dir or "")
    if decision.tier == safety.TIER_BLOCK:
        return f"Blocked by safety policy: {decision.reason}"

    if decision.tier == safety.TIER_APPROVE:
        approved = control.confirm_action(decision.to_approval_payload())
        if not approved:
            return "Cancelled: user denied the PowerShell command."

    if sys.platform != "win32":
        return "Error: run_powershell requires Windows."

    ps_exe = shutil.which("pwsh") or shutil.which("powershell.exe") or "powershell.exe"
    wrapped = "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); " + command
    code, out, err_out, aborted = _run_interruptible(
        [ps_exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", wrapped],
        cwd=work_dir,
        timeout=timeout,
    )
    if aborted:
        return "Stopped: PowerShell command was aborted by kill-switch."

    parts = []
    if out:
        parts.append(out)
    if err_out:
        parts.append(f"[stderr]\n{err_out}")
    if not parts:
        parts.append("(no output)")
    header = f"[exit {code}]" if code != 0 else ""
    return (f"{header}\n" if header else "") + "\n".join(parts)


# ----------------------------------------------------------------- 2. Safe Git Control
@tool(
    description=(
        "Run a Git command (e.g. 'status', 'log -n 5 --oneline', 'diff', 'branch', 'add .', 'commit -m \"msg\"', 'push'). "
        "Read-only Git commands auto-run; mutating commands show an inline Approve/Deny card; force-pushing main is hard-blocked."
    ),
    category="os_control",
)
def git_command(args: str, repo_path: str = "") -> str:
    work_dir, err = _resolve_cwd(repo_path)
    if err:
        return err

    raw = (args or "").strip()
    if raw.lower().startswith("git "):
        raw = raw[4:].strip()
    if not raw:
        return "Error: provide git arguments, e.g. 'status' or 'log -n 5 --oneline'."

    try:
        argv = shlex.split(raw, posix=(sys.platform != "win32"))
        argv = [a.strip('"').strip("'") if len(a) >= 2 and a[0] == a[-1] and a[0] in ('"', "'") else a for a in argv]
    except ValueError as e:
        return f"Error parsing git arguments: {e}"

    decision = safety.classify_git(argv, work_dir or "")
    if decision.tier == safety.TIER_BLOCK:
        return f"Blocked by safety policy: {decision.reason}"

    if decision.tier == safety.TIER_APPROVE:
        approved = control.confirm_action(decision.to_approval_payload())
        if not approved:
            return f"Cancelled: user denied 'git {' '.join(argv)}'."

    git_exe = shutil.which("git") or "git"
    try:
        code, out, err_out, aborted = _run_interruptible(
            [git_exe, *argv],
            cwd=work_dir,
            timeout=30,
        )
    except FileNotFoundError:
        return "Error: git is not installed or not on PATH."

    if aborted:
        return "Stopped: git command was aborted by kill-switch."

    parts = []
    if out:
        parts.append(out)
    if err_out:
        parts.append(err_out)
    if not parts:
        return f"git {argv[0]} completed (exit {code})."
    prefix = f"[git exit {code}]\n" if code != 0 else ""
    return prefix + "\n".join(parts)


# ----------------------------------------------------------------- 3. Windows Clipboard
_CF_UNICODETEXT = 13
_GMEM_MOVEABLE = 0x0002


def _win_get_clipboard() -> Optional[str]:
    if sys.platform != "win32":
        return None
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE
    kernel32.GlobalLock.argtypes = [wintypes.HANDLE]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HANDLE]

    for _ in range(5):
        if user32.OpenClipboard(None):
            try:
                if not user32.IsClipboardFormatAvailable(_CF_UNICODETEXT):
                    return ""
                handle = user32.GetClipboardData(_CF_UNICODETEXT)
                if not handle:
                    return ""
                ptr = kernel32.GlobalLock(handle)
                if not ptr:
                    return ""
                try:
                    return ctypes.wstring_at(ptr)
                finally:
                    kernel32.GlobalUnlock(handle)
            finally:
                user32.CloseClipboard()
        time.sleep(0.03)
    return None


def _win_set_clipboard(text: str) -> bool:
    if sys.platform != "win32":
        return False
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HANDLE
    kernel32.GlobalLock.argtypes = [wintypes.HANDLE]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HANDLE]

    data = (text + "\0").encode("utf-16-le")
    for _ in range(5):
        if user32.OpenClipboard(None):
            try:
                user32.EmptyClipboard()
                hmem = kernel32.GlobalAlloc(_GMEM_MOVEABLE, len(data))
                if not hmem:
                    return False
                ptr = kernel32.GlobalLock(hmem)
                if not ptr:
                    return False
                try:
                    ctypes.memmove(ptr, data, len(data))
                finally:
                    kernel32.GlobalUnlock(hmem)
                if not user32.SetClipboardData(_CF_UNICODETEXT, hmem):
                    return False
                return True
            finally:
                user32.CloseClipboard()
        time.sleep(0.03)
    return False


@tool(description="Read the current text stored in the Windows clipboard (read-only, auto-runs).", category="os_control")
def get_clipboard() -> str:
    txt = _win_get_clipboard()
    if txt is None and sys.platform == "win32":
        code, out, _, _ = _run_interruptible(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", "Get-Clipboard -Raw"],
            timeout=5,
        )
        txt = out if code == 0 else None
    if txt is None:
        return "Error: could not read clipboard."
    if not txt:
        return "(Clipboard is empty or does not contain text.)"
    if len(txt) > 5000:
        return txt[:5000] + f"\n... (truncated, {len(txt)} chars total)"
    return txt


@tool(description="Copy text into the Windows clipboard so the user can paste it anywhere.", category="os_control")
def set_clipboard(text: str) -> str:
    val = str(text or "")
    if _win_set_clipboard(val):
        preview = val[:80].replace("\n", " ")
        suffix = "…" if len(val) > 80 else ""
        return f"Copied {len(val)} character(s) to clipboard: \"{preview}{suffix}\""
    if sys.platform == "win32":
        try:
            subprocess.run(
                ["clip.exe"],
                input=val.encode("utf-16-le"),
                creationflags=_CREATE_NO_WINDOW,
                timeout=5,
                check=True,
            )
            return f"Copied {len(val)} character(s) to clipboard."
        except Exception as e:
            return f"Error writing clipboard: {e}"
    return "Error: clipboard control requires Windows."


# ----------------------------------------------------------------- 4. Process Management
def _query_processes_win(filter_name: str = "", sort_by: str = "memory", top_n: int = 15) -> list[dict[str, Any]]:
    if sys.platform != "win32":
        return []
    sort_col = "CPU" if str(sort_by).lower().startswith("cpu") else "WorkingSet64"
    cap = max(1, min(40, int(top_n)))
    ps_script = (
        "$p = Get-Process | Select-Object Id, ProcessName, "
        "@{N='MemMB';E={[math]::Round($_.WorkingSet64/1MB,1)}}, "
        "@{N='CPU';E={if($_.CPU){[math]::Round($_.CPU,1)}else{0}}}, "
        "MainWindowTitle, WorkingSet64; "
    )
    if filter_name.strip():
        safe_f = filter_name.strip().replace("'", "''")
        ps_script += f"$p = $p | Where-Object {{ $_.ProcessName -like '*{safe_f}*' -or $_.MainWindowTitle -like '*{safe_f}*' }}; "
    ps_script += f"$p | Sort-Object {sort_col} -Descending | Select-Object -First {cap} | ConvertTo-Json -Compress"

    code, out, _, _ = _run_interruptible(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_script],
        timeout=10,
        max_chars=24000,
    )
    if code != 0 or not out:
        return []
    try:
        parsed = json.loads(out)
        if isinstance(parsed, dict):
            return [parsed]
        return parsed if isinstance(parsed, list) else []
    except Exception:
        return []


@tool(
    description=(
        "List running Windows processes sorted by 'memory' (default) or 'cpu', optionally filtered by name "
        "(e.g. 'chrome', 'python', 'spotify'). Read-only, auto-runs."
    ),
    category="os_control",
)
def list_processes(filter_name: str = "", sort_by: str = "memory", top_n: int = 15) -> str:
    if sys.platform != "win32":
        return "Error: list_processes requires Windows."
    rows = _query_processes_win(filter_name=filter_name, sort_by=sort_by, top_n=top_n)
    if not rows:
        return f"No running processes matched '{filter_name}'." if filter_name else "Could not retrieve process list."

    lines = ["PID      | Process                 | RAM (MB) | CPU (s) | Window"]
    lines.append("-" * 74)
    for r in rows:
        pid = str(r.get("Id", ""))
        name = str(r.get("ProcessName", ""))[:23]
        mem = str(r.get("MemMB", 0))
        cpu = str(r.get("CPU", 0))
        win = str(r.get("MainWindowTitle") or "")[:24]
        lines.append(f"{pid:<8} | {name:<23} | {mem:>8} | {cpu:>7} | {win}")
    return "\n".join(lines)


@tool(
    description=(
        "Terminate a running process by PID (e.g. '12345') or name (e.g. 'notepad'). "
        "Critical Windows processes are hard-blocked; user apps require inline Approve/Deny confirmation."
    ),
    category="os_control",
)
def kill_process(target: str, force: bool = False) -> str:
    raw = (target or "").strip()
    if not raw:
        return "Error: specify a process name (e.g. 'notepad') or PID."

    resolved_names: list[str] = []
    resolved_pids: list[int] = []

    if sys.platform == "win32":
        if raw.isdigit():
            pid_int = int(raw)
            resolved_pids.append(pid_int)
            ps = f"(Get-Process -Id {pid_int} -ErrorAction SilentlyContinue).ProcessName"
            c, o, _, _ = _run_interruptible(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps], timeout=5)
            if c == 0 and o.strip():
                resolved_names.append(o.strip())
        else:
            clean_name = raw.removesuffix(".exe").removesuffix(".EXE")
            rows = _query_processes_win(filter_name=clean_name, top_n=25)
            exact = [r for r in rows if str(r.get("ProcessName", "")).lower() == clean_name.lower()]
            pick = exact or rows
            for r in pick:
                if r.get("ProcessName"):
                    resolved_names.append(str(r["ProcessName"]))
                if isinstance(r.get("Id"), int):
                    resolved_pids.append(r["Id"])

    decision = safety.classify_process_kill(
        raw,
        resolved_names=resolved_names,
        resolved_pids=resolved_pids,
        force=force,
    )
    if decision.tier == safety.TIER_BLOCK:
        return f"Blocked by safety policy: {decision.reason}"

    if not control.confirm_action(decision.to_approval_payload()):
        return f"Cancelled: user denied terminating '{raw}'."

    if sys.platform != "win32":
        return "Error: kill_process requires Windows."

    cmd = ["taskkill"]
    if force:
        cmd.append("/F")
    if raw.isdigit():
        cmd.extend(["/PID", raw])
    else:
        im = raw if raw.lower().endswith(".exe") else f"{raw}.exe"
        cmd.extend(["/IM", im])

    code, out, err_out, _ = _run_interruptible(cmd, timeout=10)
    if code == 0:
        return out or f"Terminated process '{raw}'."
    return f"Could not terminate '{raw}': {err_out or out or f'exit {code}'}"


# ----------------------------------------------------------------- 5. Window Snapping
_SW_RESTORE = 9
_SW_MAXIMIZE = 3
_SW_MINIMIZE = 6
_SWP_NOZORDER = 0x0004
_SWP_SHOWWINDOW = 0x0040
_MONITOR_DEFAULTTONEAREST = 2
_DWMWA_EXTENDED_FRAME_BOUNDS = 9
_SPI_GETWORKAREA = 48

_SNAP_ALIASES = {
    "left": "left",
    "left_half": "left",
    "left half": "left",
    "right": "right",
    "right_half": "right",
    "right half": "right",
    "top": "top",
    "top_half": "top",
    "top half": "top",
    "bottom": "bottom",
    "bottom_half": "bottom",
    "bottom half": "bottom",
    "top_left": "top_left",
    "top-left": "top_left",
    "top left": "top_left",
    "top_right": "top_right",
    "top-right": "top_right",
    "top right": "top_right",
    "bottom_left": "bottom_left",
    "bottom-left": "bottom_left",
    "bottom left": "bottom_left",
    "bottom_right": "bottom_right",
    "bottom-right": "bottom_right",
    "bottom right": "bottom_right",
    "maximize": "maximize",
    "max": "maximize",
    "full": "maximize",
    "fullscreen": "maximize",
    "minimize": "minimize",
    "min": "minimize",
    "center": "center",
    "centre": "center",
    "restore": "restore",
}


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


def _monitor_work_area(hwnd: int) -> tuple[int, int, int, int]:
    """Return (left, top, right, bottom) usable work area of the monitor containing ``hwnd``."""
    user32 = ctypes.windll.user32
    try:
        user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        user32.MonitorFromWindow.restype = wintypes.HMONITOR
        user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFO)]
        user32.GetMonitorInfoW.restype = wintypes.BOOL
        hmon = user32.MonitorFromWindow(hwnd, _MONITOR_DEFAULTTONEAREST)
        if hmon:
            mi = _MONITORINFO()
            mi.cbSize = ctypes.sizeof(_MONITORINFO)
            if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                r = mi.rcWork
                return int(r.left), int(r.top), int(r.right), int(r.bottom)
    except Exception:
        pass
    rect = wintypes.RECT()
    user32.SystemParametersInfoW(_SPI_GETWORKAREA, 0, ctypes.byref(rect), 0)
    return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)


def _dwm_invisible_margins(hwnd: int) -> tuple[int, int, int, int]:
    """Compute invisible Windows 10/11 drop-shadow resize borders so snapped windows sit flush."""
    try:
        win_r = wintypes.RECT()
        ext_r = wintypes.RECT()
        ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(win_r))
        hr = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            wintypes.HWND(hwnd),
            wintypes.DWORD(_DWMWA_EXTENDED_FRAME_BOUNDS),
            ctypes.byref(ext_r),
            ctypes.sizeof(ext_r),
        )
        if hr == 0:
            dl = max(0, ext_r.left - win_r.left)
            dt = max(0, ext_r.top - win_r.top)
            dr = max(0, win_r.right - ext_r.right)
            db = max(0, win_r.bottom - ext_r.bottom)
            return dl, dt, dr, db
    except Exception:
        pass
    return 0, 0, 0, 0


def compute_snap_rect(work_area: tuple[int, int, int, int], position: str) -> Optional[tuple[int, int, int, int]]:
    """Compute target (x, y, width, height) for a snap layout inside ``work_area``."""
    l, t, r, b = work_area
    w = r - l
    h = b - t
    hw = w // 2
    hh = h // 2
    pos = _SNAP_ALIASES.get((position or "").strip().lower(), "")

    if pos == "left":
        return l, t, hw, h
    if pos == "right":
        return l + hw, t, w - hw, h
    if pos == "top":
        return l, t, w, hh
    if pos == "bottom":
        return l, t + hh, w, h - hh
    if pos == "top_left":
        return l, t, hw, hh
    if pos == "top_right":
        return l + hw, t, w - hw, hh
    if pos == "bottom_left":
        return l, t + hh, hw, h - hh
    if pos == "bottom_right":
        return l + hw, t + hh, w - hw, h - hh
    if pos == "center":
        cw = int(w * 0.72)
        ch = int(h * 0.78)
        return l + (w - cw) // 2, t + (h - ch) // 2, cw, ch
    return None


@tool(
    description=(
        "Snap or arrange an open Windows app window cleanly on screen. "
        "Positions: 'left', 'right', 'top', 'bottom', 'top_left', 'top_right', 'bottom_left', 'bottom_right', "
        "'center', 'maximize', 'minimize', 'restore'."
    ),
    category="os_control",
)
def snap_window(app_name: str, position: str) -> str:
    pos = _SNAP_ALIASES.get((position or "").strip().lower(), "")
    if not pos:
        return (
            f"Unknown snap position '{position}'. Use one of: left, right, top, bottom, "
            "top_left, top_right, bottom_left, bottom_right, center, maximize, minimize, restore."
        )

    if sys.platform != "win32":
        return "Error: snap_window requires Windows."

    hwnd, title = _uia.resolve_window(app_name)
    if not hwnd and _desktop:
        hwnd = _desktop.find_window(app_name)
        title = app_name
    if not hwnd:
        return f"No open window matching '{app_name}'. Call list_windows() to see open apps."

    user32 = ctypes.windll.user32
    if pos == "maximize":
        user32.ShowWindow(hwnd, _SW_MAXIMIZE)
        if _desktop:
            _desktop.focus_window(hwnd)
        return f"Maximized '{title}'."
    if pos == "minimize":
        user32.ShowWindow(hwnd, _SW_MINIMIZE)
        return f"Minimized '{title}'."
    if pos == "restore":
        user32.ShowWindow(hwnd, _SW_RESTORE)
        if _desktop:
            _desktop.focus_window(hwnd)
        return f"Restored '{title}'."

    # Restore first so SetWindowPos works cleanly even if window was maximized/minimized
    user32.ShowWindow(hwnd, _SW_RESTORE)
    time.sleep(0.06)

    wa = _monitor_work_area(hwnd)
    rect = compute_snap_rect(wa, pos)
    if rect is None:
        return f"Error computing snap coordinates for '{pos}'."
    x, y, w, h = rect

    # Compensate for invisible DWM drop-shadow borders so edges align flush
    dl, dt, dr, db = _dwm_invisible_margins(hwnd)
    user32.SetWindowPos(
        wintypes.HWND(hwnd),
        None,
        int(x - dl),
        int(y - dt),
        int(w + dl + dr),
        int(h + dt + db),
        _SWP_NOZORDER | _SWP_SHOWWINDOW,
    )
    if _desktop:
        _desktop.focus_window(hwnd)
    return f"Snapped '{title}' to {pos} ({w}x{h} at {x},{y})."
