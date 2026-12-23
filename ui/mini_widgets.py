"""Mini-HUD widgets for Infinity's Dynamic Dock.

Includes 5 built-in widgets shown one at a time inside the Mini-HUD carousel:
  1. TimerWidget        - Countdown timer with presets, +/-1m adjust, and chime alert
  2. StopwatchWidget    - Precision stopwatch with Start/Pause, Lap, and Reset
  3. BatteryWidget      - Live Windows battery percentage, AC status, and ETA (zero extra deps)
  4. SystemUsageWidget  - Live CPU, RAM, and GPU usage (Win32 API + nvidia-smi, zero extra deps)
  5. PinnedAppsWidget   - Two customizable 1-click app launchers

To add more widgets later, subclass ``MiniWidget`` and register it in ``WIDGET_CLASSES``.
"""
from __future__ import annotations

import ctypes
import json
import math
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from typing import Any, Optional

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QFontMetrics, QLinearGradient, QPainter, QPainterPath, QPen, QPolygonF, QRadialGradient
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ui.media_bridge import MediaController, empty_media_state
from ui.settings_store import launch_app

CYAN = "#22d3ee"
CYAN_GLOW = "#67e8f9"
ACCENT_VIOLET = "#a78bfa"
TXT = "#e2e8f0"
MUTED = "#94a3b8"
ROSE = "#fb7185"
AMBER = "#fbbf24"
EMERALD = "#34d399"


# ----------------------------------------------------------------- Windows telemetry helpers (zero deps)
def read_battery_info() -> dict[str, Any]:
    """Read battery status via Win32 GetSystemPowerStatus (falls back to psutil if available)."""
    if sys.platform == "win32":
        try:
            class SYSTEM_POWER_STATUS(ctypes.Structure):
                _fields_ = [
                    ("ACLineStatus", ctypes.c_ubyte),
                    ("BatteryFlag", ctypes.c_ubyte),
                    ("BatteryLifePercent", ctypes.c_ubyte),
                    ("SystemStatusFlag", ctypes.c_ubyte),
                    ("BatteryLifeTime", ctypes.c_ulong),
                    ("BatteryFullLifeTime", ctypes.c_ulong),
                ]

            st = SYSTEM_POWER_STATUS()
            if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(st)):
                ac = st.ACLineStatus == 1
                no_battery = (st.BatteryFlag & 128) != 0 or st.BatteryLifePercent == 255
                charging = (st.BatteryFlag & 8) != 0
                pct = None if no_battery else max(0, min(100, int(st.BatteryLifePercent)))
                secs = None if st.BatteryLifeTime in (0xFFFFFFFF, 0) else int(st.BatteryLifeTime)
                return {
                    "has_battery": not no_battery,
                    "percent": pct,
                    "plugged": ac,
                    "charging": charging,
                    "secs_left": secs,
                }
        except Exception:
            pass
    try:
        import psutil  # type: ignore

        bat = psutil.sensors_battery()
        if bat is not None:
            secs = bat.secsleft if bat.secsleft not in (None, -1, -2) else None
            return {
                "has_battery": True,
                "percent": int(round(bat.percent)),
                "plugged": bool(bat.power_plugged),
                "charging": bool(bat.power_plugged and bat.percent < 100),
                "secs_left": secs,
            }
    except Exception:
        pass
    return {"has_battery": False, "percent": None, "plugged": True, "charging": False, "secs_left": None}


class _WinCpuSampler:
    """Zero-dependency CPU % sampler using Win32 GetSystemTimes."""

    def __init__(self) -> None:
        self._prev: Optional[tuple[int, int, int]] = None

    def _raw(self) -> Optional[tuple[int, int, int]]:
        if sys.platform != "win32":
            return None
        try:
            class FILETIME(ctypes.Structure):
                _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]

            idle, kernel, user = FILETIME(), FILETIME(), FILETIME()
            if not ctypes.windll.kernel32.GetSystemTimes(
                ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)
            ):
                return None

            def _to_int(ft: FILETIME) -> int:
                return (ft.dwHighDateTime << 32) | ft.dwLowDateTime

            return _to_int(idle), _to_int(kernel), _to_int(user)
        except Exception:
            return None

    def sample(self) -> Optional[float]:
        cur = self._raw()
        if cur is not None:
            if self._prev is None:
                self._prev = cur
                return 0.0
            d_idle = cur[0] - self._prev[0]
            d_kern = cur[1] - self._prev[1]
            d_user = cur[2] - self._prev[2]
            self._prev = cur
            total = d_kern + d_user
            if total <= 0:
                return 0.0
            busy = max(0, total - d_idle)
            return max(0.0, min(100.0, (busy / total) * 100.0))
        try:
            import psutil  # type: ignore

            return float(psutil.cpu_percent(interval=None))
        except Exception:
            return None


def read_ram_info() -> dict[str, Any]:
    """Read RAM usage via Win32 GlobalMemoryStatusEx (falls back to psutil)."""
    if sys.platform == "win32":
        try:
            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            ms = MEMORYSTATUSEX()
            ms.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms)):
                total_gb = ms.ullTotalPhys / (1024 ** 3)
                used_gb = (ms.ullTotalPhys - ms.ullAvailPhys) / (1024 ** 3)
                pct = float(ms.dwMemoryLoad)
                return {"percent": pct, "used_gb": used_gb, "total_gb": total_gb}
        except Exception:
            pass
    try:
        import psutil  # type: ignore

        vm = psutil.virtual_memory()
        return {
            "percent": float(vm.percent),
            "used_gb": vm.used / (1024 ** 3),
            "total_gb": vm.total / (1024 ** 3),
        }
    except Exception:
        return {"percent": None, "used_gb": 0.0, "total_gb": 0.0}


def query_nvidia_gpu() -> dict[str, Any]:
    """Query NVIDIA GPU usage, VRAM, and temperature via nvidia-smi (no console flash)."""
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "timeout": 2.5,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    try:
        res = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=utilization.gpu,memory.used,memory.total,temperature.gpu",
                "--format=csv,noheader,nounits",
            ],
            **kwargs,
        )
        if res.returncode != 0 or not res.stdout.strip():
            return {"available": False}
        first = res.stdout.strip().splitlines()[0]
        parts = [p.strip() for p in first.split(",")]
        if len(parts) < 4:
            return {"available": False}
        util = float(parts[0])
        mem_used = float(parts[1]) / 1024.0
        mem_tot = float(parts[2]) / 1024.0
        temp = int(round(float(parts[3])))
        return {
            "available": True,
            "percent": max(0.0, min(100.0, util)),
            "vram_used_gb": mem_used,
            "vram_total_gb": mem_tot,
            "temp_c": temp,
        }
    except Exception:
        return {"available": False}


def _play_timer_chime() -> None:
    """Non-blocking Windows notification chime when countdown finishes."""
    def _beep():
        try:
            if sys.platform == "win32":
                import winsound

                for freq, dur in ((880, 140), (1175, 160), (1318, 220)):
                    winsound.Beep(freq, dur)
                    time.sleep(0.05)
        except Exception:
            try:
                if sys.platform == "win32":
                    import winsound

                    winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
            except Exception:
                pass

    threading.Thread(target=_beep, name="infinity-timer-chime", daemon=True).start()


def _mini_btn_style(accent: bool = False, danger: bool = False) -> str:
    if danger:
        return (
            "QPushButton { background:rgba(244,63,94,165); border:1px solid rgba(251,113,133,210); "
            "border-radius:7px; color:#fff; font-size:8.5pt; font-weight:600; padding:2px 8px; }"
            "QPushButton:hover { background:rgba(244,63,94,225); }"
        )
    if accent:
        return (
            "QPushButton { background:qlineargradient(x1:0,y1:0,x2:1,y2:1,"
            "stop:0 rgba(6,182,212,205),stop:1 rgba(99,102,241,205)); "
            "border:1px solid rgba(103,232,249,175); border-radius:7px; color:#fff; "
            "font-size:8.5pt; font-weight:600; padding:2px 9px; }"
            "QPushButton:hover { background:qlineargradient(x1:0,y1:0,x2:1,y2:1,"
            "stop:0 rgba(34,211,238,235),stop:1 rgba(129,140,248,235)); }"
        )
    return (
        "QPushButton { background:rgba(30,45,90,155); border:1px solid rgba(56,189,248,95); "
        "border-radius:7px; color:#cbd5e1; font-size:8.5pt; font-weight:600; padding:2px 7px; }"
        "QPushButton:hover { background:rgba(34,211,238,115); color:#fff; border-color:rgba(103,232,249,185); }"
    )


def _bar_style(color_hex: str) -> str:
    return (
        "QProgressBar { background:rgba(255,255,255,26); border:1px solid rgba(103,232,249,75); "
        "border-radius:4px; text-align:center; color:transparent; }"
        f"QProgressBar::chunk {{ background:{color_hex}; border-radius:3px; }}"
    )


# ----------------------------------------------------------------- Base MiniWidget
class MiniWidget(QWidget):
    """Base class for pluggable Mini-HUD widgets."""

    WIDGET_ID = "base"
    WIDGET_TITLE = "Widget"
    WIDGET_ICON = "◈"

    stateChanged = pyqtSignal()

    def __init__(self, settings: Optional[dict[str, Any]] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._settings = settings or {}
        self.setStyleSheet("background:transparent;")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def on_activate(self) -> None:
        """Called when this widget becomes visible in the Mini-HUD."""

    def on_deactivate(self) -> None:
        """Called when switching away or collapsing to Peek (pause polling)."""

    def apply_settings(self, settings: dict[str, Any]) -> None:
        self._settings = settings

    def is_alerting(self) -> bool:
        return False

    def is_running(self) -> bool:
        return False

    def is_editing(self) -> bool:
        return False

    def peek_badge(self) -> str:
        return ""

    def shutdown(self) -> None:
        self.on_deactivate()


# ----------------------------------------------------------------- 0. Ask Infinity Widget
class AskWidget(MiniWidget):
    """Dedicated Ask Infinity prompt bar (shown only on its own carousel slide)."""

    WIDGET_ID = "ask"
    WIDGET_TITLE = "ASK INFINITY"
    WIDGET_ICON = "◈"

    expandRequested = pyqtSignal()

    def __init__(self, settings=None, parent=None) -> None:
        super().__init__(settings, parent)

        root = QVBoxLayout(self)
        root.setContentsMargins(2, 4, 2, 2)
        root.setSpacing(4)

        self._ask_bar = QPushButton(self)
        self._ask_bar.setCursor(Qt.CursorShape.IBeamCursor)
        self._ask_bar.setFixedHeight(34)
        self._ask_bar.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._ask_bar.setStyleSheet(
            "QPushButton { background:rgba(255,255,255,18); padding:0px; "
            "border:1.3px solid rgba(103,232,249,145); border-radius:17px; }"
            "QPushButton:hover { background:rgba(56,189,248,38); "
            "border:1.5px solid #22d3ee; }"
        )
        self._ask_bar.setToolTip("Click to open the full Infinity chat window")

        ask_lay = QHBoxLayout(self._ask_bar)
        ask_lay.setContentsMargins(14, 0, 5, 0)
        ask_lay.setSpacing(6)
        ask_ph = QLabel("Ask Infinity…", self._ask_bar)
        ask_ph.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        ask_ph.setStyleSheet(
            f"color:{TXT}; font-size:9.3pt; font-weight:500; background:transparent; border:none;"
        )
        ask_go = QLabel("➤", self._ask_bar)
        ask_go.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        ask_go.setFixedSize(28, 24)
        ask_go.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ask_go.setStyleSheet(
            "background:qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #06b6d4,stop:1 #6366f1); "
            "color:#ffffff; border:none; border-radius:12px; font-size:9pt; font-weight:700;"
        )
        ask_lay.addWidget(ask_ph)
        ask_lay.addStretch(1)
        ask_lay.addWidget(ask_go)

        self._ask_bar.clicked.connect(lambda _c=False: self.expandRequested.emit())
        root.addWidget(self._ask_bar)

        hint = QLabel("Click to expand full Infinity chat · ◀ / ▶ for tools")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint.setStyleSheet(f"color:{MUTED}; font-size:7.6pt; background:transparent;")
        root.addWidget(hint)


# ----------------------------------------------------------------- 1. Timer Widget
def parse_timer_input(raw: str) -> Optional[int]:
    """Parse user-entered timer text into seconds (clamped to 1s .. 999m).

    Accepted formats:
      - Plain number -> minutes (e.g. ``105`` -> 105 min = 6300s, ``1.5`` -> 90s)
      - ``MM:SS``    -> minutes:seconds (e.g. ``105:00`` -> 6300s, ``12:30`` -> 750s)
      - ``HH:MM:SS`` -> hours:minutes:seconds (e.g. ``1:45:00`` -> 6300s)
      - Unit string  -> e.g. ``1h 45m``, ``90m``, ``45s``, ``1h30m15s``
    """
    s = (raw or "").strip().lower()
    if not s:
        return None

    # Colon format: MM:SS or HH:MM:SS
    if ":" in s:
        parts = [p.strip() for p in s.split(":")]
        if len(parts) not in (2, 3) or any(not p.isdigit() for p in parts):
            return None
        nums = [int(p) for p in parts]
        if len(nums) == 2:
            total = nums[0] * 60 + nums[1]
        else:
            total = nums[0] * 3600 + nums[1] * 60 + nums[2]
        return max(1, min(999 * 60, total)) if total > 0 else None

    # Unit format: e.g. 1h 45m 10s, 105m, 30s
    if any(u in s for u in ("h", "m", "s")):
        tokens = re.findall(r"(\d+(?:\.\d+)?)\s*([hms])", s)
        rem = re.sub(r"\d+(?:\.\d+)?\s*[hms]", "", s).strip()
        if not tokens or rem:
            return None
        mult = {"h": 3600.0, "m": 60.0, "s": 1.0}
        total_f = sum(float(val) * mult[unit] for val, unit in tokens)
        total = int(round(total_f))
        return max(1, min(999 * 60, total)) if total > 0 else None

    # Plain number -> minutes (e.g. "105" -> 105 minutes)
    try:
        mins = float(s)
    except ValueError:
        return None
    if mins <= 0:
        return None
    total = int(round(mins * 60.0))
    return max(1, min(999 * 60, total))


class _EditableTimerEdit(QLineEdit):
    """Directly clickable timer display that activates the Dock window so typing works immediately."""

    commitRequested = pyqtSignal()

    def __init__(self, text: str = "05:00", parent: Optional[QWidget] = None) -> None:
        super().__init__(text, parent)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMaxLength(12)
        self.setFixedSize(102, 30)
        self.setToolTip("Click to type custom duration (e.g. 105, 12:30, 1:45:00) and press Enter")
        self.returnPressed.connect(self._on_return)

    def _on_return(self) -> None:
        self.commitRequested.emit()
        self.clearFocus()

    def mousePressEvent(self, e) -> None:
        if not self.isReadOnly():
            win = self.window()
            if win is not None:
                win.raise_()
                win.activateWindow()
            had_focus = self.hasFocus()
            super().mousePressEvent(e)
            if not had_focus:
                self.selectAll()
            return
        super().mousePressEvent(e)

    def focusOutEvent(self, e) -> None:
        super().focusOutEvent(e)
        if not self.isReadOnly():
            self.commitRequested.emit()


class TimerWidget(MiniWidget):
    WIDGET_ID = "timer"
    WIDGET_TITLE = "TIMER"
    WIDGET_ICON = "⏱"
    DEFAULT_DURATION_SEC = 5 * 60

    def __init__(self, settings=None, parent=None) -> None:
        super().__init__(settings, parent)
        self._duration_sec = self.DEFAULT_DURATION_SEC
        self._remaining = float(self._duration_sec)
        self._running = False
        self._alerting = False
        self._dirty = False
        self._end_mono = 0.0

        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(200)
        self._tick_timer.timeout.connect(self._tick)

        root = QVBoxLayout(self)
        root.setContentsMargins(2, 3, 2, 2)
        root.setSpacing(4)

        top = QHBoxLayout()
        top.setSpacing(5)
        self._display = _EditableTimerEdit("05:00", self)
        self._display.textEdited.connect(self._on_text_edited)
        self._display.commitRequested.connect(self._commit_edit)
        top.addWidget(self._display)
        top.addStretch(1)

        self._minus_btn = QPushButton("-5m")
        self._plus_btn = QPushButton("+5m")
        self._start_btn = QPushButton("Start")
        self._reset_btn = QPushButton("Reset")
        for b in (self._minus_btn, self._plus_btn, self._reset_btn):
            b.setStyleSheet(_mini_btn_style())
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFixedHeight(26)
        self._reset_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._start_btn.setStyleSheet(_mini_btn_style(accent=True))
        self._start_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._start_btn.setFixedHeight(26)

        self._minus_btn.clicked.connect(lambda _c=False: self._nudge(-300))
        self._plus_btn.clicked.connect(lambda _c=False: self._nudge(300))
        self._start_btn.clicked.connect(lambda _c=False: self._toggle())
        self._reset_btn.clicked.connect(lambda _c=False: self._reset())

        top.addWidget(self._minus_btn)
        top.addWidget(self._plus_btn)
        top.addWidget(self._start_btn)
        top.addWidget(self._reset_btn)
        root.addLayout(top)

        self._hint = QLabel("Click time to type (e.g. 105 or 1:45:00) · ±5m")
        self._hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._hint.setStyleSheet(f"color:{MUTED}; font-size:7.6pt; background:transparent;")
        root.addWidget(self._hint)

        self._refresh_ui(force_text=True)

    def _on_text_edited(self, _text: str = "") -> None:
        self._dirty = True

    def _commit_edit(self) -> None:
        if self._running or self._alerting or not self._dirty:
            return
        self._dirty = False
        raw = self._display.text().strip()
        parsed = parse_timer_input(raw)
        if parsed is not None:
            self._duration_sec = parsed
            self._remaining = float(parsed)
        self._refresh_ui(force_text=True)
        self.stateChanged.emit()

    def _nudge(self, delta_sec: int) -> None:
        if self._running:
            return
        self._commit_edit()
        self._alerting = False
        self._dirty = False
        self._duration_sec = max(60, min(999 * 60, int(round(self._remaining)) + delta_sec))
        self._remaining = float(self._duration_sec)
        self._refresh_ui(force_text=True)
        self.stateChanged.emit()

    def _toggle(self) -> None:
        if self._alerting:
            self._reset()
            return
        if self._running:
            self._remaining = max(0.0, self._end_mono - time.monotonic())
            self._running = False
            self._tick_timer.stop()
        else:
            if self._dirty:
                self._commit_edit()
            self._display.clearFocus()
            if self._remaining <= 0.5:
                self._remaining = float(self._duration_sec)
            self._end_mono = time.monotonic() + self._remaining
            self._running = True
            self._tick_timer.start()
        self._refresh_ui(force_text=True)
        self.stateChanged.emit()

    def _reset(self) -> None:
        was_running_or_alerting = self._running or self._alerting
        was_mid_countdown = abs(self._remaining - float(self._duration_sec)) >= 0.5
        had_unsaved_edit = self._dirty

        self._running = False
        self._alerting = False
        self._dirty = False
        self._tick_timer.stop()
        self._display.clearFocus()

        if was_running_or_alerting or was_mid_countdown or had_unsaved_edit:
            self._remaining = float(self._duration_sec)
        else:
            # Already stopped at full duration -> second click (or idle reset) returns to default 05:00
            self._duration_sec = self.DEFAULT_DURATION_SEC
            self._remaining = float(self._duration_sec)

        self._refresh_ui(force_text=True)
        self.stateChanged.emit()

    def _tick(self) -> None:
        if not self._running:
            return
        rem = self._end_mono - time.monotonic()
        if rem <= 0:
            self._remaining = 0.0
            self._running = False
            self._alerting = True
            self._tick_timer.stop()
            _play_timer_chime()
            self._refresh_ui(force_text=True)
            self.stateChanged.emit()
            return
        prev_s = int(self._remaining + 0.999)
        self._remaining = rem
        self._refresh_ui()
        if int(rem + 0.999) != prev_s:
            self.stateChanged.emit()

    def _fmt(self, sec: float) -> str:
        s = max(0, int(sec + 0.999)) if self._running else max(0, int(round(sec)))
        h, rem = divmod(s, 3600)
        m, s = divmod(rem, 60)
        return f"{h:d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"

    def _refresh_ui(self, force_text: bool = False) -> None:
        editable = not self._running and not self._alerting
        self._display.setReadOnly(not editable)
        self._display.setCursor(
            Qt.CursorShape.IBeamCursor if editable else Qt.CursorShape.ArrowCursor
        )

        if self._alerting:
            self._display.setText("DONE!")
            self._display.setStyleSheet(
                f"QLineEdit {{ color:{ROSE}; background:transparent; border:1px solid transparent; "
                "border-radius:7px; padding:0 4px; font-family:Consolas,monospace; font-size:14.5pt; font-weight:700; }}"
            )
            self._start_btn.setText("Dismiss")
            self._start_btn.setStyleSheet(_mini_btn_style(danger=True))
            self._hint.setText("Timer finished! Click Dismiss or Reset")
        else:
            if force_text or not self._display.hasFocus():
                self._display.setText(self._fmt(self._remaining))
            col = AMBER if self._running else CYAN_GLOW
            if editable:
                self._display.setStyleSheet(
                    f"QLineEdit {{ color:{col}; background:rgba(255,255,255,14); "
                    "border:1px solid rgba(103,232,249,85); border-radius:7px; padding:0 4px; "
                    "font-family:Consolas,monospace; font-size:14pt; font-weight:700; }}"
                    f"QLineEdit:hover {{ border:1px solid {CYAN}; background:rgba(255,255,255,24); }}"
                    f"QLineEdit:focus {{ border:1.4px solid {CYAN_GLOW}; background:rgba(255,255,255,30); color:#ffffff; }}"
                )
                self._hint.setText("Click time to type (e.g. 105 or 1:45:00) · ±5m")
            else:
                self._display.setStyleSheet(
                    f"QLineEdit {{ color:{col}; background:transparent; border:1px solid transparent; "
                    "border-radius:7px; padding:0 4px; font-family:Consolas,monospace; font-size:14.5pt; font-weight:700; }}"
                )
                self._hint.setText("Running… pause to edit time")
            self._start_btn.setText("Pause" if self._running else "Start")
            self._start_btn.setStyleSheet(_mini_btn_style(accent=not self._running, danger=self._running))

    def is_alerting(self) -> bool:
        return self._alerting

    def is_running(self) -> bool:
        return self._running

    def is_editing(self) -> bool:
        return bool(self._display.hasFocus() and not self._display.isReadOnly())

    def peek_badge(self) -> str:
        if self._alerting:
            return "TIME UP"
        if self._running:
            return self._fmt(self._remaining)
        return ""

    def shutdown(self) -> None:
        self._tick_timer.stop()


# ----------------------------------------------------------------- 2. Stopwatch Widget
class StopwatchWidget(MiniWidget):
    WIDGET_ID = "stopwatch"
    WIDGET_TITLE = "STOPWATCH"
    WIDGET_ICON = "⏲"

    def __init__(self, settings=None, parent=None) -> None:
        super().__init__(settings, parent)
        self._running = False
        self._accum = 0.0
        self._start_mono = 0.0
        self._lap_count = 0

        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(80)
        self._tick_timer.timeout.connect(self._refresh_ui)

        root = QVBoxLayout(self)
        root.setContentsMargins(4, 0, 4, 0)
        root.setSpacing(3)

        top = QHBoxLayout()
        top.setSpacing(6)
        self._display = QLabel("00:00.0")
        self._display.setStyleSheet(
            f"color:{CYAN_GLOW}; font-family:Consolas,monospace; font-size:15pt; font-weight:700;"
        )
        top.addWidget(self._display)
        top.addStretch(1)

        self._start_btn = QPushButton("Start")
        self._lap_btn = QPushButton("Lap")
        self._reset_btn = QPushButton("Reset")
        self._start_btn.setStyleSheet(_mini_btn_style(accent=True))
        self._lap_btn.setStyleSheet(_mini_btn_style())
        self._reset_btn.setStyleSheet(_mini_btn_style())
        for b in (self._start_btn, self._lap_btn, self._reset_btn):
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFixedHeight(24)

        self._start_btn.clicked.connect(lambda _c=False: self._toggle())
        self._lap_btn.clicked.connect(lambda _c=False: self._lap())
        self._reset_btn.clicked.connect(lambda _c=False: self._reset())

        top.addWidget(self._start_btn)
        top.addWidget(self._lap_btn)
        top.addWidget(self._reset_btn)
        root.addLayout(top)

        self._lap_lbl = QLabel("Ready · click Start to track elapsed time")
        self._lap_lbl.setStyleSheet(f"color:{MUTED}; font-size:8pt;")
        root.addWidget(self._lap_lbl)

    def _elapsed(self) -> float:
        if self._running:
            return self._accum + max(0.0, time.monotonic() - self._start_mono)
        return self._accum

    @staticmethod
    def _fmt(sec: float) -> str:
        tenths = int(sec * 10) % 10
        total_s = int(sec)
        h, rem = divmod(total_s, 3600)
        m, s = divmod(rem, 60)
        if h:
            return f"{h:d}:{m:02d}:{s:02d}.{tenths}"
        return f"{m:02d}:{s:02d}.{tenths}"

    def _toggle(self) -> None:
        if self._running:
            self._accum = self._elapsed()
            self._running = False
            self._tick_timer.stop()
        else:
            self._start_mono = time.monotonic()
            self._running = True
            self._tick_timer.start()
        self._refresh_ui()
        self.stateChanged.emit()

    def _lap(self) -> None:
        el = self._elapsed()
        if el <= 0.0:
            return
        self._lap_count += 1
        self._lap_lbl.setText(f"Lap {self._lap_count}  ·  {self._fmt(el)}")
        self._lap_lbl.setStyleSheet(
            f"color:{ACCENT_VIOLET}; font-family:Consolas,monospace; font-size:8.5pt; font-weight:600;"
        )

    def _reset(self) -> None:
        self._running = False
        self._accum = 0.0
        self._lap_count = 0
        self._tick_timer.stop()
        self._lap_lbl.setText("Ready · click Start to track elapsed time")
        self._lap_lbl.setStyleSheet(f"color:{MUTED}; font-size:8pt;")
        self._refresh_ui()
        self.stateChanged.emit()

    def _refresh_ui(self) -> None:
        self._display.setText(self._fmt(self._elapsed()))
        col = EMERALD if self._running else CYAN_GLOW
        self._display.setStyleSheet(
            f"color:{col}; font-family:Consolas,monospace; font-size:15pt; font-weight:700;"
        )
        self._start_btn.setText("Pause" if self._running else "Start")
        self._start_btn.setStyleSheet(_mini_btn_style(accent=not self._running, danger=self._running))

    def is_running(self) -> bool:
        return self._running

    def shutdown(self) -> None:
        self._tick_timer.stop()


# ----------------------------------------------------------------- 3. Battery Status Widget
class BatteryWidget(MiniWidget):
    WIDGET_ID = "battery"
    WIDGET_TITLE = "BATTERY"
    WIDGET_ICON = "⚡"

    def __init__(self, settings=None, parent=None) -> None:
        super().__init__(settings, parent)
        self._poll = QTimer(self)
        self._poll.setInterval(5000)
        self._poll.timeout.connect(self._refresh)

        root = QVBoxLayout(self)
        root.setContentsMargins(4, 2, 4, 0)
        root.setSpacing(5)

        top = QHBoxLayout()
        top.setSpacing(8)
        self._pct_lbl = QLabel("--%")
        self._pct_lbl.setStyleSheet(
            f"color:{EMERALD}; font-family:Consolas,monospace; font-size:15pt; font-weight:700;"
        )
        self._status_lbl = QLabel("Checking power…")
        self._status_lbl.setStyleSheet(f"color:{TXT}; font-size:9pt; font-weight:600;")
        self._eta_lbl = QLabel("")
        self._eta_lbl.setStyleSheet(f"color:{MUTED}; font-size:8.5pt;")
        top.addWidget(self._pct_lbl)
        top.addWidget(self._status_lbl)
        top.addStretch(1)
        top.addWidget(self._eta_lbl)
        root.addLayout(top)

        self._bar = QProgressBar()
        self._bar.setRange(0, 100)
        self._bar.setValue(0)
        self._bar.setFixedHeight(10)
        self._bar.setStyleSheet(_bar_style(EMERALD))
        root.addWidget(self._bar)

    def _refresh(self) -> None:
        info = read_battery_info()
        if not info["has_battery"]:
            self._pct_lbl.setText("AC")
            self._pct_lbl.setStyleSheet(
                f"color:{CYAN_GLOW}; font-family:Consolas,monospace; font-size:14pt; font-weight:700;"
            )
            self._status_lbl.setText("Plugged In (No Battery)")
            self._eta_lbl.setText("")
            self._bar.setValue(100)
            self._bar.setStyleSheet(_bar_style(CYAN))
            return

        pct = int(info["percent"] or 0)
        if pct >= 55:
            col = EMERALD
        elif pct >= 25:
            col = CYAN
        elif pct >= 15:
            col = AMBER
        else:
            col = ROSE

        self._pct_lbl.setText(f"{pct}%")
        self._pct_lbl.setStyleSheet(
            f"color:{col}; font-family:Consolas,monospace; font-size:15pt; font-weight:700;"
        )
        self._bar.setValue(pct)
        self._bar.setStyleSheet(_bar_style(col))

        if info["charging"]:
            self._status_lbl.setText("⚡ Charging")
        elif info["plugged"]:
            self._status_lbl.setText("🔌 Plugged In")
        else:
            self._status_lbl.setText("🔋 On Battery")

        secs = info["secs_left"]
        if secs and not info["plugged"]:
            hrs, rem = divmod(secs // 60, 60)
            self._eta_lbl.setText(f"~{hrs}h {rem:02d}m left" if hrs else f"~{rem}m left")
        elif info["plugged"] and pct >= 99:
            self._eta_lbl.setText("Full")
        else:
            self._eta_lbl.setText("")

    def on_activate(self) -> None:
        self._refresh()
        if not self._poll.isActive():
            self._poll.start()

    def on_deactivate(self) -> None:
        self._poll.stop()


# ----------------------------------------------------------------- 4. CPU / RAM / GPU Widget
class SystemUsageWidget(MiniWidget):
    WIDGET_ID = "system"
    WIDGET_TITLE = "CPU · RAM · GPU"
    WIDGET_ICON = "◈"

    _gpuReady = pyqtSignal(dict)

    def __init__(self, settings=None, parent=None) -> None:
        super().__init__(settings, parent)
        self._cpu_sampler = _WinCpuSampler()
        self._gpu_busy = False
        self._gpuReady.connect(self._apply_gpu)

        self._poll = QTimer(self)
        self._poll.setInterval(2000)
        self._poll.timeout.connect(self._refresh)

        root = QVBoxLayout(self)
        root.setContentsMargins(4, 0, 4, 0)
        root.setSpacing(3)

        self._cpu_bar, self._cpu_val = self._make_row(root, "CPU", CYAN)
        self._ram_bar, self._ram_val = self._make_row(root, "RAM", ACCENT_VIOLET)
        self._gpu_bar, self._gpu_val = self._make_row(root, "GPU", EMERALD)

    def _make_row(self, parent_layout: QVBoxLayout, name: str, color: str):
        row = QHBoxLayout()
        row.setSpacing(6)
        lbl = QLabel(name)
        lbl.setFixedWidth(30)
        lbl.setStyleSheet(f"color:{MUTED}; font-family:Consolas,monospace; font-size:8pt; font-weight:700;")
        bar = QProgressBar()
        bar.setRange(0, 100)
        bar.setValue(0)
        bar.setFixedHeight(8)
        bar.setStyleSheet(_bar_style(color))
        val = QLabel("--%")
        val.setFixedWidth(104)
        val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        val.setStyleSheet(f"color:{TXT}; font-family:Consolas,monospace; font-size:8pt; font-weight:600;")
        row.addWidget(lbl)
        row.addWidget(bar, 1)
        row.addWidget(val)
        parent_layout.addLayout(row)
        return bar, val

    def _refresh(self) -> None:
        cpu = self._cpu_sampler.sample()
        if cpu is not None:
            ci = int(round(cpu))
            self._cpu_bar.setValue(ci)
            self._cpu_val.setText(f"{ci:3d}%")
            self._cpu_bar.setStyleSheet(_bar_style(ROSE if ci >= 85 else (AMBER if ci >= 65 else CYAN)))
        else:
            self._cpu_val.setText("N/A")

        ram = read_ram_info()
        if ram["percent"] is not None:
            ri = int(round(ram["percent"]))
            self._ram_bar.setValue(ri)
            self._ram_val.setText(f"{ri}% {ram['used_gb']:.1f}/{ram['total_gb']:.0f}G")
            self._ram_bar.setStyleSheet(_bar_style(ROSE if ri >= 88 else (AMBER if ri >= 72 else ACCENT_VIOLET)))
        else:
            self._ram_val.setText("N/A")

        if not self._gpu_busy:
            self._gpu_busy = True
            threading.Thread(target=self._poll_gpu_worker, name="infinity-gpu-poll", daemon=True).start()

    def _poll_gpu_worker(self) -> None:
        info = query_nvidia_gpu()
        self._gpu_busy = False
        try:
            self._gpuReady.emit(info)
        except RuntimeError:
            pass

    def _apply_gpu(self, info: dict[str, Any]) -> None:
        if not info.get("available"):
            self._gpu_bar.setValue(0)
            self._gpu_val.setText("N/A")
            return
        gi = int(round(info["percent"]))
        temp = info.get("temp_c", 0)
        self._gpu_bar.setValue(gi)
        self._gpu_val.setText(f"{gi}% · {temp}°C")
        self._gpu_bar.setStyleSheet(_bar_style(ROSE if gi >= 85 else (AMBER if gi >= 65 else EMERALD)))

    def on_activate(self) -> None:
        self._cpu_sampler.sample()
        self._refresh()
        QTimer.singleShot(350, self._refresh)
        if not self._poll.isActive():
            self._poll.start()

    def on_deactivate(self) -> None:
        self._poll.stop()


# ----------------------------------------------------------------- 5. Pinned Apps Widget (2 slots)
class PinnedAppsWidget(MiniWidget):
    WIDGET_ID = "apps"
    WIDGET_TITLE = "PINNED APPS"
    WIDGET_ICON = "🚀"

    def __init__(self, settings=None, parent=None) -> None:
        super().__init__(settings, parent)
        self._apps: list[dict[str, str]] = []
        self._buttons: list[QPushButton] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(4, 2, 4, 0)
        root.setSpacing(3)

        row = QHBoxLayout()
        row.setSpacing(8)
        for idx in range(2):
            btn = QPushButton(f"App {idx + 1}")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFixedHeight(32)
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            btn.setStyleSheet(
                "QPushButton { background:rgba(30,48,98,175); border:1px solid rgba(56,189,248,125); "
                "border-radius:10px; color:#e2e8f0; font-size:9pt; font-weight:600; padding:0 10px; }"
                "QPushButton:hover { background:qlineargradient(x1:0,y1:0,x2:1,y2:1,"
                "stop:0 rgba(6,182,212,185),stop:1 rgba(124,58,237,185)); color:#fff; "
                "border-color:rgba(103,232,249,220); }"
            )
            btn.clicked.connect(lambda _c=False, i=idx: self._launch(i))
            self._buttons.append(btn)
            row.addWidget(btn, 1)
        root.addLayout(row)

        self._msg = QLabel("Click to launch · edit apps in Settings")
        self._msg.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._msg.setStyleSheet(f"color:{MUTED}; font-size:7.8pt;")
        root.addWidget(self._msg)

        self.apply_settings(self._settings)

    def apply_settings(self, settings: dict[str, Any]) -> None:
        super().apply_settings(settings)
        raw = settings.get("pinned_apps") or []
        self._apps = []
        for idx in range(2):
            entry = raw[idx] if idx < len(raw) and isinstance(raw[idx], dict) else {}
            name = str(entry.get("name", "")).strip() or f"App {idx + 1}"
            path = str(entry.get("path", "")).strip()
            self._apps.append({"name": name, "path": path})
            label = f"▸ {name}" if path else f"+ Set App {idx + 1}"
            self._buttons[idx].setText(label)
            self._buttons[idx].setToolTip(path or "Configure this app in Settings → Pinned Apps")

    def _launch(self, idx: int) -> None:
        if idx >= len(self._apps):
            return
        app = self._apps[idx]
        ok, info = launch_app(app["path"])
        if ok:
            self._msg.setText(f"Opened {app['name']}")
            self._msg.setStyleSheet(f"color:{EMERALD}; font-size:7.8pt; font-weight:600;")
        else:
            self._msg.setText(info[:46])
            self._msg.setStyleSheet(f"color:{ROSE}; font-size:7.8pt; font-weight:600;")
        QTimer.singleShot(2400, self._clear_msg)

    def _clear_msg(self) -> None:
        self._msg.setText("Click to launch · edit apps in Settings")
        self._msg.setStyleSheet(f"color:{MUTED}; font-size:7.8pt;")



# ----------------------------------------------------------------- 6. Live Weather Widget
def _http_json(url: str, timeout: float = 5.0) -> Optional[dict[str, Any]]:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Infinity-Desktop-Agent/1.0"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            return data if isinstance(data, dict) else None
    except Exception:
        return None


def _detect_location(city_override: str = "") -> Optional[tuple[float, float, str]]:
    """Resolve (lat, lon, city_name) via optional city override or free IP geolocation."""
    city_override = (city_override or "").strip()
    if city_override:
        q = urllib.parse.quote(city_override)
        geo = _http_json(
            f"https://geocoding-api.open-meteo.com/v1/search?name={q}&count=1&language=en&format=json",
            timeout=5.0,
        )
        if geo and isinstance(geo.get("results"), list) and geo["results"]:
            r = geo["results"][0]
            try:
                return float(r["latitude"]), float(r["longitude"]), str(r.get("name") or city_override)
            except Exception:
                pass

    # Free IP geolocation fallback chain (no API key required)
    ip1 = _http_json("https://ipwho.is/", timeout=4.5)
    if ip1 and ip1.get("success") is not False and "latitude" in ip1 and "longitude" in ip1:
        try:
            city = str(ip1.get("city") or ip1.get("region") or "Local").strip()
            return float(ip1["latitude"]), float(ip1["longitude"]), city
        except Exception:
            pass

    ip2 = _http_json("http://ip-api.com/json/?fields=status,city,lat,lon", timeout=4.5)
    if ip2 and ip2.get("status") == "success" and "lat" in ip2 and "lon" in ip2:
        try:
            city = str(ip2.get("city") or "Local").strip()
            return float(ip2["lat"]), float(ip2["lon"]), city
        except Exception:
            pass

    ip3 = _http_json("https://get.geojs.io/v1/ip/geo.json", timeout=4.5)
    if ip3 and "latitude" in ip3 and "longitude" in ip3:
        try:
            city = str(ip3.get("city") or ip3.get("region") or "Local").strip()
            return float(ip3["latitude"]), float(ip3["longitude"]), city
        except Exception:
            pass

    return None


def classify_weather_code(wmo_code: int, is_day: bool) -> tuple[str, str]:
    """Map Open-Meteo WMO weather code + day/night flag -> (icon_kind, human_label)."""
    if wmo_code in (95, 96, 99):
        return "storm", "Thunderstorm"
    if wmo_code in (51, 53, 55, 56, 57):
        return "rain", "Drizzle"
    if wmo_code in (61, 63, 65, 66, 67, 80, 81, 82):
        return "rain", "Raining"
    if wmo_code in (71, 73, 75, 77, 85, 86):
        return "snow", "Snowing"
    if wmo_code in (45, 48):
        return "fog", "Foggy"
    if wmo_code == 3:
        return "cloudy", "Cloudy"
    if wmo_code in (1, 2):
        return ("partly_day", "Partly Cloudy") if is_day else ("partly_night", "Partly Cloudy")
    return ("sun", "Sunny") if is_day else ("moon", "Clear Night")


def fetch_live_weather(city_override: str = "") -> dict[str, Any]:
    """Fetch live weather from Open-Meteo (free, no API key) for the current or chosen location."""
    loc = _detect_location(city_override)
    if loc is None:
        return {"ok": False, "error": "Location unavailable"}
    lat, lon, city = loc

    url = (
        f"https://api.open-meteo.com/v1/forecast?"
        f"latitude={lat:.4f}&longitude={lon:.4f}"
        f"&current=temperature_2m,apparent_temperature,relative_humidity_2m,is_day,weather_code,wind_speed_10m"
        f"&timezone=auto"
    )
    data = _http_json(url, timeout=6.0)
    cur = data.get("current") if isinstance(data, dict) else None
    if not isinstance(cur, dict) or "temperature_2m" not in cur:
        return {"ok": False, "error": "Weather unavailable"}

    try:
        temp_c = float(cur["temperature_2m"])
        feels_c = float(cur.get("apparent_temperature", temp_c))
        wind_kmh = float(cur.get("wind_speed_10m", 0.0))
        humidity = int(round(float(cur.get("relative_humidity_2m", 0.0))))
        is_day = bool(int(cur.get("is_day", 1)))
        wmo = int(cur.get("weather_code", 0))
    except Exception:
        return {"ok": False, "error": "Invalid weather data"}

    icon_kind, condition = classify_weather_code(wmo, is_day)
    return {
        "ok": True,
        "city": city,
        "temp_c": temp_c,
        "feels_c": feels_c,
        "wind_kmh": wind_kmh,
        "humidity": humidity,
        "is_day": is_day,
        "wmo_code": wmo,
        "icon": icon_kind,
        "condition": condition,
    }


class _WeatherIcon(QWidget):
    """Crisp anti-aliased vector weather icon (sun, moon, rain, storm, clouds, snow, fog)."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._kind = "sun"
        self.setFixedSize(46, 46)
        self.setStyleSheet("background:transparent;")

    def set_kind(self, kind: str) -> None:
        if kind != self._kind:
            self._kind = kind
            self.update()

    def _draw_sun(self, p: QPainter, cx: float, cy: float, r: float) -> None:
        glow = QRadialGradient(QPointF(cx, cy), r * 2.0)
        glow.setColorAt(0.0, QColor(251, 191, 36, 130))
        glow.setColorAt(1.0, QColor(251, 191, 36, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(glow))
        p.drawEllipse(QPointF(cx, cy), r * 2.0, r * 2.0)

        p.setPen(QPen(QColor("#fde047"), 1.9, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        for i in range(8):
            a = i * (math.pi / 4.0)
            p.drawLine(
                QPointF(cx + math.cos(a) * (r + 2.8), cy + math.sin(a) * (r + 2.8)),
                QPointF(cx + math.cos(a) * (r + 6.2), cy + math.sin(a) * (r + 6.2)),
            )
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#fbbf24"))
        p.drawEllipse(QPointF(cx, cy), r, r)
        p.setBrush(QColor("#fef08a"))
        p.drawEllipse(QPointF(cx - r * 0.22, cy - r * 0.22), r * 0.45, r * 0.45)

    def _draw_moon(self, p: QPainter, cx: float, cy: float, r: float, stars: bool = True) -> None:
        glow = QRadialGradient(QPointF(cx, cy), r * 1.9)
        glow.setColorAt(0.0, QColor(167, 139, 250, 115))
        glow.setColorAt(1.0, QColor(167, 139, 250, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(glow))
        p.drawEllipse(QPointF(cx, cy), r * 1.9, r * 1.9)

        outer = QPainterPath()
        outer.addEllipse(QPointF(cx, cy), r, r)
        cut = QPainterPath()
        cut.addEllipse(QPointF(cx + r * 0.46, cy - r * 0.26), r * 0.88, r * 0.88)
        crescent = outer.subtracted(cut)
        p.setBrush(QColor("#e2e8f0"))
        p.drawPath(crescent)

        if stars:
            p.setBrush(QColor("#fde68a"))
            p.drawEllipse(QPointF(cx + r * 0.82, cy - r * 0.65), 1.6, 1.6)
            p.drawEllipse(QPointF(cx + r * 1.05, cy + r * 0.05), 1.2, 1.2)
            p.drawEllipse(QPointF(cx - r * 0.95, cy - r * 0.82), 1.1, 1.1)

    def _draw_cloud(self, p: QPainter, cx: float, cy: float, scale: float = 1.0, dark: bool = False) -> None:
        path = QPainterPath()
        path.addRoundedRect(QRectF(cx - 13 * scale, cy - 2 * scale, 26 * scale, 11 * scale), 5.5 * scale, 5.5 * scale)
        path.addEllipse(QPointF(cx - 5 * scale, cy - 3 * scale), 7.5 * scale, 7.5 * scale)
        path.addEllipse(QPointF(cx + 4 * scale, cy - 5 * scale), 9.0 * scale, 9.0 * scale)
        p.setPen(QPen(QColor(224, 242, 254, 140 if not dark else 90), 1.0))
        p.setBrush(QColor("#64748b" if dark else "#cbd5e1"))
        p.drawPath(path)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        cx, cy = self.width() / 2.0, self.height() / 2.0
        k = self._kind

        if k == "sun":
            self._draw_sun(p, cx, cy, 9.5)
        elif k == "moon":
            self._draw_moon(p, cx - 1, cy + 1, 11.0, stars=True)
        elif k == "partly_day":
            self._draw_sun(p, cx - 6, cy - 6, 7.0)
            self._draw_cloud(p, cx + 3, cy + 6, 0.88)
        elif k == "partly_night":
            self._draw_moon(p, cx - 7, cy - 6, 7.5, stars=False)
            self._draw_cloud(p, cx + 3, cy + 6, 0.88)
        elif k == "cloudy":
            self._draw_cloud(p, cx - 3, cy - 2, 0.78, dark=True)
            self._draw_cloud(p, cx + 2, cy + 4, 0.92, dark=False)
        elif k == "fog":
            self._draw_cloud(p, cx, cy - 3, 0.88, dark=False)
            p.setPen(QPen(QColor("#94a3b8"), 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            for y_off, w_half in ((10, 12), (14, 9)):
                p.drawLine(QPointF(cx - w_half, cy + y_off), QPointF(cx + w_half, cy + y_off))
        elif k == "rain":
            self._draw_cloud(p, cx, cy - 4, 0.92, dark=True)
            p.setPen(QPen(QColor("#38bdf8"), 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            for dx in (-7.5, 0.0, 7.5):
                p.drawLine(QPointF(cx + dx + 1.5, cy + 8), QPointF(cx + dx - 1.5, cy + 16))
        elif k == "storm":
            self._draw_cloud(p, cx, cy - 5, 0.92, dark=True)
            bolt = QPolygonF([
                QPointF(cx + 1.5, cy + 4),
                QPointF(cx - 4.0, cy + 12),
                QPointF(cx + 0.2, cy + 12),
                QPointF(cx - 2.5, cy + 19),
                QPointF(cx + 5.5, cy + 10),
                QPointF(cx + 1.0, cy + 10),
            ])
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#fbbf24"))
            p.drawPolygon(bolt)
            p.setPen(QPen(QColor("#38bdf8"), 1.7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(cx - 8.5, cy + 9), QPointF(cx - 10.5, cy + 15))
            p.drawLine(QPointF(cx + 9.0, cy + 9), QPointF(cx + 7.0, cy + 15))
        elif k == "snow":
            self._draw_cloud(p, cx, cy - 4, 0.92, dark=False)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#e0f2fe"))
            for dx, dy in ((-8, 10), (0, 12), (8, 10), (-4, 16), (4, 16)):
                p.drawEllipse(QPointF(cx + dx, cy + dy), 1.9, 1.9)
        else:
            self._draw_sun(p, cx, cy, 9.5)


class _MiniRefreshButton(QPushButton):
    """Tiny vector refresh button (zero text clipping)."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__("", parent)
        self.setFixedSize(20, 20)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Refresh live weather")
        self.setStyleSheet(
            "QPushButton { background:rgba(30,48,98,125); border:1px solid rgba(56,189,248,95); "
            "border-radius:6px; padding:0px; margin:0px; }"
            "QPushButton:hover { background:rgba(34,211,238,140); border-color:#67e8f9; }"
        )

    def paintEvent(self, e) -> None:
        super().paintEvent(e)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = QRectF(self.rect()).center()
        r = 4.6
        col = QColor("#ffffff") if self.underMouse() else QColor("#cbd5e1")
        p.setPen(QPen(col, 1.45, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.setBrush(Qt.BrushStyle.NoBrush)
        arc_rect = QRectF(c.x() - r, c.y() - r, r * 2, r * 2)
        p.drawArc(arc_rect, 35 * 16, 275 * 16)
        # Arrowhead at top-right of arc
        ax, ay = c.x() + r * 0.82, c.y() - r * 0.56
        p.drawLine(QPointF(ax, ay), QPointF(ax + 0.4, ay - 3.2))
        p.drawLine(QPointF(ax, ay), QPointF(ax - 3.1, ay - 0.5))


class WeatherWidget(MiniWidget):
    WIDGET_ID = "weather"
    WIDGET_TITLE = "WEATHER"
    WIDGET_ICON = "⛅"

    _weatherReady = pyqtSignal(dict)

    def __init__(self, settings=None, parent=None) -> None:
        super().__init__(settings, parent)
        self._fetching = False
        self._last_fetch = 0.0
        self._last_city_cfg = str(self._settings.get("weather_city", "")).strip()
        self._weatherReady.connect(self._apply_weather)

        self._poll = QTimer(self)
        self._poll.setInterval(10 * 60 * 1000)  # refresh every 10 minutes
        self._poll.timeout.connect(lambda: self._request_fetch(force=True))

        root = QHBoxLayout(self)
        root.setContentsMargins(2, 0, 2, 0)
        root.setSpacing(8)

        self._icon = _WeatherIcon(self)
        root.addWidget(self._icon, 0, Qt.AlignmentFlag.AlignVCenter)

        # Left-center: temp + condition & city
        mid = QVBoxLayout()
        mid.setContentsMargins(0, 0, 0, 0)
        mid.setSpacing(1)

        temp_row = QHBoxLayout()
        temp_row.setSpacing(6)
        self._temp_lbl = QLabel("--°C")
        self._temp_lbl.setStyleSheet(
            f"color:{CYAN_GLOW}; font-family:Consolas,monospace; font-size:15pt; font-weight:700;"
        )
        self._cond_lbl = QLabel("Loading…")
        self._cond_lbl.setStyleSheet(f"color:{TXT}; font-size:8.6pt; font-weight:600;")
        temp_row.addWidget(self._temp_lbl)
        temp_row.addWidget(self._cond_lbl)
        temp_row.addStretch(1)
        mid.addLayout(temp_row)

        self._city_lbl = QLabel("Detecting location…")
        self._city_lbl.setStyleSheet(f"color:{MUTED}; font-size:8pt; font-weight:500;")
        mid.addWidget(self._city_lbl)
        root.addLayout(mid, 1)

        # Right: Feels like + Wind speed + refresh button
        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(2)

        top_r = QHBoxLayout()
        top_r.setSpacing(5)
        self._feels_lbl = QLabel("Feels --°")
        self._feels_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._feels_lbl.setStyleSheet(f"color:{TXT}; font-size:8.2pt; font-weight:600;")
        self._refresh_btn = _MiniRefreshButton(self)
        self._refresh_btn.clicked.connect(lambda _c=False: self._request_fetch(force=True))
        top_r.addStretch(1)
        top_r.addWidget(self._feels_lbl)
        top_r.addWidget(self._refresh_btn)
        right.addLayout(top_r)

        self._wind_lbl = QLabel("Wind -- km/h")
        self._wind_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._wind_lbl.setStyleSheet(f"color:{MUTED}; font-size:8pt; font-weight:500;")
        right.addWidget(self._wind_lbl)
        root.addLayout(right)

    def apply_settings(self, settings: dict[str, Any]) -> None:
        super().apply_settings(settings)
        new_city = str(settings.get("weather_city", "")).strip()
        if new_city != self._last_city_cfg:
            self._last_city_cfg = new_city
            self._last_fetch = 0.0
            if self.isVisible():
                self._request_fetch(force=True)

    def _request_fetch(self, force: bool = False) -> None:
        if self._fetching:
            return
        if not force and self._last_fetch > 0 and (time.monotonic() - self._last_fetch) < 600:
            return
        self._fetching = True
        if self._last_fetch == 0:
            self._cond_lbl.setText("Updating…")
        city = str(self._settings.get("weather_city", "")).strip()
        threading.Thread(
            target=self._worker,
            args=(city,),
            name="infinity-weather-fetch",
            daemon=True,
        ).start()

    def _worker(self, city: str) -> None:
        res = fetch_live_weather(city)
        self._fetching = False
        try:
            self._weatherReady.emit(res)
        except RuntimeError:
            pass

    def _apply_weather(self, res: dict[str, Any]) -> None:
        if not res.get("ok"):
            self._cond_lbl.setText("Offline")
            self._city_lbl.setText(str(res.get("error", "Check internet"))[:26])
            return

        self._last_fetch = time.monotonic()
        self._icon.set_kind(str(res.get("icon", "sun")))
        temp_i = int(round(res["temp_c"]))
        feels_i = int(round(res["feels_c"]))
        wind_i = int(round(res["wind_kmh"]))

        if temp_i >= 34:
            tcol = ROSE
        elif temp_i >= 24:
            tcol = AMBER
        else:
            tcol = CYAN_GLOW

        self._temp_lbl.setText(f"{temp_i}°C")
        self._temp_lbl.setStyleSheet(
            f"color:{tcol}; font-family:Consolas,monospace; font-size:15pt; font-weight:700;"
        )
        self._cond_lbl.setText(str(res.get("condition", "")))
        self._city_lbl.setText(f"📍 {str(res.get('city', 'Local'))[:22]}")
        self._feels_lbl.setText(f"Feels {feels_i}°C")
        self._wind_lbl.setText(f"Wind {wind_i} km/h")

    def on_activate(self) -> None:
        self._request_fetch(force=False)
        if not self._poll.isActive():
            self._poll.start()

    def on_deactivate(self) -> None:
        self._poll.stop()



# ----------------------------------------------------------------- 7. Media Player & Visualizer Widget
class _EqualizerWidget(QWidget):
    """Animated multi-bar audio visualizer (active only while media is playing)."""

    def __init__(self, bar_count: int = 8, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._bars = bar_count
        self._playing = False
        self._active = False
        self._phase = 0.0
        self._heights = [0.16] * bar_count
        self.setFixedSize(46, 42)
        self.setStyleSheet("background:transparent;")

        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(38)
        self._anim_timer.timeout.connect(self._tick)

    def set_playback(self, active: bool, playing: bool) -> None:
        self._active = bool(active)
        self._playing = bool(active and playing)
        if self._playing and self.isVisible():
            if not self._anim_timer.isActive():
                self._anim_timer.start()
        else:
            self._anim_timer.stop()
            self._heights = [0.22 if self._active else 0.14] * self._bars
            self.update()

    def showEvent(self, e) -> None:
        super().showEvent(e)
        if self._playing and not self._anim_timer.isActive():
            self._anim_timer.start()

    def hideEvent(self, e) -> None:
        self._anim_timer.stop()
        super().hideEvent(e)

    def _tick(self) -> None:
        self._phase += 0.24
        for i in range(self._bars):
            # Organic multi-harmonic wave per bar (distinct frequencies so bars dance naturally)
            f1 = math.sin(self._phase * (1.15 + i * 0.19) + i * 1.1)
            f2 = math.sin(self._phase * (2.05 - i * 0.11) + i * 2.3)
            f3 = math.cos(self._phase * 0.72 + i * 0.7)
            raw = 0.50 + 0.27 * f1 + 0.16 * f2 + 0.10 * f3
            target = max(0.16, min(0.98, raw))
            self._heights[i] += (target - self._heights[i]) * 0.45
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        gap = 2.4
        bw = (w - gap * (self._bars - 1) - 4.0) / self._bars
        max_h = h - 8.0
        base_y = h - 4.0

        p.setPen(Qt.PenStyle.NoPen)
        for i, frac in enumerate(self._heights):
            bh = max(4.0, max_h * frac)
            x = 2.0 + i * (bw + gap)
            y = base_y - bh
            if self._playing:
                grad = QLinearGradient(QPointF(x, base_y), QPointF(x, y))
                grad.setColorAt(0.0, QColor(CYAN))
                grad.setColorAt(0.55, QColor("#60a5fa"))
                grad.setColorAt(1.0, QColor(ACCENT_VIOLET))
                p.setBrush(QBrush(grad))
            elif self._active:
                p.setBrush(QColor(103, 232, 249, 130))
            else:
                p.setBrush(QColor(148, 163, 184, 70))
            p.drawRoundedRect(QRectF(x, y, bw, bh), bw / 2.0, bw / 2.0)

    def shutdown(self) -> None:
        self._anim_timer.stop()


class _MediaControlButton(QPushButton):
    """Crisp vector Prev / Play-Pause-Resume / Next button (zero font clipping)."""

    def __init__(self, kind: str, accent: bool = False, parent: Optional[QWidget] = None) -> None:
        super().__init__("", parent)
        self._kind = kind       # "prev" | "play" | "pause" | "next"
        self._accent = accent
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._apply_style()

    def set_kind(self, kind: str) -> None:
        if kind != self._kind:
            self._kind = kind
            self.update()

    def _apply_style(self) -> None:
        if self._accent:
            self.setStyleSheet(
                "QPushButton { background:qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #06b6d4,stop:1 #6366f1); "
                "border:1px solid rgba(103,232,249,190); border-radius:15px; padding:0px; margin:0px; }"
                "QPushButton:hover { background:qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #22d3ee,stop:1 #818cf8); }"
                "QPushButton:disabled { background:rgba(30,45,90,90); border-color:rgba(56,189,248,40); }"
            )
        else:
            self.setStyleSheet(
                "QPushButton { background:rgba(30,48,98,165); border:1px solid rgba(56,189,248,110); "
                "border-radius:12px; padding:0px; margin:0px; }"
                "QPushButton:hover { background:rgba(34,211,238,145); border-color:#67e8f9; }"
                "QPushButton:disabled { background:rgba(20,30,62,80); border-color:rgba(56,189,248,35); }"
            )

    def paintEvent(self, e) -> None:
        super().paintEvent(e)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = QRectF(self.rect()).center()
        k = min(self.width(), self.height()) * 0.24
        if not self.isEnabled():
            col = QColor(148, 163, 184, 80)
        elif self._accent or self.underMouse():
            col = QColor("#ffffff")
        else:
            col = QColor("#e2e8f0")

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(col))

        if self._kind == "play":
            poly = QPolygonF([
                QPointF(c.x() - k * 0.62, c.y() - k * 0.92),
                QPointF(c.x() + k * 0.92, c.y()),
                QPointF(c.x() - k * 0.62, c.y() + k * 0.92),
            ])
            p.drawPolygon(poly)
        elif self._kind == "pause":
            bw = max(2.4, k * 0.52)
            bh = k * 1.72
            gap = k * 0.34
            p.drawRoundedRect(QRectF(c.x() - gap - bw, c.y() - bh / 2.0, bw, bh), 1.2, 1.2)
            p.drawRoundedRect(QRectF(c.x() + gap, c.y() - bh / 2.0, bw, bh), 1.2, 1.2)
        elif self._kind == "prev":
            bw = max(2.0, k * 0.34)
            bh = k * 1.50
            p.drawRoundedRect(QRectF(c.x() - k * 0.92, c.y() - bh / 2.0, bw, bh), 1.0, 1.0)
            poly = QPolygonF([
                QPointF(c.x() - k * 0.42, c.y()),
                QPointF(c.x() + k * 0.88, c.y() - k * 0.78),
                QPointF(c.x() + k * 0.88, c.y() + k * 0.78),
            ])
            p.drawPolygon(poly)
        elif self._kind == "next":
            bw = max(2.0, k * 0.34)
            bh = k * 1.50
            p.drawRoundedRect(QRectF(c.x() + k * 0.92 - bw, c.y() - bh / 2.0, bw, bh), 1.0, 1.0)
            poly = QPolygonF([
                QPointF(c.x() + k * 0.42, c.y()),
                QPointF(c.x() - k * 0.88, c.y() - k * 0.78),
                QPointF(c.x() - k * 0.88, c.y() + k * 0.78),
            ])
            p.drawPolygon(poly)


class MediaWidget(MiniWidget):
    """Live Media Visualizer + Mini Player (Prime Video, Spotify, YouTube, Netflix, etc.)."""

    WIDGET_ID = "media"
    WIDGET_TITLE = "MEDIA PLAYER"
    WIDGET_ICON = "♫"

    _mediaPolled = pyqtSignal(dict)
    mediaChanged = pyqtSignal(dict)

    def __init__(self, settings=None, parent=None) -> None:
        super().__init__(settings, parent)
        self._controller = MediaController()
        self._state = empty_media_state()
        self._polling = False
        self._mediaPolled.connect(self._apply_media_state)

        root = QHBoxLayout(self)
        root.setContentsMargins(2, 2, 2, 2)
        root.setSpacing(8)

        # Left: animated audio visualizer bars
        self._eq = _EqualizerWidget(bar_count=7, parent=self)
        root.addWidget(self._eq, 0, Qt.AlignmentFlag.AlignVCenter)

        # Center: Title + Subtitle/Source
        info = QVBoxLayout()
        info.setContentsMargins(0, 0, 0, 0)
        info.setSpacing(2)

        self._title_lbl = QLabel("No media playing")
        self._title_lbl.setStyleSheet(
            f"color:{TXT}; font-size:9.5pt; font-weight:700; background:transparent;"
        )
        self._sub_lbl = QLabel("Play Prime Video, Spotify, YouTube…")
        self._sub_lbl.setStyleSheet(
            f"color:{MUTED}; font-size:7.8pt; font-weight:500; background:transparent;"
        )
        info.addWidget(self._title_lbl)
        info.addWidget(self._sub_lbl)
        root.addLayout(info, 1)

        # Right: Prev | Single Play/Pause/Resume | Next
        ctrls = QHBoxLayout()
        ctrls.setContentsMargins(0, 0, 0, 0)
        ctrls.setSpacing(5)

        self._prev_btn = _MediaControlButton("prev", accent=False, parent=self)
        self._prev_btn.setFixedSize(26, 26)
        self._prev_btn.setToolTip("Previous track (Spotify / supported players)")
        self._prev_btn.setEnabled(False)
        self._prev_btn.clicked.connect(lambda _c=False: self._send_action("prev"))

        self._play_btn = _MediaControlButton("play", accent=True, parent=self)
        self._play_btn.setFixedSize(32, 32)
        self._play_btn.setToolTip("Play / Pause / Resume")
        self._play_btn.clicked.connect(lambda _c=False: self._send_action("toggle"))

        self._next_btn = _MediaControlButton("next", accent=False, parent=self)
        self._next_btn.setFixedSize(26, 26)
        self._next_btn.setToolTip("Next track (Spotify / supported players)")
        self._next_btn.setEnabled(False)
        self._next_btn.clicked.connect(lambda _c=False: self._send_action("next"))

        ctrls.addWidget(self._prev_btn)
        ctrls.addWidget(self._play_btn)
        ctrls.addWidget(self._next_btn)
        root.addLayout(ctrls)

    def media_state(self) -> dict[str, Any]:
        return dict(self._state)

    def poll_now(self) -> None:
        """Non-blocking background poll of Windows SMTC + browser window titles."""
        if self._polling:
            return
        self._polling = True
        threading.Thread(target=self._poll_worker, name="infinity-media-poll", daemon=True).start()

    def _poll_worker(self) -> None:
        try:
            st = self._controller.poll()
        except Exception:
            st = empty_media_state()
        self._polling = False
        try:
            self._mediaPolled.emit(st)
        except RuntimeError:
            pass

    def _send_action(self, action: str) -> None:
        # Optimistic UI feedback on Play/Pause toggle
        if action == "toggle" and self._state.get("active"):
            new_playing = not self._state.get("playing", False)
            self._state["playing"] = new_playing
            self._state["status"] = "playing" if new_playing else "paused"
            self._render_state()
            self.mediaChanged.emit(dict(self._state))

        def _run():
            try:
                if action == "toggle":
                    self._controller.toggle_play_pause()
                elif action == "next":
                    self._controller.next_track()
                elif action == "prev":
                    self._controller.prev_track()
                time.sleep(0.22)
                st = self._controller.poll()
            except Exception:
                st = empty_media_state()
            try:
                self._mediaPolled.emit(st)
            except RuntimeError:
                pass

        threading.Thread(target=_run, name=f"infinity-media-{action}", daemon=True).start()

    def _apply_media_state(self, st: dict[str, Any]) -> None:
        prev = self._state
        self._state = dict(st)
        self._render_state()
        changed_keys = ("active", "playing", "title", "subtitle", "source", "can_next", "can_prev")
        if any(prev.get(k) != self._state.get(k) for k in changed_keys):
            self.mediaChanged.emit(dict(self._state))
            self.stateChanged.emit()

    @staticmethod
    def _elide(label: QLabel, text: str, max_px: int) -> str:
        try:
            fm = QFontMetrics(label.font())
            return fm.elidedText(text, Qt.TextElideMode.ElideRight, max_px)
        except Exception:
            return text[:28] + ("…" if len(text) > 28 else "")

    def _render_state(self) -> None:
        st = self._state
        active = bool(st.get("active"))
        playing = bool(st.get("playing"))

        self._eq.set_playback(active, playing)
        self._play_btn.set_kind("pause" if playing else "play")
        self._play_btn.setToolTip("Pause" if playing else ("Resume" if active else "Play / Resume"))

        # Next / Prev active on Spotify or whenever SMTC reports skip controls
        self._next_btn.setEnabled(bool(active and st.get("can_next")))
        self._prev_btn.setEnabled(bool(active and st.get("can_prev")))

        if active:
            title = str(st.get("title") or st.get("source") or "Playing")
            sub = str(st.get("subtitle") or st.get("source") or "")
            if not playing:
                sub = f"Paused · {sub}" if sub else "Paused"
            self._title_lbl.setText(self._elide(self._title_lbl, title, 196))
            self._title_lbl.setToolTip(title)
            self._title_lbl.setStyleSheet(
                f"color:{CYAN_GLOW if playing else TXT}; font-size:9.5pt; font-weight:700; background:transparent;"
            )
            self._sub_lbl.setText(self._elide(self._sub_lbl, sub, 196))
            self._sub_lbl.setToolTip(sub)
        else:
            self._title_lbl.setText("No media playing")
            self._title_lbl.setToolTip("")
            self._title_lbl.setStyleSheet(
                f"color:{TXT}; font-size:9.3pt; font-weight:600; background:transparent;"
            )
            self._sub_lbl.setText("Play Prime Video, Spotify, YouTube…")
            self._sub_lbl.setToolTip("")

    def is_running(self) -> bool:
        return bool(self._state.get("playing"))

    def on_activate(self) -> None:
        self._render_state()
        self.poll_now()

    def on_deactivate(self) -> None:
        self._eq.set_playback(self._state.get("active", False), False)

    def shutdown(self) -> None:
        self._eq.shutdown()
        self._controller.close()



# ----------------------------------------------------------------- 8. Reminders & Watchers Widget
class AutomationsWidget(MiniWidget):
    """Live overview of upcoming reminders, scheduled tasks, and active folder watchers."""

    WIDGET_ID = "automations"
    WIDGET_TITLE = "REMINDERS & WATCHERS"
    WIDGET_ICON = "🔔"

    def __init__(self, settings=None, parent=None) -> None:
        super().__init__(settings, parent)
        self._poll = QTimer(self)
        self._poll.setInterval(4000)
        self._poll.timeout.connect(self._refresh)

        root = QVBoxLayout(self)
        root.setContentsMargins(4, 2, 4, 0)
        root.setSpacing(4)

        top = QHBoxLayout()
        top.setSpacing(6)
        self._counts_lbl = QLabel("0 reminders · 0 tasks · 0 watchers")
        self._counts_lbl.setStyleSheet(
            f"color:{CYAN_GLOW}; font-size:8.6pt; font-weight:700; background:transparent;"
        )
        top.addWidget(self._counts_lbl, 1)

        self._refresh_btn = _MiniRefreshButton(self)
        self._refresh_btn.setToolTip("Refresh automations")
        self._refresh_btn.clicked.connect(lambda _c=False: self._refresh())
        top.addWidget(self._refresh_btn)
        root.addLayout(top)

        self._next_lbl = QLabel("Ask Infinity to set a reminder or watch Downloads")
        self._next_lbl.setStyleSheet(
            f"color:{MUTED}; font-size:8.1pt; font-weight:500; background:transparent;"
        )
        root.addWidget(self._next_lbl)

    def _refresh(self) -> None:
        try:
            from core.scheduler import get_scheduler

            snap = get_scheduler().get_summary_snapshot()
        except Exception:
            self._counts_lbl.setText("Scheduler offline")
            self._next_lbl.setText("")
            return

        rc = int(snap.get("reminder_count", 0))
        tc = int(snap.get("task_count", 0))
        wc = int(snap.get("watcher_count", 0))
        self._counts_lbl.setText(
            f"🔔 {rc} rem · ⏰ {tc} task{'s' if tc != 1 else ''} · 👁 {wc} watch"
        )
        nxt = snap.get("next_item")
        if nxt:
            title = str(nxt.get("title", ""))[:30]
            tstr = str(nxt.get("time_str", ""))
            self._next_lbl.setText(f"Next: {title}  ({tstr})")
            self._next_lbl.setStyleSheet(
                f"color:{TXT}; font-size:8.2pt; font-weight:600; background:transparent;"
            )
        elif wc > 0:
            self._next_lbl.setText(f"Watching {wc} folder{'s' if wc != 1 else ''} in background")
            self._next_lbl.setStyleSheet(
                f"color:{EMERALD}; font-size:8.1pt; font-weight:600; background:transparent;"
            )
        else:
            self._next_lbl.setText("Say 'Remind me in 10m...' or 'Watch Downloads'")
            self._next_lbl.setStyleSheet(
                f"color:{MUTED}; font-size:8pt; font-weight:500; background:transparent;"
            )

    def on_activate(self) -> None:
        self._refresh()
        if not self._poll.isActive():
            self._poll.start()

    def on_deactivate(self) -> None:
        self._poll.stop()


WIDGET_CLASSES: dict[str, type[MiniWidget]] = {
    "ask": AskWidget,
    "media": MediaWidget,
    "automations": AutomationsWidget,
    "timer": TimerWidget,
    "stopwatch": StopwatchWidget,
    "weather": WeatherWidget,
    "battery": BatteryWidget,
    "system": SystemUsageWidget,
    "apps": PinnedAppsWidget,
}
