"""In-window Settings menu for Infinity's Glass GUI.

Opens directly inside GlassWindow (via QStackedWidget) with organized categories:
  * Dynamic Dock      - Enable/disable dock, auto-hide on blur, edge position (Top/Left/Right), mini-widgets
  * Pinned Apps       - Configure the 2 quick-launch apps with Browse + Test Launch
  * Window & Behavior - Screen-automation click-through toggle & Reset to Defaults
"""
from __future__ import annotations

import copy
import os
from typing import Any, Optional

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ui.settings_store import (
    ALL_WIDGET_IDS,
    launch_app,
    reset_settings,
    save_settings,
)

CYAN = "#22d3ee"
CYAN_GLOW = "#67e8f9"
ACCENT_VIOLET = "#a78bfa"
TXT = "#e2e8f0"
MUTED = "#94a3b8"
EMERALD = "#34d399"
ROSE = "#fb7185"

_WIDGET_LABELS = {
    "ask": "Ask Infinity",
    "media": "Media Player & Visualizer",
    "automations": "Reminders & Watchers",
    "timer": "Timer",
    "stopwatch": "Stopwatch",
    "weather": "Live Weather",
    "battery": "Battery Status",
    "system": "CPU / RAM / GPU",
    "apps": "Pinned Apps (2)",
}


def _card_frame() -> QFrame:
    card = QFrame()
    card.setStyleSheet(
        "QFrame { background:rgba(13,22,56,165); border:1px solid rgba(56,189,248,90); "
        "border-radius:14px; }"
    )
    return card


def _section_title(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setStyleSheet(
        f"color:{CYAN}; font-size:8.5pt; font-weight:700; letter-spacing:1.4px; "
        "background:transparent; border:none;"
    )
    return lbl


def _hint_label(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setWordWrap(True)
    lbl.setStyleSheet(f"color:{MUTED}; font-size:8.2pt; background:transparent; border:none;")
    return lbl


def _checkbox_style() -> str:
    return (
        "QCheckBox { color:#e2e8f0; font-size:9.2pt; font-weight:500; spacing:8px; "
        "background:transparent; border:none; }"
        "QCheckBox::indicator { width:16px; height:16px; border-radius:5px; "
        "border:1px solid rgba(56,189,248,140); background:rgba(9,18,43,210); }"
        "QCheckBox::indicator:checked { background:qlineargradient(x1:0,y1:0,x2:1,y2:1,"
        "stop:0 #06b6d4, stop:1 #6366f1); border-color:#67e8f9; }"
    )


def _line_edit_style() -> str:
    return (
        "QLineEdit { background:rgba(8,14,38,215); color:#e2e8f0; "
        "border:1px solid rgba(56,189,248,100); border-radius:9px; "
        "padding:5px 9px; font-size:9pt; }"
        "QLineEdit:focus { border:1px solid #22d3ee; }"
    )


def _action_btn_style(primary: bool = False, danger: bool = False) -> str:
    if primary:
        return (
            "QPushButton { background:qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #06b6d4,stop:1 #6366f1); "
            "border:1px solid rgba(103,232,249,170); border-radius:9px; color:#fff; "
            "font-size:9pt; font-weight:600; padding:5px 12px; }"
            "QPushButton:hover { background:qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #22d3ee,stop:1 #818cf8); }"
        )
    if danger:
        return (
            "QPushButton { background:rgba(159,18,57,120); border:1px solid rgba(251,113,133,140); "
            "border-radius:9px; color:#fecdd3; font-size:8.8pt; font-weight:600; padding:5px 11px; }"
            "QPushButton:hover { background:rgba(225,29,72,190); color:#fff; }"
        )
    return (
        "QPushButton { background:rgba(30,48,98,155); border:1px solid rgba(56,189,248,110); "
        "border-radius:9px; color:#cbd5e1; font-size:8.8pt; font-weight:600; padding:5px 10px; }"
        "QPushButton:hover { background:rgba(34,211,238,115); color:#fff; border-color:#67e8f9; }"
    )


class SettingsPanel(QWidget):
    """Embedded Settings panel displayed inside GlassWindow."""

    settingsChanged = pyqtSignal(dict)
    backRequested = pyqtSignal()
    dockNowRequested = pyqtSignal()
    modalStateChanged = pyqtSignal(bool)

    def __init__(self, settings: dict[str, Any], parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._cfg = copy.deepcopy(settings)
        self._building = True
        self._edge_buttons: dict[str, QPushButton] = {}
        self._pos_buttons: dict[str, QPushButton] = {}
        self._delay_buttons: dict[int, QPushButton] = {}
        self._widget_checks: dict[str, QCheckBox] = {}
        self._app_edits: list[tuple[QLineEdit, QLineEdit]] = []

        self._build_ui()
        self.load_from(self._cfg)
        self._building = False

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(2, 2, 2, 2)
        root.setSpacing(8)

        hdr = QHBoxLayout()
        hdr.setContentsMargins(4, 0, 4, 2)
        hdr.setSpacing(8)
        title = QLabel("⚙  SETTINGS")
        title.setStyleSheet(f"color:{CYAN_GLOW}; font-size:11.5pt; font-weight:700; letter-spacing:1.6px;")
        self._saved_lbl = QLabel("")
        self._saved_lbl.setStyleSheet(f"color:{EMERALD}; font-size:8.5pt; font-weight:600;")
        back_btn = QPushButton("← Back")
        back_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        back_btn.setStyleSheet(_action_btn_style(primary=True))
        back_btn.clicked.connect(lambda _c=False: self._save_and_back())

        hdr.addWidget(title)
        hdr.addWidget(self._saved_lbl)
        hdr.addStretch(1)
        hdr.addWidget(back_btn)
        root.addLayout(hdr)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea { background:transparent; border:none; }")

        container = QWidget()
        container.setStyleSheet("background:transparent;")
        cl = QVBoxLayout(container)
        cl.setContentsMargins(2, 2, 6, 8)
        cl.setSpacing(10)

        # ---- Category 1: Dynamic Dock ----
        dock_card = _card_frame()
        dl = QVBoxLayout(dock_card)
        dl.setContentsMargins(12, 10, 12, 12)
        dl.setSpacing(8)
        dl.addWidget(_section_title("DYNAMIC DOCK"))
        dl.addWidget(_hint_label("Tuck Infinity to a glowing screen-edge bar when idle. Hover to open the Mini-HUD, click the box to expand."))

        self._dock_enabled_chk = QCheckBox("Enable Dynamic Edge Dock")
        self._dock_enabled_chk.setStyleSheet(_checkbox_style())
        self._dock_enabled_chk.setCursor(Qt.CursorShape.PointingHandCursor)
        self._dock_enabled_chk.toggled.connect(lambda _v=False: self._emit_live())
        dl.addWidget(self._dock_enabled_chk)

        self._auto_hide_chk = QCheckBox("Auto-hide Full GUI when clicking outside (when idle)")
        self._auto_hide_chk.setStyleSheet(_checkbox_style())
        self._auto_hide_chk.setCursor(Qt.CursorShape.PointingHandCursor)
        self._auto_hide_chk.toggled.connect(lambda _v=False: self._emit_live())
        dl.addWidget(self._auto_hide_chk)

        edge_row = QHBoxLayout()
        edge_row.setSpacing(6)
        edge_lbl = QLabel("Dock Edge:")
        edge_lbl.setStyleSheet(f"color:{TXT}; font-size:9pt; font-weight:600; background:transparent; border:none;")
        edge_row.addWidget(edge_lbl)
        edge_row.addStretch(1)
        for edge_key, edge_text in (("top", "Top"), ("left", "Left"), ("right", "Right")):
            b = QPushButton(edge_text)
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFixedHeight(28)
            b.setMinimumWidth(68)
            b.clicked.connect(lambda _c=False, k=edge_key: self._select_edge(k))
            self._edge_buttons[edge_key] = b
            edge_row.addWidget(b)
        dl.addLayout(edge_row)

        pos_row = QHBoxLayout()
        pos_row.setSpacing(6)
        pos_lbl = QLabel("Position:")
        pos_lbl.setStyleSheet(f"color:{TXT}; font-size:9pt; font-weight:600; background:transparent; border:none;")
        pos_row.addWidget(pos_lbl)
        pos_row.addStretch(1)
        for pkey, ptext in (("start", "Left"), ("center", "Center"), ("end", "Right")):
            pb = QPushButton(ptext)
            pb.setCheckable(True)
            pb.setCursor(Qt.CursorShape.PointingHandCursor)
            pb.setFixedHeight(26)
            pb.setMinimumWidth(68)
            pb.clicked.connect(lambda _c=False, k=pkey: self._select_pos_preset(k))
            self._pos_buttons[pkey] = pb
            pos_row.addWidget(pb)
        dl.addLayout(pos_row)
        dl.addWidget(_hint_label("Tip: Drag the idle edge bar (or Mini-HUD top header) to slide it anywhere along the edge."))

        self._bezel_push_chk = QCheckBox("Require screen-edge push to open on hover (avoids browser tabs)")
        self._bezel_push_chk.setStyleSheet(_checkbox_style())
        self._bezel_push_chk.setCursor(Qt.CursorShape.PointingHandCursor)
        self._bezel_push_chk.toggled.connect(lambda _v=False: self._emit_live())
        dl.addWidget(self._bezel_push_chk)

        delay_row = QHBoxLayout()
        delay_row.setSpacing(6)
        delay_lbl = QLabel("Hover Delay:")
        delay_lbl.setStyleSheet(f"color:{TXT}; font-size:9pt; font-weight:600; background:transparent; border:none;")
        delay_row.addWidget(delay_lbl)
        delay_row.addStretch(1)
        for ms in (200, 350, 500, 700):
            db = QPushButton(f"{ms}ms")
            db.setCheckable(True)
            db.setCursor(Qt.CursorShape.PointingHandCursor)
            db.setFixedHeight(26)
            db.setMinimumWidth(52)
            db.clicked.connect(lambda _c=False, v=ms: self._select_hover_delay(v))
            self._delay_buttons[ms] = db
            delay_row.addWidget(db)
        dl.addLayout(delay_row)

        w_lbl = QLabel("Mini-HUD Widgets (switch with ◀ / ▶):")
        w_lbl.setStyleSheet(f"color:{TXT}; font-size:8.8pt; font-weight:600; background:transparent; border:none; margin-top:4px;")
        dl.addWidget(w_lbl)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(6)
        for idx, wid in enumerate(ALL_WIDGET_IDS):
            chk = QCheckBox(_WIDGET_LABELS.get(wid, wid.title()))
            chk.setStyleSheet(_checkbox_style())
            chk.setCursor(Qt.CursorShape.PointingHandCursor)
            chk.toggled.connect(lambda _v=False, w=wid: self._on_widget_toggled(w))
            self._widget_checks[wid] = chk
            grid.addWidget(chk, idx // 2, idx % 2)
        dl.addLayout(grid)

        weather_row = QHBoxLayout()
        weather_row.setSpacing(6)
        wcity_lbl = QLabel("Weather City:")
        wcity_lbl.setStyleSheet(f"color:{TXT}; font-size:8.6pt; font-weight:600; background:transparent; border:none;")
        self._weather_city_edit = QLineEdit()
        self._weather_city_edit.setPlaceholderText("Auto-detect location (or type a city, e.g. Kolkata)")
        self._weather_city_edit.setStyleSheet(_line_edit_style())
        self._weather_city_edit.editingFinished.connect(lambda: self._emit_live(show_toast="Weather location updated"))
        weather_row.addWidget(wcity_lbl)
        weather_row.addWidget(self._weather_city_edit, 1)
        dl.addLayout(weather_row)

        dock_now_row = QHBoxLayout()
        dock_now_row.addStretch(1)
        dock_now_btn = QPushButton("Hide to Dock Now")
        dock_now_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        dock_now_btn.setStyleSheet(_action_btn_style())
        dock_now_btn.clicked.connect(lambda _c=False: self._dock_now())
        dock_now_row.addWidget(dock_now_btn)
        dl.addLayout(dock_now_row)

        cl.addWidget(dock_card)

        # ---- Category 2: Pinned Apps ----
        apps_card = _card_frame()
        al = QVBoxLayout(apps_card)
        al.setContentsMargins(12, 10, 12, 12)
        al.setSpacing(8)
        al.addWidget(_section_title("PINNED APPS (MINI-HUD)"))
        al.addWidget(_hint_label("Choose 2 apps to launch with one click from the Mini-HUD. Pick an .exe/.lnk file or type a command like notepad.exe, calc.exe, code, chrome, wt."))

        for slot in range(2):
            slot_lbl = QLabel(f"App Slot {slot + 1}")
            slot_lbl.setStyleSheet(f"color:{ACCENT_VIOLET}; font-size:8.8pt; font-weight:700; background:transparent; border:none;")
            al.addWidget(slot_lbl)

            name_edit = QLineEdit()
            name_edit.setPlaceholderText("Display Name (e.g. VS Code)")
            name_edit.setStyleSheet(_line_edit_style())
            name_edit.editingFinished.connect(self._emit_live)

            path_edit = QLineEdit()
            path_edit.setPlaceholderText("App path or command (e.g. C:\\...\\app.exe or code)")
            path_edit.setStyleSheet(_line_edit_style())
            path_edit.editingFinished.connect(self._emit_live)

            row1 = QHBoxLayout()
            row1.setSpacing(6)
            row1.addWidget(name_edit, 1)

            browse_btn = QPushButton("Browse…")
            browse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            browse_btn.setStyleSheet(_action_btn_style())
            browse_btn.clicked.connect(lambda _c=False, s=slot: self._browse_app(s))

            test_btn = QPushButton("Test")
            test_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            test_btn.setStyleSheet(_action_btn_style())
            test_btn.clicked.connect(lambda _c=False, s=slot: self._test_app(s))

            row1.addWidget(browse_btn)
            row1.addWidget(test_btn)
            al.addLayout(row1)
            al.addWidget(path_edit)

            self._app_edits.append((name_edit, path_edit))

        cl.addWidget(apps_card)

        # ---- Category 3: Window & Automation ----
        gen_card = _card_frame()
        gl = QVBoxLayout(gen_card)
        gl.setContentsMargins(12, 10, 12, 12)
        gl.setSpacing(8)
        gl.addWidget(_section_title("WINDOW & AUTOMATION"))

        self._click_through_chk = QCheckBox("Click-through during mouse/screen tools")
        self._click_through_chk.setStyleSheet(_checkbox_style())
        self._click_through_chk.setCursor(Qt.CursorShape.PointingHandCursor)
        self._click_through_chk.toggled.connect(lambda _v=False: self._emit_live())
        gl.addWidget(self._click_through_chk)
        gl.addWidget(_hint_label("Lets Infinity click windows behind the overlay during screen automation while keeping the Stop button clickable."))

        bottom_row = QHBoxLayout()
        reset_btn = QPushButton("Reset Defaults")
        reset_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        reset_btn.setStyleSheet(_action_btn_style(danger=True))
        reset_btn.clicked.connect(lambda _c=False: self._reset_defaults())
        bottom_row.addWidget(reset_btn)
        bottom_row.addStretch(1)
        save_btn = QPushButton("Save Changes")
        save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        save_btn.setStyleSheet(_action_btn_style(primary=True))
        save_btn.clicked.connect(lambda _c=False: self._emit_live(show_toast="Saved"))
        bottom_row.addWidget(save_btn)
        gl.addLayout(bottom_row)

        cl.addWidget(gen_card)
        cl.addStretch(1)

        scroll.setWidget(container)
        root.addWidget(scroll, 1)

    @staticmethod
    def _pill_style(selected: bool) -> str:
        if selected:
            return (
                "QPushButton { background:qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #06b6d4,stop:1 #6366f1); "
                "border:1px solid #67e8f9; border-radius:9px; color:#fff; font-size:8.6pt; font-weight:700; padding:2px 8px; }"
            )
        return (
            "QPushButton { background:rgba(20,34,76,170); border:1px solid rgba(56,189,248,90); "
            "border-radius:9px; color:#94a3b8; font-size:8.6pt; font-weight:600; padding:2px 8px; }"
            "QPushButton:hover { color:#fff; border-color:#22d3ee; }"
        )

    def _style_edge_buttons(self, active_edge: str) -> None:
        for k, btn in self._edge_buttons.items():
            sel = k == active_edge
            btn.setChecked(sel)
            btn.setStyleSheet(self._pill_style(sel))
        # Update Position button labels for Top (Left/Center/Right) vs Side (Top/Center/Bottom)
        if active_edge == "top":
            lbls = {"start": "Left", "center": "Center", "end": "Right"}
        else:
            lbls = {"start": "Top", "center": "Center", "end": "Bottom"}
        for pk, txt in lbls.items():
            if pk in self._pos_buttons:
                self._pos_buttons[pk].setText(txt)

    def _style_pos_buttons(self, offset: float) -> None:
        active = "start" if offset <= 0.28 else ("end" if offset >= 0.72 else "center")
        for k, btn in self._pos_buttons.items():
            sel = k == active
            btn.setChecked(sel)
            btn.setStyleSheet(self._pill_style(sel))

    def _style_delay_buttons(self, delay_ms: int) -> None:
        # Highlight nearest preset pill
        nearest = min(self._delay_buttons.keys(), key=lambda v: abs(v - delay_ms))
        for ms, btn in self._delay_buttons.items():
            sel = ms == nearest
            btn.setChecked(sel)
            btn.setStyleSheet(self._pill_style(sel))

    def load_from(self, cfg: dict[str, Any]) -> None:
        self._building = True
        self._cfg = copy.deepcopy(cfg)
        self._dock_enabled_chk.setChecked(bool(cfg.get("dock_enabled", True)))
        self._auto_hide_chk.setChecked(bool(cfg.get("auto_hide_on_blur", True)))
        self._bezel_push_chk.setChecked(bool(cfg.get("bezel_push_only", True)))
        self._click_through_chk.setChecked(bool(cfg.get("click_through_automation", True)))
        self._weather_city_edit.setText(str(cfg.get("weather_city", "")))
        self._style_edge_buttons(str(cfg.get("dock_edge", "top")))
        self._style_pos_buttons(float(cfg.get("dock_offset", 0.85)))
        self._style_delay_buttons(int(cfg.get("hover_delay_ms", 350)))

        enabled = set(cfg.get("enabled_widgets", ALL_WIDGET_IDS))
        for wid, chk in self._widget_checks.items():
            chk.setChecked(wid in enabled)

        apps = cfg.get("pinned_apps", [])
        for i, (ne, pe) in enumerate(self._app_edits):
            item = apps[i] if i < len(apps) and isinstance(apps[i], dict) else {}
            ne.setText(str(item.get("name", "")))
            pe.setText(str(item.get("path", "")))
        self._building = False

    def _select_edge(self, edge: str) -> None:
        self._cfg["dock_edge"] = edge
        self._style_edge_buttons(edge)
        self._style_pos_buttons(float(self._cfg.get("dock_offset", 0.85)))
        self._emit_live(show_toast=f"Dock edge: {edge.title()}")

    def _select_pos_preset(self, preset: str) -> None:
        val = {"start": 0.12, "center": 0.50, "end": 0.85}.get(preset, 0.85)
        self._cfg["dock_offset"] = val
        self._style_pos_buttons(val)
        lbl = self._pos_buttons[preset].text()
        self._emit_live(show_toast=f"Position: {lbl}")

    def _select_hover_delay(self, ms: int) -> None:
        self._cfg["hover_delay_ms"] = int(ms)
        self._style_delay_buttons(int(ms))
        self._emit_live(show_toast=f"Hover delay: {ms}ms")

    def _on_widget_toggled(self, wid: str) -> None:
        if self._building:
            return
        checked = [w for w in ALL_WIDGET_IDS if self._widget_checks[w].isChecked()]
        if not checked:
            self._building = True
            self._widget_checks[wid].setChecked(True)
            self._building = False
            self._flash_status("Keep at least 1 widget enabled", error=True)
            return
        self._emit_live()

    def _collect(self) -> dict[str, Any]:
        cfg = copy.deepcopy(self._cfg)
        cfg["dock_enabled"] = self._dock_enabled_chk.isChecked()
        cfg["auto_hide_on_blur"] = self._auto_hide_chk.isChecked()
        cfg["bezel_push_only"] = self._bezel_push_chk.isChecked()
        cfg["click_through_automation"] = self._click_through_chk.isChecked()
        cfg["enabled_widgets"] = [w for w in ALL_WIDGET_IDS if self._widget_checks[w].isChecked()]
        cfg["weather_city"] = self._weather_city_edit.text().strip()
        apps = []
        for idx, (ne, pe) in enumerate(self._app_edits):
            apps.append({
                "name": ne.text().strip() or f"App {idx + 1}",
                "path": pe.text().strip(),
            })
        cfg["pinned_apps"] = apps
        return cfg

    def _emit_live(self, show_toast: str = "") -> None:
        if self._building:
            return
        saved = save_settings(self._collect())
        self._cfg = saved
        self.settingsChanged.emit(copy.deepcopy(saved))
        if show_toast:
            self._flash_status(show_toast)

    def _save_and_back(self) -> None:
        self._emit_live()
        self.backRequested.emit()

    def _dock_now(self) -> None:
        self._emit_live()
        self.backRequested.emit()
        self.dockNowRequested.emit()

    def _browse_app(self, slot: int) -> None:
        ne, pe = self._app_edits[slot]
        self.modalStateChanged.emit(True)
        try:
            start_dir = os.path.dirname(pe.text().strip()) if os.path.exists(pe.text().strip()) else os.path.expanduser("~")
            path, _ = QFileDialog.getOpenFileName(
                self,
                f"Select Pinned App {slot + 1}",
                start_dir,
                "Applications (*.exe *.lnk *.bat *.cmd);;All Files (*)",
            )
        finally:
            self.modalStateChanged.emit(False)
        if path:
            pe.setText(path)
            if not ne.text().strip() or ne.text().strip() in ("Notepad", "Calculator", f"App {slot + 1}"):
                stem = os.path.splitext(os.path.basename(path))[0]
                if stem:
                    ne.setText(stem[:24])
            self._emit_live(show_toast=f"Pinned App {slot + 1} updated")

    def _test_app(self, slot: int) -> None:
        _, pe = self._app_edits[slot]
        ok, msg = launch_app(pe.text())
        self._flash_status(msg if ok else f"Launch failed: {msg[:36]}", error=not ok)

    def _reset_defaults(self) -> None:
        fresh = reset_settings()
        self.load_from(fresh)
        self.settingsChanged.emit(copy.deepcopy(fresh))
        self._flash_status("Reset to defaults")

    def _flash_status(self, text: str, error: bool = False) -> None:
        col = ROSE if error else EMERALD
        self._saved_lbl.setStyleSheet(f"color:{col}; font-size:8.5pt; font-weight:600;")
        self._saved_lbl.setText(f"· {text}")
        QTimer.singleShot(2200, lambda: self._saved_lbl.setText(""))
