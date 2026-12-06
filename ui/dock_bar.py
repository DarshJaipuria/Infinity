"""Dynamic Edge Dock (Peek bar + Hover Mini-HUD) for Infinity.

States:
  * ``peek`` - Thin glowing accent pill tucked flush against the chosen screen boundary
               (Top by default; Left or Right configurable in Settings).
  * ``mini`` - Compact glass HUD that slides out smoothly on hover, displaying:
               - Live clock & Infinity status dot
               - Single-widget carousel with ◀ / ▶ switcher (Timer, Stopwatch, Battery, CPU/RAM/GPU, Pinned Apps)
               - Clickable "Ask Infinity..." bar that expands into the full GlassWindow
"""
from __future__ import annotations

import copy
import math
import time
from typing import Any, Optional

from PyQt6.QtCore import (
    QEasingCurve,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    Qt,
    QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QCursor,
    QFont,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QRadialGradient,
)
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ui.mini_widgets import MiniWidget, WIDGET_CLASSES, _mini_btn_style, _play_timer_chime
from ui.settings_store import ALL_WIDGET_IDS, save_settings

CYAN = "#22d3ee"
CYAN_GLOW = "#67e8f9"
ACCENT_VIOLET = "#a78bfa"
TXT = "#e2e8f0"
MUTED = "#94a3b8"
ROSE = "#fb7185"
AMBER = "#fbbf24"
EMERALD = "#34d399"


class _StatusDot(QWidget):
    """Tiny glowing orb reflecting Infinity's live state (idle / working / generating)."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._state = "idle"
        self.setFixedSize(14, 14)

    def set_state(self, state: str) -> None:
        if state != self._state:
            self._state = state
            self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = QPointF(self.width() / 2.0, self.height() / 2.0)
        if self._state == "working":
            core, glow = QColor(ROSE), QColor(251, 113, 133, 140)
        elif self._state == "generating":
            core, glow = QColor(AMBER), QColor(251, 191, 36, 140)
        else:
            core, glow = QColor(CYAN), QColor(34, 211, 238, 130)

        rg = QRadialGradient(c, 7.0)
        rg.setColorAt(0.0, glow)
        rg.setColorAt(1.0, QColor(0, 0, 0, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(rg))
        p.drawEllipse(c, 7.0, 7.0)
        p.setBrush(QBrush(core))
        p.drawEllipse(c, 3.6, 3.6)


class _DockIconButton(QPushButton):
    """Compact icon button that paints crisp vector glyphs so Qt padding/fonts never clip them."""

    def __init__(self, kind: str, parent: Optional[QWidget] = None) -> None:
        super().__init__("", parent)
        self._kind = kind
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet(
            "QPushButton { background:rgba(30,48,98,155); border:1px solid rgba(56,189,248,105); "
            "border-radius:7px; padding:0px; margin:0px; }"
            "QPushButton:hover { background:rgba(34,211,238,145); border-color:#67e8f9; }"
            "QPushButton:disabled { background:rgba(20,30,62,90); border-color:rgba(56,189,248,40); }"
        )

    def paintEvent(self, e) -> None:
        super().paintEvent(e)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = QRectF(self.rect()).center()
        k = min(self.width(), self.height()) * 0.27
        if not self.isEnabled():
            col = QColor(148, 163, 184, 90)
        elif self.underMouse():
            col = QColor("#ffffff")
        else:
            col = QColor("#e2e8f0")

        if self._kind == "prev":
            poly = QPolygonF([
                QPointF(c.x() - k * 0.72, c.y()),
                QPointF(c.x() + k * 0.62, c.y() - k * 0.85),
                QPointF(c.x() + k * 0.62, c.y() + k * 0.85),
            ])
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(col))
            p.drawPolygon(poly)
        elif self._kind == "next":
            poly = QPolygonF([
                QPointF(c.x() + k * 0.72, c.y()),
                QPointF(c.x() - k * 0.62, c.y() - k * 0.85),
                QPointF(c.x() - k * 0.62, c.y() + k * 0.85),
            ])
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(col))
            p.drawPolygon(poly)
        elif self._kind == "settings":
            p.setPen(QPen(col, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.setBrush(Qt.BrushStyle.NoBrush)
            r_in = k * 0.52
            r_out = k * 1.02
            p.drawEllipse(c, r_in, r_in)
            for i in range(6):
                a = i * (math.pi / 3.0)
                p.drawLine(
                    QPointF(c.x() + math.cos(a) * r_in, c.y() + math.sin(a) * r_in),
                    QPointF(c.x() + math.cos(a) * r_out, c.y() + math.sin(a) * r_out),
                )
        elif self._kind == "expand":
            p.setPen(QPen(col, 1.55, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            # Diagonal double arrow (bottom-left to top-right)
            d = k * 0.85
            ah = k * 0.55
            p.drawLine(QPointF(c.x() - d, c.y() + d), QPointF(c.x() + d, c.y() - d))
            # Top-right arrowhead
            p.drawLine(QPointF(c.x() + d - ah, c.y() - d), QPointF(c.x() + d, c.y() - d))
            p.drawLine(QPointF(c.x() + d, c.y() - d), QPointF(c.x() + d, c.y() - d + ah))
            # Bottom-left arrowhead
            p.drawLine(QPointF(c.x() - d + ah, c.y() + d), QPointF(c.x() - d, c.y() + d))
            p.drawLine(QPointF(c.x() - d, c.y() + d), QPointF(c.x() - d, c.y() + d - ah))


class DockBar(QWidget):
    """Edge-docked Peek pill that expands into a compact Mini-HUD on hover."""

    expandRequested = pyqtSignal(bool)   # open_settings: bool
    settingsUpdated = pyqtSignal(dict)
    snoozeRequested = pyqtSignal(str, int)  # message, minutes

    def __init__(self, settings: dict[str, Any], parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._cfg = copy.deepcopy(settings)
        self._mode = "peek"              # "peek" | "mini"
        self._hud_state = "idle"         # "idle" | "working" | "generating"
        self._status_text = "Idle"
        self._widgets_map: dict[str, MiniWidget] = {}
        self._enabled_ids: list[str] = []
        self._active_idx = 0
        self._active_widget: Optional[MiniWidget] = None
        self._anchor_screen = None

        self.setWindowTitle("Infinity Dock")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setMouseTracking(True)
        self.setMinimumSize(1, 1)
        self.setMaximumSize(16777215, 16777215)

        self._anim = QPropertyAnimation(self, b"geometry", self)
        self._anim.setDuration(190)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.finished.connect(self._on_anim_finished)

        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.setInterval(int(self._cfg.get("hover_delay_ms", 350)))
        self._hover_timer.timeout.connect(self._expand_if_hovered)

        self._bezel_watch = QTimer(self)
        self._bezel_watch.setInterval(45)
        self._bezel_watch.timeout.connect(self._check_bezel_hover)
        self._bezel_armed = False

        # Drag-along-edge state (works on both Peek bar and Mini-HUD header)
        self._drag_mode: Optional[str] = None
        self._drag_press_global = QPoint()
        self._drag_start_pos = QPoint()
        self._drag_moved = False

        self._collapse_timer = QTimer(self)
        self._collapse_timer.setSingleShot(True)
        self._collapse_timer.setInterval(420)
        self._collapse_timer.timeout.connect(self._collapse_if_outside)

        self._cursor_watch = QTimer(self)
        self._cursor_watch.setInterval(260)
        self._cursor_watch.timeout.connect(self._check_cursor_leave)

        self._media_state: dict[str, Any] = {}
        self._temp_media_jump = False
        self._active_alert: Optional[dict[str, Any]] = None
        self._alert_return_hidden = False
        self._viz_phase = 0.0
        self._viz_bars = [0.25, 0.55, 0.80, 0.45, 0.65]

        self._media_poll_timer = QTimer(self)
        self._media_poll_timer.setInterval(1600)
        self._media_poll_timer.timeout.connect(self._poll_media)

        self._viz_timer = QTimer(self)
        self._viz_timer.setInterval(42)
        self._viz_timer.timeout.connect(self._tick_peek_viz)

        self._clock_timer = QTimer(self)
        self._clock_timer.setInterval(15000)
        self._clock_timer.timeout.connect(self._tick_clock)
        self._clock_timer.start()

        self._build_ui()
        self.apply_settings(self._cfg, reposition=False)
        self._tick_clock()

    # ---- UI construction -------------------------------------------------
    def _build_ui(self) -> None:
        # Positioned manually in resizeEvent so its layout minimumSize never constrains Peek mode
        self._mini_container = QWidget(self)
        self._mini_container.setStyleSheet("background:transparent;")
        ml = QVBoxLayout(self._mini_container)
        ml.setContentsMargins(12, 10, 12, 10)
        ml.setSpacing(6)

        # Row 1: Orb + Title + Clock + Status + Settings/Expand buttons
        hdr = QHBoxLayout()
        hdr.setSpacing(6)
        self._dot = _StatusDot(self._mini_container)
        self._title_lbl = QLabel("INFINITY")
        self._title_lbl.setStyleSheet(
            f"color:{CYAN}; font-size:8.5pt; font-weight:700; letter-spacing:1.6px;"
        )
        self._clock_lbl = QLabel("")
        self._status_lbl = QLabel("Idle")
        self._status_lbl.setStyleSheet(
            "background:rgba(8,145,178,120); color:#a5f3fc; border:1px solid rgba(34,211,238,140); "
            "border-radius:8px; padding:1px 7px; font-size:7.6pt; font-weight:600;"
        )

        self._gear_btn = _DockIconButton("settings", self._mini_container)
        self._gear_btn.setToolTip("Open Infinity Settings")
        self._gear_btn.setFixedSize(26, 22)
        self._gear_btn.clicked.connect(lambda _c=False: self._request_expand(open_settings=True))

        self._expand_btn = _DockIconButton("expand", self._mini_container)
        self._expand_btn.setToolTip("Open Full Infinity GUI")
        self._expand_btn.setFixedSize(26, 22)
        self._expand_btn.clicked.connect(lambda _c=False: self._request_expand(open_settings=False))

        hdr.addWidget(self._dot)
        hdr.addWidget(self._title_lbl)
        hdr.addStretch(1)
        hdr.addWidget(self._clock_lbl)
        hdr.addSpacing(4)
        hdr.addWidget(self._status_lbl)
        hdr.addWidget(self._gear_btn)
        hdr.addWidget(self._expand_btn)
        ml.addLayout(hdr)

        # Subtle hairline divider (no separate dark box behind widgets)
        div = QFrame(self._mini_container)
        div.setFixedHeight(1)
        div.setStyleSheet("background:rgba(103,232,249,45); border:none;")
        ml.addWidget(div)

        # Row 2: Single-widget carousel placed directly on the Mini-HUD glass background
        self._wcard = QFrame(self._mini_container)
        wcard = self._wcard
        wcard.setStyleSheet("QFrame { background:transparent; border:none; }")
        wcl = QVBoxLayout(wcard)
        wcl.setContentsMargins(2, 1, 2, 2)
        wcl.setSpacing(4)

        nav = QHBoxLayout()
        nav.setSpacing(4)
        self._prev_btn = _DockIconButton("prev", wcard)
        self._prev_btn.setFixedSize(26, 20)
        self._prev_btn.setToolTip("Previous widget")
        self._prev_btn.clicked.connect(lambda _c=False: self._step_widget(-1))

        self._widget_title = QLabel("ASK INFINITY · 1/7")
        self._widget_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._widget_title.setStyleSheet(
            f"color:{ACCENT_VIOLET}; font-size:7.6pt; font-weight:700; letter-spacing:1.1px; "
            "background:transparent; border:none;"
        )

        self._next_btn = _DockIconButton("next", wcard)
        self._next_btn.setFixedSize(26, 20)
        self._next_btn.setToolTip("Next widget")
        self._next_btn.clicked.connect(lambda _c=False: self._step_widget(1))

        nav.addWidget(self._prev_btn)
        nav.addWidget(self._widget_title, 1)
        nav.addWidget(self._next_btn)
        wcl.addLayout(nav)

        self._stack = QStackedWidget(wcard)
        self._stack.setStyleSheet("background:transparent; border:none;")
        self._stack.setFixedHeight(62)
        for wid in ALL_WIDGET_IDS:
            cls = WIDGET_CLASSES[wid]
            inst = cls(settings=self._cfg, parent=self._stack)
            inst.stateChanged.connect(lambda w=wid: self._on_widget_state(w))
            if hasattr(inst, "expandRequested"):
                inst.expandRequested.connect(lambda: self._request_expand(open_settings=False))
            if hasattr(inst, "mediaChanged"):
                inst.mediaChanged.connect(self._on_media_changed)
            self._widgets_map[wid] = inst
            self._stack.addWidget(inst)
        wcl.addWidget(self._stack)
        ml.addWidget(wcard)

        # Row 2 (alt): Live Reminder / Watcher Notification Popup (replaces carousel while active)
        self._alert_card = QFrame(self._mini_container)
        self._alert_card.setStyleSheet("QFrame { background:transparent; border:none; }")
        al = QVBoxLayout(self._alert_card)
        al.setContentsMargins(2, 2, 2, 2)
        al.setSpacing(5)

        self._alert_title = QLabel("🔔 Reminder")
        self._alert_title.setStyleSheet(
            f"color:{AMBER}; font-size:9pt; font-weight:700; background:transparent; border:none;"
        )
        self._alert_body = QLabel("")
        self._alert_body.setWordWrap(True)
        self._alert_body.setMaximumHeight(36)
        self._alert_body.setStyleSheet(
            f"color:{TXT}; font-size:8.8pt; font-weight:500; background:transparent; border:none;"
        )
        al.addWidget(self._alert_title)
        al.addWidget(self._alert_body)

        ab = QHBoxLayout()
        ab.setSpacing(6)
        self._alert_snooze_btn = QPushButton("Snooze 5m")
        self._alert_snooze_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._alert_snooze_btn.setFixedHeight(24)
        self._alert_snooze_btn.setStyleSheet(_mini_btn_style())
        self._alert_snooze_btn.clicked.connect(lambda _c=False: self._snooze_alert())

        self._alert_open_btn = QPushButton("Open Chat")
        self._alert_open_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._alert_open_btn.setFixedHeight(24)
        self._alert_open_btn.setStyleSheet(_mini_btn_style())
        self._alert_open_btn.clicked.connect(lambda _c=False: self._open_from_alert())

        self._alert_dismiss_btn = QPushButton("✓ Dismiss")
        self._alert_dismiss_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._alert_dismiss_btn.setFixedHeight(24)
        self._alert_dismiss_btn.setStyleSheet(_mini_btn_style(accent=True))
        self._alert_dismiss_btn.clicked.connect(lambda _c=False: self._dismiss_alert())

        ab.addStretch(1)
        ab.addWidget(self._alert_snooze_btn)
        ab.addWidget(self._alert_open_btn)
        ab.addWidget(self._alert_dismiss_btn)
        al.addLayout(ab)

        self._alert_card.hide()
        ml.addWidget(self._alert_card)

        self._mini_container.hide()

    # ---- Public API ------------------------------------------------------
    def set_anchor_screen(self, screen) -> None:
        self._anchor_screen = screen

    def set_agent_status(self, hud_state: str, status_text: str) -> None:
        self._hud_state = hud_state or "idle"
        self._status_text = status_text or "Idle"
        self._dot.set_state(self._hud_state)
        self._status_lbl.setText(self._status_text[:14])
        if self._hud_state == "working":
            ss = ("background:rgba(225,29,72,140); color:#fecdd3; border:1px solid #fb7185; "
                  "border-radius:8px; padding:1px 7px; font-size:7.6pt; font-weight:600;")
        elif self._hud_state == "generating":
            ss = ("background:rgba(217,119,6,140); color:#fef3c7; border:1px solid #fbbf24; "
                  "border-radius:8px; padding:1px 7px; font-size:7.6pt; font-weight:600;")
        else:
            ss = ("background:rgba(8,145,178,120); color:#a5f3fc; border:1px solid rgba(34,211,238,140); "
                  "border-radius:8px; padding:1px 7px; font-size:7.6pt; font-weight:600;")
        self._status_lbl.setStyleSheet(ss)
        if self._mode == "peek":
            self.update()

    def apply_settings(self, cfg: dict[str, Any], reposition: bool = True) -> None:
        self._cfg = copy.deepcopy(cfg)
        self._hover_timer.setInterval(max(100, min(1000, int(self._cfg.get("hover_delay_ms", 350)))))
        for w in self._widgets_map.values():
            w.apply_settings(self._cfg)

        enabled = [w for w in self._cfg.get("enabled_widgets", ALL_WIDGET_IDS) if w in self._widgets_map]
        self._enabled_ids = enabled or [ALL_WIDGET_IDS[0]]
        self._active_idx = int(self._cfg.get("active_widget_index", 0)) % len(self._enabled_ids)

        multi = len(self._enabled_ids) > 1
        self._prev_btn.setEnabled(multi)
        self._next_btn.setEnabled(multi)

        self._select_current_widget(activate=(self.isVisible() and self._mode == "mini"))
        if reposition and self.isVisible():
            self._snap_geometry(animate=False)

    def _poll_media(self) -> None:
        mw = self._widgets_map.get("media")
        if mw is not None and hasattr(mw, "poll_now") and "media" in self._enabled_ids:
            mw.poll_now()

    def _sync_peek_viz_timer(self) -> None:
        should_anim = (
            self.isVisible()
            and self._mode == "peek"
            and "media" in self._enabled_ids
            and bool(self._media_state.get("active"))
            and bool(self._media_state.get("playing"))
        )
        if should_anim:
            if not self._viz_timer.isActive():
                self._viz_timer.start()
        else:
            self._viz_timer.stop()

    def _tick_peek_viz(self) -> None:
        if not (self.isVisible() and self._mode == "peek" and self._media_state.get("playing")):
            self._viz_timer.stop()
            return
        self._viz_phase += 0.27
        for i in range(len(self._viz_bars)):
            f1 = math.sin(self._viz_phase * (1.2 + i * 0.25) + i * 1.15)
            f2 = math.cos(self._viz_phase * (1.85 - i * 0.14) + i * 2.1)
            target = max(0.20, min(0.98, 0.54 + 0.28 * f1 + 0.18 * f2))
            self._viz_bars[i] += (target - self._viz_bars[i]) * 0.48
        self.update()

    def _apply_exact_geometry(self, rect: QRect) -> None:
        self.setMinimumSize(1, 1)
        self.setMaximumSize(16777215, 16777215)
        self.setGeometry(rect)

    def _enforce_peek_geometry(self) -> None:
        if (
            self.isVisible()
            and self._mode == "peek"
            and self._drag_mode is None
            and self._anim.state() != QPropertyAnimation.State.Running
        ):
            target = self._peek_rect()
            if self.geometry() != target:
                self._apply_exact_geometry(target)
                self.update()

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        if hasattr(self, "_mini_container") and self._mini_container is not None:
            self._mini_container.setGeometry(self.rect())

    def _on_media_changed(self, st: dict[str, Any]) -> None:
        self._media_state = dict(st)
        self._sync_peek_viz_timer()
        if self.isVisible() and self._mode == "peek" and self._anim.state() != QPropertyAnimation.State.Running:
            self._apply_exact_geometry(self._peek_rect())
            self.update()

    def show_notification(self, alert: dict[str, Any], return_to_hidden: bool = False) -> None:
        """Pop up a reminder or folder-watcher notification directly on the Dynamic Edge Dock."""
        self._active_alert = dict(alert or {})
        self._alert_return_hidden = bool(return_to_hidden)

        kind = str(self._active_alert.get("kind", "reminder")).lower()
        title = str(self._active_alert.get("title") or "Notification")
        body = str(self._active_alert.get("body") or "")
        snooze_ok = bool(self._active_alert.get("snooze_allowed", False))

        if kind == "reminder":
            self._alert_title.setText(f"🔔  {title}")
            self._alert_title.setStyleSheet(
                f"color:{AMBER}; font-size:9pt; font-weight:700; background:transparent; border:none;"
            )
            _play_timer_chime()
        elif kind == "watcher":
            self._alert_title.setText(f"👁  {title}")
            self._alert_title.setStyleSheet(
                f"color:{EMERALD}; font-size:9pt; font-weight:700; background:transparent; border:none;"
            )
        else:
            self._alert_title.setText(f"⏰  {title}")
            self._alert_title.setStyleSheet(
                f"color:{CYAN_GLOW}; font-size:9pt; font-weight:700; background:transparent; border:none;"
            )

        self._alert_body.setText(body[:140])
        self._alert_snooze_btn.setVisible(snooze_ok)
        self._alert_open_btn.setVisible(not snooze_ok)

        self._wcard.hide()
        self._alert_card.show()

        if not self.isVisible():
            self._mode = "peek"
            self._apply_exact_geometry(self._peek_rect())
            self.show()

        self._hover_timer.stop()
        self._bezel_watch.stop()
        self._collapse_timer.stop()
        self._mode = "mini"
        self._mini_container.show()
        self.raise_()
        self._snap_geometry(animate=True)
        self.update()

    def _clear_alert_ui(self) -> None:
        self._active_alert = None
        self._alert_card.hide()
        self._wcard.show()

    def _dismiss_alert(self) -> None:
        ret_hidden = self._alert_return_hidden
        self._alert_return_hidden = False
        self._clear_alert_ui()
        if ret_hidden:
            self.hide_dock()
        else:
            self._collapse_to_peek()

    def _snooze_alert(self) -> None:
        msg = str((self._active_alert or {}).get("body") or "Reminder")
        ret_hidden = self._alert_return_hidden
        self._alert_return_hidden = False
        self._clear_alert_ui()
        self.snoozeRequested.emit(msg, 5)
        if ret_hidden:
            self.hide_dock()
        else:
            self._collapse_to_peek()

    def _open_from_alert(self) -> None:
        self._alert_return_hidden = False
        self._clear_alert_ui()
        self._request_expand(open_settings=False)

    def show_peek(self, screen=None) -> None:
        if screen is not None:
            self._anchor_screen = screen
        self._mode = "peek"
        self._hover_timer.stop()
        self._bezel_watch.stop()
        self._bezel_armed = False
        self._drag_mode = None
        self._drag_moved = False
        self._collapse_timer.stop()
        self._cursor_watch.stop()
        self._deactivate_current_widget()
        self._mini_container.hide()
        self._anim.stop()
        target = self._peek_rect()
        self._apply_exact_geometry(target)
        self.show()
        self._apply_exact_geometry(target)
        self.raise_()
        QTimer.singleShot(0, self._enforce_peek_geometry)
        if "media" in self._enabled_ids:
            self._poll_media()
            if not self._media_poll_timer.isActive():
                self._media_poll_timer.start()
        self._sync_peek_viz_timer()
        self.update()

    def hide_dock(self) -> None:
        self._hover_timer.stop()
        self._bezel_watch.stop()
        self._bezel_armed = False
        self._drag_mode = None
        self._drag_moved = False
        self._collapse_timer.stop()
        self._cursor_watch.stop()
        self._media_poll_timer.stop()
        self._viz_timer.stop()
        self._anim.stop()
        self._deactivate_current_widget()
        self._mode = "peek"
        self._mini_container.hide()
        self._apply_exact_geometry(self._peek_rect())
        self.hide()

    def shutdown(self) -> None:
        self._clock_timer.stop()
        self._hover_timer.stop()
        self._bezel_watch.stop()
        self._bezel_armed = False
        self._drag_mode = None
        self._drag_moved = False
        self._collapse_timer.stop()
        self._cursor_watch.stop()
        self._media_poll_timer.stop()
        self._viz_timer.stop()
        for w in self._widgets_map.values():
            w.shutdown()

    # ---- Geometry computation --------------------------------------------
    def _screen(self):
        return self._anchor_screen or QApplication.primaryScreen()

    def _edge(self) -> str:
        e = str(self._cfg.get("dock_edge", "top")).lower()
        return e if e in ("top", "left", "right") else "top"

    def _offset(self) -> float:
        try:
            v = float(self._cfg.get("dock_offset", 0.85))
        except (TypeError, ValueError):
            v = 0.85
        return max(0.0, min(1.0, v))

    def _bezel_push_only(self) -> bool:
        return bool(self._cfg.get("bezel_push_only", True))

    def _peek_badge(self) -> str:
        timer_w = self._widgets_map.get("timer")
        return timer_w.peek_badge() if timer_w is not None else ""

    def _has_peek_media(self) -> bool:
        return (
            "media" in self._enabled_ids
            and bool(self._media_state.get("active"))
            and bool(self._media_state.get("playing"))
        )

    def _is_idle_sleek(self) -> bool:
        return self._mode == "peek" and not self._has_peek_media() and not bool(self._peek_badge())

    def _peek_media_text(self) -> str:
        st = self._media_state
        title = str(st.get("title") or "").strip()
        src = str(st.get("source") or "").strip()
        if title and src and src.lower() not in title.lower():
            return f"{title} · {src}"
        return title or src or "Now Playing"

    def _peek_rect(self) -> QRect:
        scr = self._screen().geometry()
        avail = self._screen().availableGeometry()
        edge = self._edge()
        offset = self._offset()
        badge = self._peek_badge()
        has_media = self._has_peek_media()

        if edge == "top":
            if has_media:
                text = self._peek_media_text()
                if badge:
                    text = f"{text} · ⏱ {badge}"
                est_w = 52 + len(text) * 6.8
                w = max(210, min(350, int(round(est_w))))
                h = 28
            elif badge:
                w, h = 176, 24
            else:
                # Slim 8px top-bezel bar stays above browser tab click targets
                w, h = 142, 8
            margin_x = 12
            usable_x = max(0, scr.width() - w - 2 * margin_x)
            x = scr.left() + margin_x + int(round(usable_x * offset))
            y = scr.top()
            return QRect(x, y, w, h)

        # Left or right edge
        w, h = (20, 152) if has_media else (8, 142)
        margin_y = 12
        usable_y = max(0, avail.height() - h - 2 * margin_y)
        y = avail.top() + margin_y + int(round(usable_y * offset))
        if edge == "left":
            x = scr.left()
        else:
            x = scr.right() - w + 1
        return QRect(x, y, w, h)

    def _mini_rect(self) -> QRect:
        scr = self._screen().geometry()
        avail = self._screen().availableGeometry()
        edge = self._edge()
        peek_r = self._peek_rect()
        w, h = 404, 134
        margin = 6
        if edge == "top":
            raw_x = peek_r.center().x() - w // 2
            x = max(scr.left() + margin, min(scr.right() - w - margin + 1, raw_x))
            y = scr.top() + margin
        elif edge == "left":
            x = scr.left() + margin
            raw_y = peek_r.center().y() - h // 2
            y = max(avail.top() + margin, min(avail.bottom() - h - margin + 1, raw_y))
        else:  # right
            x = scr.right() - w - margin + 1
            raw_y = peek_r.center().y() - h // 2
            y = max(avail.top() + margin, min(avail.bottom() - h - margin + 1, raw_y))
        return QRect(x, y, w, h)

    def _snap_geometry(self, animate: bool = True) -> None:
        target = self._mini_rect() if self._mode == "mini" else self._peek_rect()
        if not animate:
            self._anim.stop()
            self._apply_exact_geometry(target)
            if self._mode == "mini":
                self._mini_container.setGeometry(self.rect())
                self._mini_container.show()
            else:
                self._mini_container.hide()
            self.update()
            return
        self._anim.stop()
        self.setMinimumSize(1, 1)
        self.setMaximumSize(16777215, 16777215)
        self._anim.setStartValue(self.geometry())
        self._anim.setEndValue(target)
        self._anim.start()

    def _on_anim_finished(self) -> None:
        if self._mode == "mini":
            self._mini_container.setGeometry(self.rect())
            self._mini_container.show()
            self._activate_current_widget()
            self._cursor_watch.start()
        else:
            self._mini_container.hide()
            self._apply_exact_geometry(self._peek_rect())
            self._deactivate_current_widget()
            self._cursor_watch.stop()
        self._sync_peek_viz_timer()
        self.update()

    # ---- Hover, bezel-push & drag-along-edge logic -----------------------
    def _cursor_at_bezel(self, pos: QPoint) -> bool:
        """True only when cursor is pushed within 3 px of the docked screen edge."""
        scr = self._screen().geometry()
        edge = self._edge()
        if edge == "top":
            return pos.y() <= scr.top() + 3
        if edge == "left":
            return pos.x() <= scr.left() + 3
        return pos.x() >= scr.right() - 3

    def _set_bezel_armed(self, armed: bool) -> None:
        armed = bool(armed)
        if armed != self._bezel_armed:
            self._bezel_armed = armed
            if self._mode == "peek":
                self.update()

    def _check_bezel_hover(self) -> None:
        if self._mode != "peek" or not self.isVisible() or self._drag_mode is not None:
            self._bezel_watch.stop()
            self._hover_timer.stop()
            self._set_bezel_armed(False)
            return

        pos = QCursor.pos()
        if not self.frameGeometry().adjusted(-4, -4, 4, 4).contains(pos):
            self._bezel_watch.stop()
            self._hover_timer.stop()
            self._set_bezel_armed(False)
            return

        need_bezel = self._bezel_push_only() and self._is_idle_sleek()
        if (not need_bezel) or self._cursor_at_bezel(pos):
            self._set_bezel_armed(True)
            if not self._hover_timer.isActive():
                self._hover_timer.start()
        else:
            self._set_bezel_armed(False)
            self._hover_timer.stop()

    def _expand_to_mini(self) -> None:
        if self._mode == "mini":
            return
        self._hover_timer.stop()
        self._bezel_watch.stop()
        self._set_bezel_armed(False)
        # When hovering over the live Media Visualizer pill, open directly onto the Media Player;
        # when media is not playing, restore the user's normal widget if we had jumped temporarily.
        if self._has_peek_media() and "media" in self._enabled_ids:
            media_idx = self._enabled_ids.index("media")
            if self._active_idx != media_idx:
                self._temp_media_jump = True
                self._active_idx = media_idx
                self._select_current_widget(activate=False)
        elif self._temp_media_jump:
            self._temp_media_jump = False
            self._active_idx = int(self._cfg.get("active_widget_index", 0)) % len(self._enabled_ids)
            self._select_current_widget(activate=False)
        self._mode = "mini"
        self._collapse_timer.stop()
        self._viz_timer.stop()
        self._mini_container.hide()
        self.raise_()
        self._snap_geometry(animate=True)

    def _is_locked_open(self) -> bool:
        return (
            self._drag_mode is not None
            or self._active_alert is not None
            or any(w.is_alerting() or w.is_editing() for w in self._widgets_map.values())
        )

    def _collapse_to_peek(self) -> None:
        if self._mode == "peek":
            return
        if self._is_locked_open():
            return
        self._mode = "peek"
        self._hover_timer.stop()
        self._bezel_watch.stop()
        self._set_bezel_armed(False)
        self._cursor_watch.stop()
        self._deactivate_current_widget()
        self._mini_container.hide()
        self._snap_geometry(animate=True)

    def _expand_if_hovered(self) -> None:
        if self._mode != "peek" or not self.isVisible() or self._drag_mode is not None:
            return
        pos = QCursor.pos()
        if not self.frameGeometry().adjusted(-6, -6, 6, 6).contains(pos):
            self._set_bezel_armed(False)
            return
        if self._bezel_push_only() and self._is_idle_sleek() and not self._cursor_at_bezel(pos):
            self._set_bezel_armed(False)
            return
        self._expand_to_mini()

    def _collapse_if_outside(self) -> None:
        if self._mode != "mini" or not self.isVisible() or self._is_locked_open():
            return
        pos = QCursor.pos()
        if not self.frameGeometry().adjusted(-12, -12, 12, 12).contains(pos):
            self._collapse_to_peek()

    def _check_cursor_leave(self) -> None:
        if self._mode != "mini" or not self.isVisible():
            self._cursor_watch.stop()
            return
        if self._is_locked_open():
            self._collapse_timer.stop()
            return
        pos = QCursor.pos()
        inside = self.frameGeometry().adjusted(-12, -12, 12, 12).contains(pos)
        if inside:
            self._collapse_timer.stop()
        elif not self._collapse_timer.isActive():
            self._collapse_timer.start()

    def enterEvent(self, e) -> None:
        self._collapse_timer.stop()
        if self._mode == "peek" and self._drag_mode is None:
            if self._bezel_push_only() and self._is_idle_sleek():
                self._check_bezel_hover()
                if not self._bezel_watch.isActive():
                    self._bezel_watch.start()
            else:
                self._set_bezel_armed(True)
                self._hover_timer.start()
        super().enterEvent(e)

    def leaveEvent(self, e) -> None:
        self._hover_timer.stop()
        self._bezel_watch.stop()
        self._set_bezel_armed(False)
        if self._mode == "mini" and not self._is_locked_open():
            self._collapse_timer.start()
        super().leaveEvent(e)

    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.MouseButton.LeftButton:
            if self._mode == "peek":
                self._hover_timer.stop()
                self._bezel_watch.stop()
                self._set_bezel_armed(False)
                self._drag_mode = "peek"
                self._drag_press_global = e.globalPosition().toPoint()
                self._drag_start_pos = self.pos()
                self._drag_moved = False
                return
            if self._mode == "mini" and e.position().y() <= 38:
                self._collapse_timer.stop()
                self._drag_mode = "mini"
                self._drag_press_global = e.globalPosition().toPoint()
                self._drag_start_pos = self.pos()
                self._drag_moved = False
                return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e) -> None:
        if self._drag_mode is not None and (e.buttons() & Qt.MouseButton.LeftButton):
            gpos = e.globalPosition().toPoint()
            delta = gpos - self._drag_press_global
            edge = self._edge()
            dist = abs(delta.x()) if edge == "top" else abs(delta.y())
            if not self._drag_moved and dist >= 5:
                self._drag_moved = True
                self.setCursor(
                    Qt.CursorShape.SizeHorCursor if edge == "top" else Qt.CursorShape.SizeVerCursor
                )
            if self._drag_moved:
                scr = self._screen().geometry()
                avail = self._screen().availableGeometry()
                if edge == "top":
                    margin = 12 if self._drag_mode == "peek" else 6
                    min_x = scr.left() + margin
                    max_x = max(min_x, scr.right() - self.width() - margin + 1)
                    nx = max(min_x, min(max_x, self._drag_start_pos.x() + delta.x()))
                    self.move(nx, self.y())
                    p_min = scr.left() + 12
                    p_usable = max(1, scr.width() - 142 - 24)
                    center_x = nx + self.width() / 2.0
                    off = (center_x - 71.0 - p_min) / p_usable
                    self._cfg["dock_offset"] = round(max(0.0, min(1.0, off)), 4)
                else:
                    margin = 12 if self._drag_mode == "peek" else 6
                    min_y = avail.top() + margin
                    max_y = max(min_y, avail.bottom() - self.height() - margin + 1)
                    ny = max(min_y, min(max_y, self._drag_start_pos.y() + delta.y()))
                    self.move(self.x(), ny)
                    p_min = avail.top() + 12
                    p_usable = max(1, avail.height() - 142 - 24)
                    center_y = ny + self.height() / 2.0
                    off = (center_y - 71.0 - p_min) / p_usable
                    self._cfg["dock_offset"] = round(max(0.0, min(1.0, off)), 4)
                return
        elif self._mode == "peek" and self._bezel_push_only() and self._is_idle_sleek():
            self._check_bezel_hover()
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e) -> None:
        if self._drag_mode is not None and e.button() == Qt.MouseButton.LeftButton:
            mode = self._drag_mode
            moved = self._drag_moved
            self._drag_mode = None
            self._drag_moved = False
            self.unsetCursor()
            if moved:
                saved = save_settings(self._cfg)
                self._cfg = saved
                self.settingsUpdated.emit(copy.deepcopy(saved))
            elif mode == "peek":
                self._expand_to_mini()
            return
        super().mouseReleaseEvent(e)

    # ---- Widget carousel -------------------------------------------------
    def _select_current_widget(self, activate: bool) -> None:
        if not self._enabled_ids:
            return
        self._active_idx %= len(self._enabled_ids)
        wid = self._enabled_ids[self._active_idx]
        w = self._widgets_map[wid]
        if self._active_widget is not None and self._active_widget is not w:
            self._active_widget.on_deactivate()
        self._active_widget = w
        self._stack.setCurrentWidget(w)
        self._widget_title.setText(
            f"{w.WIDGET_ICON}  {w.WIDGET_TITLE}  ·  {self._active_idx + 1}/{len(self._enabled_ids)}"
        )
        if activate:
            w.on_activate()

    def _activate_current_widget(self) -> None:
        if self._active_widget is not None:
            self._active_widget.on_activate()

    def _deactivate_current_widget(self) -> None:
        if self._active_widget is not None:
            self._active_widget.on_deactivate()

    def _step_widget(self, delta: int) -> None:
        if len(self._enabled_ids) <= 1:
            return
        fw = QApplication.focusWidget()
        if fw is not None and self.isAncestorOf(fw):
            fw.clearFocus()
        self._temp_media_jump = False
        self._active_idx = (self._active_idx + delta) % len(self._enabled_ids)
        self._select_current_widget(activate=True)
        self._cfg["active_widget_index"] = self._active_idx
        saved = save_settings(self._cfg)
        self._cfg = saved
        self.settingsUpdated.emit(copy.deepcopy(saved))

    def _on_widget_state(self, wid: str) -> None:
        w = self._widgets_map.get(wid)
        if w is None:
            return
        if w.is_alerting():
            if wid in self._enabled_ids:
                self._active_idx = self._enabled_ids.index(wid)
                self._select_current_widget(activate=True)
            if self.isVisible() and self._mode == "peek":
                self._expand_to_mini()
        elif self.isVisible() and self._mode == "peek":
            # Resize peek pill smoothly if countdown badge appeared/changed/cleared
            self._apply_exact_geometry(self._peek_rect())
            self.update()

    def _request_expand(self, open_settings: bool = False) -> None:
        self.hide_dock()
        self.expandRequested.emit(open_settings)

    def _tick_clock(self) -> None:
        t = time.localtime()
        self._clock_lbl.setText(
            f'<span style="color:{CYAN_GLOW}; font-family:Consolas,monospace; font-size:10.5pt; font-weight:700;">'
            f'{time.strftime("%I:%M", t)}</span> '
            f'<span style="color:{ACCENT_VIOLET}; font-size:7.5pt; font-weight:600;">{time.strftime("%p", t)}</span>'
        )

    # ---- Painting --------------------------------------------------------
    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        if self._mode == "peek" and self._anim.state() != QPropertyAnimation.State.Running:
            self._paint_peek(p)
        else:
            self._paint_mini(p)

    def _accent_color(self) -> QColor:
        timer_w = self._widgets_map.get("timer")
        if timer_w is not None and timer_w.is_alerting():
            return QColor(ROSE)
        if self._hud_state == "working":
            return QColor(ROSE)
        if self._hud_state == "generating" or (timer_w is not None and timer_w.is_running()):
            return QColor(AMBER)
        return QColor(CYAN)

    def _paint_peek(self, p: QPainter) -> None:
        edge = self._edge()
        badge = self._peek_badge()
        has_media = self._has_peek_media()
        playing = bool(self._media_state.get("playing"))
        accent = self._accent_color()

        # Dynamic Island Media Visualizer Pill (top edge)
        if edge == "top" and has_media:
            rect = QRectF(4, 1, self.width() - 8, self.height() - 3)
            path = QPainterPath()
            path.addRoundedRect(rect, 11.5, 11.5)
            bg = QLinearGradient(rect.topLeft(), rect.bottomRight())
            bg.setColorAt(0.0, QColor(20, 36, 88, 255))
            bg.setColorAt(1.0, QColor(36, 26, 94, 255))
            p.setBrush(QBrush(bg))
            border = QLinearGradient(rect.topLeft(), rect.bottomRight())
            border.setColorAt(0.0, QColor(CYAN if playing else MUTED))
            border.setColorAt(1.0, QColor(ACCENT_VIOLET))
            p.setPen(QPen(QBrush(border), 1.4))
            p.drawPath(path)

            # Animated 5-bar audio visualizer on left side of the pill
            p.setPen(Qt.PenStyle.NoPen)
            vx = rect.left() + 11.0
            vy_bottom = rect.bottom() - 5.5
            max_bh = rect.height() - 10.5
            bw, gap = 2.6, 2.0
            for i, frac in enumerate(self._viz_bars):
                bh = max(3.0, max_bh * (frac if playing else 0.24))
                bx = vx + i * (bw + gap)
                by = vy_bottom - bh
                if playing:
                    g = QLinearGradient(QPointF(bx, vy_bottom), QPointF(bx, by))
                    g.setColorAt(0.0, QColor(CYAN))
                    g.setColorAt(1.0, QColor(ACCENT_VIOLET))
                    p.setBrush(QBrush(g))
                else:
                    p.setBrush(QColor(148, 163, 184, 190))
                p.drawRoundedRect(QRectF(bx, by, bw, bh), 1.3, 1.3)

            # Scrolling/elided media title + source (+ optional timer badge)
            text_left = vx + len(self._viz_bars) * (bw + gap) + 7.0
            text_rect = QRectF(text_left, rect.top(), rect.right() - text_left - 10.0, rect.height())
            f = QFont("Segoe UI", 8)
            f.setBold(True)
            p.setFont(f)
            label = self._peek_media_text()
            if badge:
                label = f"{label} · ⏱ {badge}"
            fm = QFontMetrics(f)
            elided = fm.elidedText(label, Qt.TextElideMode.ElideRight, max(40, int(text_rect.width())))
            p.setPen(QPen(QColor(CYAN_GLOW if playing else TXT)))
            p.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided)
            return

        # Vertical Dynamic Media Visualizer Pill (left / right edge)
        if edge in ("left", "right") and has_media:
            rect = QRectF(2, 6, self.width() - 4, self.height() - 12)
            path = QPainterPath()
            path.addRoundedRect(rect, 7.5, 7.5)
            p.setBrush(QColor(22, 36, 88, 255))
            p.setPen(QPen(QColor(CYAN if playing else ACCENT_VIOLET), 1.3))
            p.drawPath(path)

            p.setPen(Qt.PenStyle.NoPen)
            cy_start = rect.center().y() - 22.0
            for i, frac in enumerate(self._viz_bars):
                bw_v = max(3.5, (rect.width() - 5.0) * (frac if playing else 0.30))
                by = cy_start + i * 9.5
                bx = rect.center().x() - bw_v / 2.0
                p.setBrush(QColor(CYAN if playing else MUTED))
                p.drawRoundedRect(QRectF(bx, by, bw_v, 4.0), 2.0, 2.0)
            return

        if edge == "top" and badge:
            rect = QRectF(6, 0, self.width() - 12, self.height() - 3)
            path = QPainterPath()
            path.addRoundedRect(rect, 9.0, 9.0)
            p.setPen(QPen(accent, 1.3))
            p.setBrush(QColor(22, 36, 84, 255))
            p.drawPath(path)
            p.setPen(QPen(accent))
            f = QFont("Consolas", 8)
            f.setBold(True)
            p.setFont(f)
            p.drawText(rect, Qt.AlignmentFlag.AlignCenter, f"⏱ {badge}")
            return

        if edge == "top":
            bar = QRectF(16, 1.5, self.width() - 32, 4.2)
        elif edge == "left":
            bar = QRectF(1.5, 16, 4.2, self.height() - 32)
        else:
            bar = QRectF(self.width() - 5.7, 16, 4.2, self.height() - 32)

        # Outer glow (brightens slightly while cursor is held against the bezel)
        glow_col = QColor(CYAN_GLOW if self._bezel_armed else accent)
        glow_col.setAlpha(155 if self._bezel_armed else 65)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(glow_col)
        p.drawRoundedRect(bar.adjusted(-2.0, -1.0, 2.0, 1.0), 3.5, 3.5)

        # Crisp core pill
        grad = QLinearGradient(bar.topLeft(), bar.bottomRight())
        grad.setColorAt(0.0, QColor(CYAN_GLOW) if self._bezel_armed else accent)
        grad.setColorAt(1.0, QColor(CYAN if self._bezel_armed else ACCENT_VIOLET))
        p.setBrush(QBrush(grad))
        p.drawRoundedRect(bar, 2.1, 2.1)

    def _paint_mini(self, p: QPainter) -> None:
        M = 4
        rad = 18.0
        body = QRectF(self.rect()).adjusted(M, M, -M, -M)

        p.setPen(Qt.PenStyle.NoPen)
        for k in range(1, M + 1):
            p.setBrush(QColor(0, 0, 0, 18))
            p.drawRoundedRect(body.adjusted(-k, -k + 1, k, k + 1), rad + k, rad + k)

        path = QPainterPath()
        path.addRoundedRect(body, rad, rad)
        # 100% opaque, single seamless surface from edge to edge (no clipped bands or dark split)
        bg = QLinearGradient(body.topLeft(), body.bottomRight())
        bg.setColorAt(0.0, QColor(22, 40, 92, 255))
        bg.setColorAt(1.0, QColor(34, 28, 94, 255))
        p.fillPath(path, QBrush(bg))

        border = QLinearGradient(body.topLeft(), body.bottomRight())
        if self._active_alert is not None:
            k = str(self._active_alert.get("kind", "reminder")).lower()
            border.setColorAt(0.0, QColor(AMBER if k == "reminder" else EMERALD))
            border.setColorAt(1.0, QColor(CYAN))
        else:
            border.setColorAt(0.0, QColor(34, 211, 238, 255))
            border.setColorAt(1.0, QColor(167, 139, 250, 255))
        p.setPen(QPen(QBrush(border), 1.6))
        p.drawPath(path)
