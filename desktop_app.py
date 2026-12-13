"""
Standalone Windows Desktop & System Tray application for OPPO Enco Buds2.

Uses PySide6 for native Qt6 rendering + system tray integration and reuses
`opov1_client.EncoMonitor` for zero-dependency Windows Bluetooth RFCOMM telemetry.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import sys
import threading
import time
import winreg
from pathlib import Path
from typing import Optional

from PySide6 import QtCore, QtGui, QtNetwork, QtWidgets

from opov1_client import EQ_PRESETS, EncoMonitor

APP_NAME = "EncoBuds2Dashboard"
APP_DISPLAY_NAME = "OPPO Enco Buds2"
LOCAL_SERVER_NAME = "OPPO_Enco_Buds2_Dashboard_SingleInstance_v1"
RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"


def get_resource_path(name: str) -> Path:
    """Resolve bundled PyInstaller resource or local directory file."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base / name


def get_app_data_dir() -> Path:
    """Return persistent per-user AppData directory for cache and settings."""
    local_app = os.environ.get("LOCALAPPDATA")
    root = Path(local_app) if local_app else Path.home()
    data_dir = root / APP_NAME
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir


def format_relative_time(ts: Optional[float]) -> str:
    if not ts:
        return ""
    diff = max(0, int(time.time() - ts))
    if diff < 12:
        return "just now"
    if diff < 60:
        return f"{diff}s ago"
    mins = diff // 60
    if mins < 60:
        return f"{mins}m ago"
    hrs = mins // 60
    if hrs < 24:
        return f"{hrs}h ago"
    return f"{hrs // 24}d ago"


def set_windows_dark_titlebar(hwnd: int, dark: bool) -> None:
    """Apply native Windows 10/11 dark titlebar attribute if supported."""
    try:
        dwmapi = ctypes.WinDLL("dwmapi")
        value = ctypes.c_int(1 if dark else 0)
        # DWMWA_USE_IMMERSIVE_DARK_MODE = 20 (Win 10 20H1+ / Win 11)
        dwmapi.DwmSetWindowAttribute(
            ctypes.c_void_p(hwnd),
            ctypes.c_uint(20),
            ctypes.byref(value),
            ctypes.sizeof(value),
        )
    except Exception:
        pass


def get_startup_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --tray'
    script = Path(__file__).resolve()
    py_exe = Path(sys.executable)
    pythonw = py_exe.with_name("pythonw.exe")
    launcher = pythonw if pythonw.exists() else py_exe
    return f'"{launcher}" "{script}" --tray'


def is_startup_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_READ) as key:
            winreg.QueryValueEx(key, APP_NAME)
            return True
    except OSError:
        return False


def set_startup_enabled(enabled: bool) -> None:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, get_startup_command())
            else:
                try:
                    winreg.DeleteValue(key, APP_NAME)
                except FileNotFoundError:
                    pass
    except OSError:
        pass


class SettingsStore:
    """Simple JSON settings persistence in AppData."""

    DEFAULTS = {
        "theme": "dark",
        "mini": False,
        "minimize_to_tray": True,
        "low_battery_alerts": True,
    }

    def __init__(self, path: Path) -> None:
        self.path = path
        self.data = dict(self.DEFAULTS)
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                self.data.update(loaded)
        except Exception:
            pass

    def save(self) -> None:
        try:
            self.path.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
        except Exception:
            pass

    def get(self, key: str):
        return self.data.get(key, self.DEFAULTS.get(key))

    def set(self, key: str, value) -> None:
        self.data[key] = value
        self.save()


# ---------------------------------------------------------------------------
# Theme palette definitions
# ---------------------------------------------------------------------------

DARK_THEME = {
    "bg": "#0B0F14",
    "card": "#141A23",
    "card_border": "rgba(255, 255, 255, 0.09)",
    "surface": "rgba(255, 255, 255, 0.05)",
    "text": "#F3F6FA",
    "muted": "#8B98A8",
    "track": "#222A35",
    "accent": "#00D07B",
    "accent_soft": "rgba(0, 208, 123, 0.16)",
    "charge": "#38BDF8",
    "charge_soft": "rgba(56, 189, 248, 0.18)",
    "warn": "#F59E0B",
    "warn_soft": "rgba(245, 158, 11, 0.18)",
    "danger": "#EF4444",
    "danger_soft": "rgba(239, 68, 68, 0.18)",
    "btn_hover": "rgba(0, 208, 123, 0.18)",
}

LIGHT_THEME = {
    "bg": "#F3F6F9",
    "card": "#FFFFFF",
    "card_border": "rgba(15, 23, 42, 0.09)",
    "surface": "rgba(15, 23, 42, 0.05)",
    "text": "#0F172A",
    "muted": "#64748B",
    "track": "#E2E8F0",
    "accent": "#059669",
    "accent_soft": "rgba(5, 150, 105, 0.14)",
    "charge": "#0284C7",
    "charge_soft": "rgba(2, 132, 199, 0.15)",
    "warn": "#D97706",
    "warn_soft": "rgba(217, 119, 6, 0.15)",
    "danger": "#DC2626",
    "danger_soft": "rgba(220, 38, 38, 0.15)",
    "btn_hover": "rgba(5, 150, 105, 0.14)",
}


# ---------------------------------------------------------------------------
# Custom QPainter widgets
# ---------------------------------------------------------------------------

class RingGaugeWidget(QtWidgets.QWidget):
    """Anti-aliased circular battery gauge with custom earbud/case icon."""

    def __init__(self, part_kind: str, parent: Optional[QtWidgets.QWidget] = None) -> None:
        super().__init__(parent)
        self.part_kind = part_kind  # 'left' | 'right' | 'case'
        self.level: Optional[int] = None
        self.ring_color = QtGui.QColor("#00D07B")
        self.track_color = QtGui.QColor("#222A35")
        self.fg_color = QtGui.QColor("#F3F6FA")
        self.muted_color = QtGui.QColor("#8B98A8")
        self.mini = False
        self.setFixedSize(128, 128)

    def set_mini(self, mini: bool) -> None:
        self.mini = mini
        sz = 98 if mini else 128
        self.setFixedSize(sz, sz)
        self.update()

    def set_state(
        self,
        level: Optional[int],
        ring_color: str,
        track_color: str,
        fg_color: str,
        muted_color: str,
    ) -> None:
        self.level = level
        self.ring_color = QtGui.QColor(ring_color)
        self.track_color = QtGui.QColor(track_color)
        self.fg_color = QtGui.QColor(fg_color)
        self.muted_color = QtGui.QColor(muted_color)
        self.update()

    def _draw_hardware_glyph(self, p: QtGui.QPainter, cx: float, top_y: float, scale: float) -> None:
        p.save()
        p.translate(cx, top_y)
        p.scale(scale, scale)

        stroke = QtGui.QPen(self.fg_color, 1.9, QtCore.Qt.PenStyle.SolidLine, QtCore.Qt.PenCapStyle.RoundCap, QtCore.Qt.PenJoinStyle.RoundJoin)
        fill = QtGui.QColor(self.fg_color)
        fill.setAlpha(38)
        p.setPen(stroke)
        p.setBrush(fill)

        if self.part_kind == "left":
            # Bud head + downward stem
            path = QtGui.QPainterPath()
            path.addEllipse(QtCore.QRectF(-10, -8, 13, 12))
            path.addRoundedRect(QtCore.QRectF(-2, -3, 5, 17), 2.5, 2.5)
            p.drawPath(path)
            p.setBrush(self.fg_color)
            p.setPen(QtCore.Qt.PenStyle.NoPen)
            p.drawEllipse(QtCore.QRectF(-6.5, -4, 3.2, 3.2))
            f = QtGui.QFont("Segoe UI", 8, QtGui.QFont.Weight.Bold)
            p.setFont(f)
            p.setPen(self.muted_color)
            p.drawText(QtCore.QRectF(5, -6, 12, 14), QtCore.Qt.AlignmentFlag.AlignCenter, "L")
        elif self.part_kind == "right":
            path = QtGui.QPainterPath()
            path.addEllipse(QtCore.QRectF(-3, -8, 13, 12))
            path.addRoundedRect(QtCore.QRectF(-3, -3, 5, 17), 2.5, 2.5)
            p.drawPath(path)
            p.setBrush(self.fg_color)
            p.setPen(QtCore.Qt.PenStyle.NoPen)
            p.drawEllipse(QtCore.QRectF(3.3, -4, 3.2, 3.2))
            f = QtGui.QFont("Segoe UI", 8, QtGui.QFont.Weight.Bold)
            p.setFont(f)
            p.setPen(self.muted_color)
            p.drawText(QtCore.QRectF(-16, -6, 12, 14), QtCore.Qt.AlignmentFlag.AlignCenter, "R")
        else:
            # Pebble charging case
            rect = QtCore.QRectF(-13, -7, 26, 19)
            p.drawRoundedRect(rect, 9.0, 9.0)
            p.drawLine(QtCore.QPointF(-12.5, 1), QtCore.QPointF(12.5, 1))
            p.setBrush(self.fg_color)
            p.setPen(QtCore.Qt.PenStyle.NoPen)
            p.drawEllipse(QtCore.QRectF(-1.6, 4.5, 3.2, 3.2))

        p.restore()

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:  # noqa: N802
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)

        w, h = self.width(), self.height()
        pad = 9 if self.mini else 11
        stroke_w = 7 if self.mini else 8.5
        rect = QtCore.QRectF(pad, pad, w - 2 * pad, h - 2 * pad)

        # Track circle
        track_pen = QtGui.QPen(self.track_color, stroke_w, QtCore.Qt.PenStyle.SolidLine, QtCore.Qt.PenCapStyle.RoundCap)
        p.setPen(track_pen)
        p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        p.drawEllipse(rect)

        # Value arc
        if self.level is not None and self.level > 0:
            val = max(0, min(100, self.level))
            arc_pen = QtGui.QPen(self.ring_color, stroke_w, QtCore.Qt.PenStyle.SolidLine, QtCore.Qt.PenCapStyle.RoundCap)
            p.setPen(arc_pen)
            p.drawArc(rect, 90 * 16, int(-val * 3.6 * 16))

        # Hardware glyph
        scale = 0.85 if self.mini else 1.05
        glyph_y = h * 0.34 if self.mini else h * 0.33
        self._draw_hardware_glyph(p, w / 2.0, glyph_y, scale)

        # Percentage text
        txt = f"{self.level}%" if self.level is not None else "--%"
        font_sz = 15 if self.mini else 19
        font = QtGui.QFont("Segoe UI", font_sz, QtGui.QFont.Weight.Bold)
        p.setFont(font)
        p.setPen(self.fg_color if self.level is not None else self.muted_color)
        text_rect = QtCore.QRectF(0, h * 0.49, w, h * 0.34)
        p.drawText(text_rect, QtCore.Qt.AlignmentFlag.AlignHCenter | QtCore.Qt.AlignmentFlag.AlignVCenter, txt)


class BatteryCard(QtWidgets.QFrame):
    """Card widget for Left Bud, Right Bud, or Charging Case."""

    def __init__(self, part_kind: str, title: str, parent: Optional[QtWidgets.QWidget] = None) -> None:
        super().__init__(parent)
        self.part_kind = part_kind
        self.setObjectName("BatteryCard")

        self.root = QtWidgets.QVBoxLayout(self)
        self.root.setContentsMargins(14, 14, 14, 14)
        self.root.setSpacing(6)
        self.root.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)

        # Top bar: title + badge
        top = QtWidgets.QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 2)
        self.title_lbl = QtWidgets.QLabel(title.upper())
        self.title_lbl.setObjectName("PartTitle")
        self.badge_lbl = QtWidgets.QLabel("--")
        self.badge_lbl.setObjectName("LiveBadge")
        self.badge_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        top.addWidget(self.title_lbl)
        top.addStretch(1)
        top.addWidget(self.badge_lbl)
        self.root.addLayout(top)

        # Ring gauge
        self.ring = RingGaugeWidget(part_kind)
        ring_row = QtWidgets.QHBoxLayout()
        ring_row.addStretch(1)
        ring_row.addWidget(self.ring)
        ring_row.addStretch(1)
        self.root.addLayout(ring_row)

        # State pill
        self.state_pill = QtWidgets.QLabel("Checking...")
        self.state_pill.setObjectName("StatePill")
        self.state_pill.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        pill_row = QtWidgets.QHBoxLayout()
        pill_row.addStretch(1)
        pill_row.addWidget(self.state_pill)
        pill_row.addStretch(1)
        self.root.addLayout(pill_row)

        # Sub-meta line
        self.meta_lbl = QtWidgets.QLabel("")
        self.meta_lbl.setObjectName("MetaSub")
        self.meta_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.root.addWidget(self.meta_lbl)

    def set_mini(self, mini: bool) -> None:
        self.root.setContentsMargins(10, 10, 10, 10) if mini else self.root.setContentsMargins(14, 14, 14, 14)
        self.ring.set_mini(mini)

    def update_state(self, part: dict, theme: dict) -> None:
        level = part.get("level")
        has_level = level is not None
        live = bool(part.get("live"))
        charging = bool(part.get("charging"))
        in_case = bool(part.get("in_case"))
        last_seen = part.get("last_seen")
        state_label = part.get("state_label") or "Unknown"

        if not has_level:
            ring_color = theme["muted"]
        elif charging:
            ring_color = theme["charge"]
        elif not live:
            ring_color = theme["muted"]
        elif level <= 15:
            ring_color = theme["danger"]
        elif level <= 30:
            ring_color = theme["warn"]
        else:
            ring_color = theme["accent"]

        self.ring.set_state(level, ring_color, theme["track"], theme["text"], theme["muted"])

        # Card border highlight when charging or dim when cached
        border_col = theme["charge"] if charging else theme["card_border"]
        self.setStyleSheet(
            f"#BatteryCard {{ background: {theme['card']}; border: 1px solid {border_col}; border-radius: 18px; }}"
        )

        # Top badge
        if charging:
            badge_text = "⚡ CHARGING"
            b_bg, b_fg = theme["charge_soft"], theme["charge"]
        elif live and self.part_kind != "case" and in_case:
            badge_text = "IN CASE"
            b_bg, b_fg = theme["accent_soft"], theme["accent"]
        elif live:
            badge_text = "LIVE"
            b_bg, b_fg = theme["accent_soft"], theme["accent"]
        elif has_level:
            badge_text = "CACHED"
            b_bg, b_fg = theme["surface"], theme["muted"]
        else:
            badge_text = "OFFLINE"
            b_bg, b_fg = theme["surface"], theme["muted"]

        self.badge_lbl.setText(badge_text)
        self.badge_lbl.setStyleSheet(
            f"background: {b_bg}; color: {b_fg}; border-radius: 9px; padding: 2px 8px; font-size: 10px; font-weight: 700;"
        )

        # State pill
        if charging:
            pill_text = "⚡ In Case · Charging" if "In Case" in state_label else "⚡ Charging"
            p_bg, p_fg = theme["charge_soft"], theme["charge"]
        elif self.part_kind != "case" and in_case and live:
            if level == 100:
                pill_text = "In Case · Full"
                p_bg, p_fg = theme["accent_soft"], theme["accent"]
            else:
                pill_text = "In Case · Standby"
                p_bg, p_fg = theme["warn_soft"], theme["warn"]
        else:
            pill_text = state_label
            if has_level and level <= 15:
                p_bg, p_fg = theme["danger_soft"], theme["danger"]
            elif has_level and level <= 30:
                p_bg, p_fg = theme["warn_soft"], theme["warn"]
            else:
                p_bg, p_fg = theme["surface"], theme["text"]

        self.state_pill.setText(pill_text)
        self.state_pill.setStyleSheet(
            f"background: {p_bg}; color: {p_fg}; border-radius: 11px; padding: 4px 10px; font-size: 11.5px; font-weight: 600;"
        )

        # Sub-meta text
        if live:
            if charging:
                meta = "Receiving power"
            elif self.part_kind != "case" and in_case and level == 100:
                meta = "Fully charged (100%)"
            elif self.part_kind != "case" and in_case:
                meta = "Close lid to charge"
            elif self.part_kind == "case":
                meta = "Reading via docked bud"
            else:
                meta = "Live via RFCOMM"
        elif has_level and last_seen:
            meta = f"Last seen {format_relative_time(last_seen)}"
        elif self.part_kind == "case":
            meta = "Place a bud in open case"
        else:
            meta = "Waiting for signal"
        self.meta_lbl.setText(meta)


# ---------------------------------------------------------------------------
# Qt signal bridge & Main Window
# ---------------------------------------------------------------------------

class MonitorBridge(QtCore.QObject):
    snapshot_updated = QtCore.Signal(dict)


def build_dynamic_tray_icon(snap: dict) -> QtGui.QIcon:
    """Render a crisp 64x64 system tray icon reflecting connection & charging."""
    pm = QtGui.QPixmap(64, 64)
    pm.fill(QtCore.Qt.GlobalColor.transparent)
    p = QtGui.QPainter(pm)
    p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)

    rfcomm_ok = bool(snap.get("rfcomm_connected"))
    charging = any(snap.get(k, {}).get("charging") for k in ("left", "right", "case"))
    levels = [snap.get(k, {}).get("level") for k in ("left", "right") if snap.get(k, {}).get("live") and snap.get(k, {}).get("level") is not None]
    min_lvl = min(levels) if levels else None

    if charging:
        accent = QtGui.QColor("#38BDF8")
    elif rfcomm_ok and min_lvl is not None and min_lvl <= 15:
        accent = QtGui.QColor("#EF4444")
    elif rfcomm_ok and min_lvl is not None and min_lvl <= 30:
        accent = QtGui.QColor("#F59E0B")
    elif rfcomm_ok:
        accent = QtGui.QColor("#00D07B")
    else:
        accent = QtGui.QColor("#64748B")

    # Background circle
    p.setPen(QtGui.QPen(accent, 5))
    p.setBrush(QtGui.QColor("#0E151D"))
    p.drawRoundedRect(QtCore.QRectF(4, 4, 56, 56), 16, 16)

    # Progress arc if connected
    if min_lvl is not None:
        p.setPen(QtGui.QPen(accent, 5, QtCore.Qt.PenStyle.SolidLine, QtCore.Qt.PenCapStyle.RoundCap))
        p.drawArc(QtCore.QRectF(9, 9, 46, 46), 90 * 16, int(-min_lvl * 3.6 * 16))

    # Draw stylized twin-buds bar / text inside
    p.setPen(QtGui.QColor("#F3F6FA"))
    if min_lvl is not None:
        font = QtGui.QFont("Segoe UI", 17 if min_lvl < 100 else 14, QtGui.QFont.Weight.Bold)
        p.setFont(font)
        p.drawText(QtCore.QRectF(4, 4, 56, 56), QtCore.Qt.AlignmentFlag.AlignCenter, f"{min_lvl}")
    else:
        # Twin earbud dots when offline
        p.setBrush(QtGui.QColor("#94A3B8"))
        p.setPen(QtCore.Qt.PenStyle.NoPen)
        p.drawEllipse(QtCore.QRectF(17, 21, 11, 11))
        p.drawRoundedRect(QtCore.QRectF(23, 27, 5, 16), 2.5, 2.5)
        p.drawEllipse(QtCore.QRectF(36, 21, 11, 11))
        p.drawRoundedRect(QtCore.QRectF(36, 27, 5, 16), 2.5, 2.5)

    p.end()
    return QtGui.QIcon(pm)


class DashboardWindow(QtWidgets.QWidget):
    """Main desktop dashboard window paired with a Windows System Tray icon."""

    def __init__(self, monitor: EncoMonitor, settings: SettingsStore, start_in_tray: bool = False) -> None:
        super().__init__()
        self.monitor = monitor
        self.settings = settings
        self.last_snap: Optional[dict] = None
        self.force_quit = False
        self._low_alert_sent = {"left": False, "right": False}

        self.bridge = MonitorBridge()
        self.bridge.snapshot_updated.connect(self.apply_snapshot)
        self.monitor.subscribe(self._on_monitor_update)

        self.setWindowTitle("OPPO Enco Buds2 · Battery Dashboard")
        ico_path = get_resource_path("enco_icon.ico")
        if ico_path.exists():
            self.setWindowIcon(QtGui.QIcon(str(ico_path)))

        self._build_ui()
        self._setup_tray()
        self._setup_single_instance_server()

        # Relative-time refresh timer (every 10s)
        self.rel_timer = QtCore.QTimer(self)
        self.rel_timer.timeout.connect(self._tick_relative_times)
        self.rel_timer.start(10000)

        self._apply_theme()
        self._apply_mini_mode()
        self.apply_snapshot(self.monitor.get_snapshot())

        if not start_in_tray:
            self.show()

    def _on_monitor_update(self, snap: dict) -> None:
        self.bridge.snapshot_updated.emit(snap)

    def _setup_single_instance_server(self) -> None:
        QtNetwork.QLocalServer.removeServer(LOCAL_SERVER_NAME)
        self.local_server = QtNetwork.QLocalServer(self)
        if self.local_server.listen(LOCAL_SERVER_NAME):
            self.local_server.newConnection.connect(self._on_new_instance_connection)

    def _on_new_instance_connection(self) -> None:
        conn = self.local_server.nextPendingConnection()
        if conn:
            conn.waitForReadyRead(200)
            conn.close()
        self.restore_from_tray()

    def _build_ui(self) -> None:
        self.main_layout = QtWidgets.QVBoxLayout(self)
        self.main_layout.setContentsMargins(18, 18, 18, 18)
        self.main_layout.setSpacing(12)

        # Header Card
        self.header_frame = QtWidgets.QFrame()
        self.header_frame.setObjectName("HeaderFrame")
        hl = QtWidgets.QHBoxLayout(self.header_frame)
        hl.setContentsMargins(16, 13, 16, 13)
        hl.setSpacing(12)

        # Left brand icon
        self.brand_badge = QtWidgets.QLabel()
        self.brand_badge.setObjectName("BrandBadge")
        self.brand_badge.setFixedSize(40, 40)
        self.brand_badge.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        ico_path = get_resource_path("enco_icon.ico")
        if ico_path.exists():
            pm = QtGui.QIcon(str(ico_path)).pixmap(36, 36)
            self.brand_badge.setPixmap(pm)
        else:
            self.brand_badge.setText("🎧")
        hl.addWidget(self.brand_badge)

        title_col = QtWidgets.QVBoxLayout()
        title_col.setSpacing(2)
        self.device_lbl = QtWidgets.QLabel("OPPO Enco Buds2")
        self.device_lbl.setObjectName("DeviceTitle")
        conn_row = QtWidgets.QHBoxLayout()
        conn_row.setSpacing(7)
        self.conn_dot = QtWidgets.QLabel()
        self.conn_dot.setFixedSize(9, 9)
        self.conn_lbl = QtWidgets.QLabel("Connecting…")
        self.conn_lbl.setObjectName("ConnText")
        conn_row.addWidget(self.conn_dot)
        conn_row.addWidget(self.conn_lbl)
        conn_row.addStretch(1)
        title_col.addWidget(self.device_lbl)
        title_col.addLayout(conn_row)
        hl.addLayout(title_col, 1)

        # Header buttons
        self.connect_btn = QtWidgets.QPushButton("Connect")
        self.connect_btn.setObjectName("ConnectBtn")
        self.connect_btn.setToolTip("Connect OPPO Enco Buds2 to this PC")
        self.connect_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.connect_btn.clicked.connect(self._on_connect_clicked)

        self.refresh_btn = QtWidgets.QPushButton("↻ Refresh")
        self.refresh_btn.setObjectName("ActionBtn")
        self.refresh_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.refresh_btn.clicked.connect(self._on_refresh_clicked)

        self.mini_btn = QtWidgets.QPushButton("⊟")
        self.mini_btn.setObjectName("IconBtn")
        self.mini_btn.setFixedWidth(34)
        self.mini_btn.setToolTip("Toggle Compact Mini Mode")
        self.mini_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.mini_btn.clicked.connect(self._toggle_mini)

        self.theme_btn = QtWidgets.QPushButton("☀")
        self.theme_btn.setObjectName("IconBtn")
        self.theme_btn.setFixedWidth(34)
        self.theme_btn.setToolTip("Toggle Light / Dark Theme")
        self.theme_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.theme_btn.clicked.connect(self._toggle_theme)

        hl.addWidget(self.connect_btn)
        hl.addWidget(self.refresh_btn)
        hl.addWidget(self.mini_btn)
        hl.addWidget(self.theme_btn)
        self.main_layout.addWidget(self.header_frame)

        # 3-Card Grid
        cards_row = QtWidgets.QHBoxLayout()
        cards_row.setSpacing(12)
        self.left_card = BatteryCard("left", "Left Bud")
        self.right_card = BatteryCard("right", "Right Bud")
        self.case_card = BatteryCard("case", "Charging Case")
        cards_row.addWidget(self.left_card)
        cards_row.addWidget(self.right_card)
        cards_row.addWidget(self.case_card)
        self.main_layout.addLayout(cards_row)

        # Audio Effects (Enco Master EQ) Card
        self.eq_frame = QtWidgets.QFrame()
        self.eq_frame.setObjectName("EqFrame")
        eq_l = QtWidgets.QVBoxLayout(self.eq_frame)
        eq_l.setContentsMargins(14, 11, 14, 12)
        eq_l.setSpacing(8)

        eq_top = QtWidgets.QHBoxLayout()
        self.eq_title_lbl = QtWidgets.QLabel("ENCO MASTER · AUDIO EFFECTS")
        self.eq_title_lbl.setObjectName("PartTitle")
        self.eq_active_lbl = QtWidgets.QLabel("Checking…")
        self.eq_active_lbl.setObjectName("EqActiveBadge")
        eq_top.addWidget(self.eq_title_lbl)
        eq_top.addStretch(1)
        eq_top.addWidget(self.eq_active_lbl)
        eq_l.addLayout(eq_top)

        eq_btn_row = QtWidgets.QHBoxLayout()
        eq_btn_row.setSpacing(8)
        self.eq_buttons: dict[int, QtWidgets.QPushButton] = {}
        eq_meta = [
            (0, "Original Sound", "Balanced natural"),
            (1, "Bass Boost", "Deep punchy bass"),
            (2, "Clear Vocals", "Crisp voice focus"),
        ]
        for pid, title, sub in eq_meta:
            btn = QtWidgets.QPushButton(f"{title}\n{sub}")
            btn.setObjectName("EqBtn")
            btn.setCheckable(True)
            btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _checked, p_id=pid: self._on_eq_selected(p_id))
            self.eq_buttons[pid] = btn
            eq_btn_row.addWidget(btn)
        eq_l.addLayout(eq_btn_row)

        game_sep = QtWidgets.QFrame()
        game_sep.setObjectName("GameSep")
        game_sep.setFixedHeight(1)
        eq_l.addWidget(game_sep)

        game_row = QtWidgets.QHBoxLayout()
        game_row.setSpacing(10)
        game_text = QtWidgets.QVBoxLayout()
        game_text.setSpacing(1)
        game_title = QtWidgets.QLabel("GAME MODE")
        game_title.setObjectName("PartTitle")
        game_sub = QtWidgets.QLabel("Low-latency wireless audio sync")
        game_sub.setObjectName("MetaSub")
        game_text.addWidget(game_title)
        game_text.addWidget(game_sub)

        self.game_btn = QtWidgets.QPushButton("Checking…")
        self.game_btn.setObjectName("GameToggleBtn")
        self.game_btn.setCheckable(True)
        self.game_btn.setEnabled(False)
        self.game_btn.setMinimumWidth(92)
        self.game_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.game_btn.clicked.connect(self._on_game_mode_toggled)

        game_row.addLayout(game_text, 1)
        game_row.addWidget(self.game_btn)
        eq_l.addLayout(game_row)

        self.main_layout.addWidget(self.eq_frame)

        # Hint Banner
        self.hint_frame = QtWidgets.QFrame()
        self.hint_frame.setObjectName("HintFrame")
        hint_l = QtWidgets.QHBoxLayout(self.hint_frame)
        hint_l.setContentsMargins(14, 10, 14, 10)
        self.hint_lbl = QtWidgets.QLabel("")
        self.hint_lbl.setObjectName("HintText")
        self.hint_lbl.setWordWrap(True)
        hint_l.addWidget(self.hint_lbl)
        self.hint_frame.hide()
        self.main_layout.addWidget(self.hint_frame)

        # Collapsible Details & Settings Card
        self.details_frame = QtWidgets.QFrame()
        self.details_frame.setObjectName("DetailsFrame")
        dl = QtWidgets.QVBoxLayout(self.details_frame)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.setSpacing(0)

        self.details_toggle = QtWidgets.QPushButton("Device Info, Settings && Live Feed  ▾")
        self.details_toggle.setObjectName("DetailsToggle")
        self.details_toggle.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.details_toggle.clicked.connect(self._toggle_details)
        dl.addWidget(self.details_toggle)

        self.details_body = QtWidgets.QWidget()
        db = QtWidgets.QVBoxLayout(self.details_body)
        db.setContentsMargins(14, 6, 14, 14)
        db.setSpacing(10)

        # KV Info grid
        kv_grid = QtWidgets.QGridLayout()
        kv_grid.setSpacing(8)
        self.kv_mac = self._make_kv_box("BLUETOOTH MAC")
        self.kv_chan = self._make_kv_box("RFCOMM CHANNEL")
        self.kv_pid = self._make_kv_box("PRODUCT ID")
        self.kv_fw = self._make_kv_box("FIRMWARE (L / R / CASE)")
        self.kv_raw = self._make_kv_box("RAW TELEMETRY HEX (0x8106 / 0x8109)")
        kv_grid.addWidget(self.kv_mac[0], 0, 0)
        kv_grid.addWidget(self.kv_chan[0], 0, 1)
        kv_grid.addWidget(self.kv_pid[0], 0, 2)
        kv_grid.addWidget(self.kv_fw[0], 1, 0)
        kv_grid.addWidget(self.kv_raw[0], 1, 1, 1, 2)
        db.addLayout(kv_grid)

        # Settings row
        opts_row = QtWidgets.QHBoxLayout()
        opts_row.setSpacing(14)
        self.chk_startup = QtWidgets.QCheckBox("Run at Windows startup")
        self.chk_startup.setChecked(is_startup_enabled())
        self.chk_startup.toggled.connect(self._on_startup_toggled)

        self.chk_tray = QtWidgets.QCheckBox("Minimize to tray on close")
        self.chk_tray.setChecked(bool(self.settings.get("minimize_to_tray")))
        self.chk_tray.toggled.connect(lambda v: self.settings.set("minimize_to_tray", v))

        self.chk_alerts = QtWidgets.QCheckBox("Low battery alerts (≤20%)")
        self.chk_alerts.setChecked(bool(self.settings.get("low_battery_alerts")))
        self.chk_alerts.toggled.connect(lambda v: self.settings.set("low_battery_alerts", v))

        self.quit_btn = QtWidgets.QPushButton("Quit App")
        self.quit_btn.setObjectName("QuitBtn")
        self.quit_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.quit_btn.clicked.connect(self.quit_application)

        opts_row.addWidget(self.chk_startup)
        opts_row.addWidget(self.chk_tray)
        opts_row.addWidget(self.chk_alerts)
        opts_row.addStretch(1)
        opts_row.addWidget(self.quit_btn)
        db.addLayout(opts_row)

        # Live event feed
        self.events_box = QtWidgets.QPlainTextEdit()
        self.events_box.setObjectName("EventsBox")
        self.events_box.setReadOnly(True)
        self.events_box.setFixedHeight(105)
        db.addWidget(self.events_box)

        self.details_body.hide()
        dl.addWidget(self.details_body)
        self.main_layout.addWidget(self.details_frame)

        self.resize(700, 440)
        self.setMinimumWidth(560)

    def _make_kv_box(self, title: str) -> tuple[QtWidgets.QFrame, QtWidgets.QLabel]:
        box = QtWidgets.QFrame()
        box.setObjectName("KvBox")
        l = QtWidgets.QVBoxLayout(box)
        l.setContentsMargins(10, 7, 10, 7)
        l.setSpacing(2)
        t = QtWidgets.QLabel(title)
        t.setObjectName("KvLabel")
        v = QtWidgets.QLabel("--")
        v.setObjectName("KvVal")
        v.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        l.addWidget(t)
        l.addWidget(v)
        return box, v

    def _setup_tray(self) -> None:
        self.tray = QtWidgets.QSystemTrayIcon(self)
        self.tray.setIcon(build_dynamic_tray_icon({}))
        self.tray.setToolTip("OPPO Enco Buds2 · Connecting…")
        self.tray.activated.connect(self._on_tray_activated)

        menu = QtWidgets.QMenu()
        self.tray_status_action = menu.addAction("OPPO Enco Buds2 · Connecting…")
        self.tray_status_action.setEnabled(False)
        menu.addSeparator()

        act_show = menu.addAction("Open Dashboard")
        act_show.triggered.connect(self.restore_from_tray)

        self.tray_connect_action = menu.addAction("Connect Earbuds")
        self.tray_connect_action.triggered.connect(self._on_connect_clicked)

        act_refresh = menu.addAction("Refresh Now")
        act_refresh.triggered.connect(self._on_refresh_clicked)

        eq_menu = menu.addMenu("Audio Effects")
        eq_group = QtGui.QActionGroup(self)
        eq_group.setExclusive(True)
        self.tray_eq_actions: dict[int, QtGui.QAction] = {}
        for pid, label in EQ_PRESETS.items():
            act = eq_menu.addAction(label)
            act.setCheckable(True)
            act.triggered.connect(lambda _checked, p_id=pid: self._on_eq_selected(p_id))
            eq_group.addAction(act)
            self.tray_eq_actions[pid] = act

        self.tray_game_action = menu.addAction("Game Mode (Low Latency)")
        self.tray_game_action.setCheckable(True)
        self.tray_game_action.setEnabled(False)
        self.tray_game_action.triggered.connect(self._on_game_mode_toggled)

        menu.addSeparator()
        self.tray_mini_action = menu.addAction("Compact Mini Mode")
        self.tray_mini_action.setCheckable(True)
        self.tray_mini_action.setChecked(bool(self.settings.get("mini")))
        self.tray_mini_action.triggered.connect(self._toggle_mini)

        self.tray_startup_action = menu.addAction("Run at Windows Startup")
        self.tray_startup_action.setCheckable(True)
        self.tray_startup_action.setChecked(is_startup_enabled())
        self.tray_startup_action.triggered.connect(self._on_startup_toggled)

        menu.addSeparator()
        act_quit = menu.addAction("Quit")
        act_quit.triggered.connect(self.quit_application)

        self.tray.setContextMenu(menu)
        self.tray.show()

    def _on_tray_activated(self, reason: QtWidgets.QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QtWidgets.QSystemTrayIcon.ActivationReason.Trigger,
            QtWidgets.QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            if self.isVisible() and not self.isMinimized():
                self.hide()
            else:
                self.restore_from_tray()

    def restore_from_tray(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _on_startup_toggled(self, enabled: bool) -> None:
        set_startup_enabled(enabled)
        actual = is_startup_enabled()
        self.chk_startup.blockSignals(True)
        self.chk_startup.setChecked(actual)
        self.chk_startup.blockSignals(False)
        self.tray_startup_action.blockSignals(True)
        self.tray_startup_action.setChecked(actual)
        self.tray_startup_action.blockSignals(False)

    def _on_connect_clicked(self) -> None:
        self.connect_btn.setEnabled(False)
        self.connect_btn.setText("Connecting…")
        self.tray_connect_action.setEnabled(False)

        def worker():
            snap = self.monitor.connect_bluetooth()
            self.bridge.snapshot_updated.emit(snap)

        threading.Thread(target=worker, daemon=True).start()

    def _on_refresh_clicked(self) -> None:
        self.refresh_btn.setEnabled(False)
        self.refresh_btn.setText("↻ Polling…")

        def worker():
            snap = self.monitor.request_refresh()
            self.bridge.snapshot_updated.emit(snap)
            QtCore.QTimer.singleShot(0, self._reset_refresh_btn)

        threading.Thread(target=worker, daemon=True).start()

    def _reset_refresh_btn(self) -> None:
        self.refresh_btn.setEnabled(True)
        self.refresh_btn.setText("↻ Refresh")

    def _on_eq_selected(self, preset_id: int) -> None:
        for pid, btn in self.eq_buttons.items():
            btn.setEnabled(False)
            btn.blockSignals(True)
            btn.setChecked(pid == preset_id)
            btn.blockSignals(False)
        self.eq_active_lbl.setText("Applying…")

        def worker():
            snap = self.monitor.set_eq_preset(preset_id)
            self.bridge.snapshot_updated.emit(snap)

        threading.Thread(target=worker, daemon=True).start()

    def _on_game_mode_toggled(self, enabled: bool) -> None:
        self.game_btn.setEnabled(False)
        self.game_btn.setText("Applying…")
        self.tray_game_action.setEnabled(False)

        def worker():
            snap = self.monitor.set_game_mode(enabled)
            self.bridge.snapshot_updated.emit(snap)

        threading.Thread(target=worker, daemon=True).start()

    def _toggle_details(self) -> None:
        vis = not self.details_body.isVisible()
        self.details_body.setVisible(vis)
        self.details_toggle.setText(
            "Device Info, Settings && Live Feed  ▴" if vis else "Device Info, Settings && Live Feed  ▾"
        )
        self._adjust_window_height()

    def _toggle_mini(self) -> None:
        mini = not bool(self.settings.get("mini"))
        self.settings.set("mini", mini)
        self.tray_mini_action.blockSignals(True)
        self.tray_mini_action.setChecked(mini)
        self.tray_mini_action.blockSignals(False)
        self._apply_mini_mode()

    def _toggle_theme(self) -> None:
        cur = self.settings.get("theme")
        self.settings.set("theme", "light" if cur == "dark" else "dark")
        self._apply_theme()
        if self.last_snap:
            self.apply_snapshot(self.last_snap)

    def _apply_mini_mode(self) -> None:
        mini = bool(self.settings.get("mini"))
        self.left_card.set_mini(mini)
        self.right_card.set_mini(mini)
        self.case_card.set_mini(mini)
        if mini:
            self.main_layout.setContentsMargins(12, 12, 12, 12)
            self.eq_frame.hide()
            self.details_frame.hide()
            self.hint_frame.hide()
            self.setMinimumWidth(520)
            self.resize(550, 290)
        else:
            self.main_layout.setContentsMargins(18, 18, 18, 18)
            self.eq_frame.show()
            self.details_frame.show()
            self.setMinimumWidth(620)
            if self.width() < 620:
                self.resize(620, self.height())
            if self.last_snap:
                self._update_hint(self.last_snap)
            self._adjust_window_height()

    def _adjust_window_height(self) -> None:
        QtCore.QTimer.singleShot(0, lambda: self.resize(self.width(), self.sizeHint().height()))

    def _current_theme(self) -> dict:
        return LIGHT_THEME if self.settings.get("theme") == "light" else DARK_THEME

    def _apply_theme(self) -> None:
        dark = self.settings.get("theme") != "light"
        t = DARK_THEME if dark else LIGHT_THEME
        self.theme_btn.setText("☀" if dark else "☾")
        set_windows_dark_titlebar(int(self.winId()), dark)

        self.setStyleSheet(
            f"""
            QWidget {{
                background: {t['bg']};
                color: {t['text']};
                font-family: "Segoe UI", sans-serif;
            }}
            #HeaderFrame, #EqFrame, #HintFrame, #DetailsFrame {{
                background: {t['card']};
                border: 1px solid {t['card_border']};
                border-radius: 16px;
            }}
            #EqActiveBadge {{
                background: {t['accent_soft']};
                color: {t['accent']};
                border-radius: 9px;
                padding: 2px 9px;
                font-size: 10.5px;
                font-weight: 700;
            }}
            #EqBtn {{
                background: {t['surface']};
                color: {t['text']};
                border: 1px solid {t['card_border']};
                border-radius: 12px;
                padding: 8px 10px;
                font-size: 11.5px;
                font-weight: 600;
            }}
            #EqBtn:hover:enabled {{
                background: {t['btn_hover']};
                border-color: {t['accent']};
            }}
            #EqBtn:checked {{
                background: {t['accent_soft']};
                color: {t['accent']};
                border: 1px solid {t['accent']};
            }}
            #EqBtn:disabled {{
                color: {t['muted']};
                opacity: 0.6;
            }}
            #GameSep {{
                background: {t['card_border']};
                border: none;
            }}
            #GameToggleBtn {{
                background: {t['surface']};
                color: {t['muted']};
                border: 1px solid {t['card_border']};
                border-radius: 14px;
                padding: 6px 14px;
                font-size: 11.5px;
                font-weight: 700;
            }}
            #GameToggleBtn:hover:enabled {{
                background: {t['btn_hover']};
                border-color: {t['accent']};
                color: {t['text']};
            }}
            #GameToggleBtn:checked {{
                background: {t['accent_soft']};
                color: {t['accent']};
                border: 1px solid {t['accent']};
            }}
            #GameToggleBtn:disabled {{
                color: {t['muted']};
                opacity: 0.6;
            }}
            #BrandBadge {{
                background: {t['accent_soft']};
                color: {t['accent']};
                border-radius: 12px;
                font-size: 19px;
            }}
            #DeviceTitle {{
                font-size: 17px;
                font-weight: 700;
                background: transparent;
            }}
            #ConnText, #MetaSub, #HintText, #PartTitle, #KvLabel {{
                color: {t['muted']};
                background: transparent;
            }}
            #PartTitle {{
                font-size: 10.5px;
                font-weight: 700;
                letter-spacing: 0.8px;
            }}
            #MetaSub {{
                font-size: 11px;
            }}
            #ConnText, #HintText {{
                font-size: 12px;
            }}
            #ActionBtn, #IconBtn, #ConnectBtn {{
                background: {t['surface']};
                color: {t['text']};
                border: 1px solid {t['card_border']};
                border-radius: 10px;
                padding: 6px 12px;
                font-size: 12px;
                font-weight: 600;
            }}
            #IconBtn {{
                padding: 6px 0px;
            }}
            #ActionBtn:hover, #IconBtn:hover, #ConnectBtn:hover:enabled {{
                background: {t['btn_hover']};
                border-color: {t['accent']};
            }}
            #ConnectBtn[ready="true"] {{
                background: {t['accent_soft']};
                color: {t['accent']};
                border: 1px solid {t['accent']};
            }}
            #ConnectBtn[ready="true"]:hover:enabled {{
                background: {t['btn_hover']};
            }}
            #ConnectBtn:disabled {{
                color: {t['muted']};
                opacity: 0.65;
            }}
            #QuitBtn {{
                background: {t['danger_soft']};
                color: {t['danger']};
                border: 1px solid transparent;
                border-radius: 8px;
                padding: 4px 10px;
                font-size: 11.5px;
                font-weight: 600;
            }}
            #DetailsToggle {{
                background: transparent;
                color: {t['muted']};
                border: none;
                padding: 10px 14px;
                text-align: left;
                font-size: 12px;
                font-weight: 600;
            }}
            #DetailsToggle:hover {{
                color: {t['text']};
            }}
            #DetailsFrame QWidget {{
                background: transparent;
            }}
            #KvBox {{
                background: {t['surface']};
                border-radius: 10px;
            }}
            #KvLabel {{
                font-size: 10px;
                font-weight: 700;
            }}
            #KvVal {{
                font-size: 11.5px;
                font-weight: 600;
                font-family: Consolas, monospace;
                background: transparent;
            }}
            #EventsBox {{
                background: {t['surface']};
                color: {t['muted']};
                border: 1px solid {t['card_border']};
                border-radius: 10px;
                padding: 6px;
                font-family: Consolas, monospace;
                font-size: 11px;
            }}
            QCheckBox {{
                font-size: 11.5px;
                color: {t['muted']};
                spacing: 6px;
            }}
            """
        )

    def _update_hint(self, snap: dict) -> None:
        if self.settings.get("mini"):
            self.hint_frame.hide()
            return
        left = snap.get("left", {})
        right = snap.get("right", {})
        case = snap.get("case", {})
        rfcomm = bool(snap.get("rfcomm_connected"))
        any_charging = left.get("charging") or right.get("charging") or case.get("charging")

        standby = rfcomm and not any_charging and (
            (left.get("in_case") and left.get("live") and left.get("level") is not None and left.get("level") < 100)
            or (right.get("in_case") and right.get("live") and right.get("level") is not None and right.get("level") < 100)
        )

        if standby:
            self.hint_lbl.setText(
                "💡 Buds docked with lid open: OPPO Enco Buds2 pauses charging while the case lid stays open "
                "(firmware charging bit is off). Close the lid to charge, or plug USB-C into the case."
            )
            self.hint_frame.show()
        elif rfcomm and not case.get("live"):
            if case.get("level") is not None:
                self.hint_lbl.setText(
                    f"💡 Buds are out of the case: showing cached case charge ({case['level']}%, "
                    f"{format_relative_time(case.get('last_seen'))}). Place one bud into the open case to refresh."
                )
            else:
                self.hint_lbl.setText(
                    "💡 Case battery not yet read: place at least one bud into the open charging case to read live case %."
                )
            self.hint_frame.show()
        elif not rfcomm and snap.get("error"):
            self.hint_lbl.setText(f"⚠ {snap['error']}")
            self.hint_frame.show()
        else:
            self.hint_frame.hide()

    def _tick_relative_times(self) -> None:
        if self.last_snap:
            self.apply_snapshot(self.last_snap)

    @QtCore.Slot(dict)
    def apply_snapshot(self, snap: dict) -> None:
        if not snap:
            return
        self.last_snap = snap
        t = self._current_theme()

        self.device_lbl.setText(snap.get("device_name") or "OPPO Enco Buds2")
        connecting = bool(snap.get("connecting"))
        fully_connected = bool(snap.get("bluetooth_connected") and snap.get("rfcomm_connected"))
        if connecting:
            dot_col = t["warn"]
            self.conn_lbl.setText(snap.get("error") or "Connecting via Bluetooth…")
        elif snap.get("rfcomm_connected"):
            dot_col = t["accent"]
            self.conn_lbl.setText(f"Connected · Live telemetry (ch {snap.get('rfcomm_channel') or '?'})")
        elif snap.get("bluetooth_connected"):
            dot_col = t["warn"]
            self.conn_lbl.setText(snap.get("error") or "Bluetooth connected · Reconnecting…")
        else:
            dot_col = t["muted"]
            self.conn_lbl.setText(snap.get("error") or "Disconnected · Showing cached values")

        ready_val = "true" if not fully_connected else "false"
        if self.connect_btn.property("ready") != ready_val:
            self.connect_btn.setProperty("ready", ready_val)
            self.connect_btn.style().unpolish(self.connect_btn)
            self.connect_btn.style().polish(self.connect_btn)

        if connecting:
            self.connect_btn.setEnabled(False)
            self.connect_btn.setText("Connecting…")
            self.tray_connect_action.setEnabled(False)
            self.tray_connect_action.setText("Connecting Earbuds…")
        elif fully_connected:
            self.connect_btn.setEnabled(False)
            self.connect_btn.setText("Connected")
            self.tray_connect_action.setEnabled(False)
            self.tray_connect_action.setText("Earbuds Connected")
        else:
            self.connect_btn.setEnabled(True)
            self.connect_btn.setText("Connect")
            self.tray_connect_action.setEnabled(True)
            self.tray_connect_action.setText("Connect Earbuds")

        self.conn_dot.setStyleSheet(f"background: {dot_col}; border-radius: 4px;")

        self.left_card.update_state(snap.get("left", {}), t)
        self.right_card.update_state(snap.get("right", {}), t)
        self.case_card.update_state(snap.get("case", {}), t)
        self._update_hint(snap)

        rfcomm_ok = bool(snap.get("rfcomm_connected"))
        eq_preset = snap.get("eq_preset")
        eq_label = snap.get("eq_label") or "Unknown"
        self.eq_active_lbl.setText(eq_label if eq_preset is not None else "Unavailable")
        for pid, btn in self.eq_buttons.items():
            btn.setEnabled(rfcomm_ok)
            btn.blockSignals(True)
            btn.setChecked(eq_preset == pid)
            btn.blockSignals(False)
        for pid, act in self.tray_eq_actions.items():
            act.setEnabled(rfcomm_ok)
            act.blockSignals(True)
            act.setChecked(eq_preset == pid)
            act.blockSignals(False)

        game_mode = snap.get("game_mode")
        self.game_btn.setEnabled(rfcomm_ok)
        self.game_btn.blockSignals(True)
        self.game_btn.setChecked(game_mode is True)
        self.game_btn.blockSignals(False)
        self.game_btn.setText("ON" if game_mode is True else ("OFF" if game_mode is False else "--"))
        self.tray_game_action.setEnabled(rfcomm_ok)
        self.tray_game_action.blockSignals(True)
        self.tray_game_action.setChecked(game_mode is True)
        self.tray_game_action.blockSignals(False)

        self.kv_mac[1].setText(snap.get("address") or "--")
        ch = snap.get("rfcomm_channel")
        self.kv_chan[1].setText(f"RFCOMM {ch}" if ch else "--")
        self.kv_pid[1].setText(snap.get("product_id") or "--")
        fw = snap.get("firmware") or {}
        if fw:
            self.kv_fw[1].setText(f"{fw.get('left', '?')} / {fw.get('right', '?')} / {fw.get('case', '?')}")
        else:
            self.kv_fw[1].setText("--")
        raw = snap.get("raw_frames") or {}
        self.kv_raw[1].setText(
            f"batt=[{raw.get('battery_0x8106', '--')}]  state=[{raw.get('state_0x8109', '--')}]"
        )

        lines = []
        for ev in snap.get("events", []):
            ts = time.strftime("%H:%M:%S", time.localtime(ev.get("ts", time.time())))
            lines.append(f"{ts}  {ev.get('message', '')}")
        self.events_box.setPlainText("\n".join(lines))

        # Update Tray Icon & Tooltip
        self.tray.setIcon(build_dynamic_tray_icon(snap))
        l_txt = f"{snap['left']['level']}%" if snap.get("left", {}).get("level") is not None else "--%"
        r_txt = f"{snap['right']['level']}%" if snap.get("right", {}).get("level") is not None else "--%"
        c_part = snap.get("case", {})
        c_txt = f"{c_part['level']}%" if c_part.get("level") is not None else "--%"
        if c_part.get("level") is not None and not c_part.get("live"):
            c_txt += " (cached)"
        summary = f"L: {l_txt} · R: {r_txt} · Case: {c_txt}"
        self.tray.setToolTip(f"{snap.get('device_name', 'OPPO Enco Buds2')}\n{summary}")
        self.tray_status_action.setText(summary)

        # Optional low-battery toast notifications
        if self.settings.get("low_battery_alerts"):
            for side, label in (("left", "Left earbud"), ("right", "Right earbud")):
                part = snap.get(side, {})
                lvl = part.get("level")
                if part.get("live") and not part.get("charging") and lvl is not None:
                    if lvl <= 20 and not self._low_alert_sent[side]:
                        self._low_alert_sent[side] = True
                        self.tray.showMessage(
                            "OPPO Enco Buds2 — Low Battery",
                            f"{label} is at {lvl}%.",
                            QtWidgets.QSystemTrayIcon.MessageIcon.Warning,
                            4000,
                        )
                    elif lvl >= 25:
                        self._low_alert_sent[side] = False

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:  # noqa: N802
        if not self.force_quit and self.settings.get("minimize_to_tray") and self.tray.isVisible():
            event.ignore()
            self.hide()
            return
        self.monitor.stop()
        self.tray.hide()
        event.accept()

    def quit_application(self) -> None:
        self.force_quit = True
        self.close()
        QtWidgets.QApplication.quit()


def notify_existing_instance() -> bool:
    sock = QtNetwork.QLocalSocket()
    sock.connectToServer(LOCAL_SERVER_NAME)
    if sock.waitForConnected(250):
        sock.write(b"SHOW")
        sock.waitForBytesWritten(200)
        sock.disconnectFromServer()
        return True
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description="OPPO Enco Buds2 Desktop & System Tray App")
    parser.add_argument("--tray", "--minimized", action="store_true", help="Start minimized to system tray")
    parser.add_argument("--smoke-test", type=float, default=0.0, help="Run briefly, dump snapshot/screenshot, and exit")
    parser.add_argument("--screenshot", type=str, default="", help="Optional PNG output path during smoke test")
    args = parser.parse_args()

    app = QtWidgets.QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    if args.smoke_test <= 0 and notify_existing_instance():
        return 0

    data_dir = get_app_data_dir()
    settings = SettingsStore(data_dir / "settings.json")
    monitor = EncoMonitor(cache_path=data_dir / "state_cache.json", poll_interval=1.5)
    monitor.start()

    window = DashboardWindow(monitor=monitor, settings=settings, start_in_tray=args.tray)

    if args.smoke_test > 0:
        def finish_smoke() -> None:
            snap = monitor.get_snapshot()
            print("SMOKE_SNAPSHOT:", json.dumps({
                "device_name": snap.get("device_name"),
                "bluetooth_connected": snap.get("bluetooth_connected"),
                "rfcomm_connected": snap.get("rfcomm_connected"),
                "eq_preset": snap.get("eq_preset"),
                "eq_label": snap.get("eq_label"),
                "game_mode": snap.get("game_mode"),
                "left": snap.get("left"),
                "right": snap.get("right"),
                "case": snap.get("case"),
                "raw_frames": snap.get("raw_frames"),
            }))
            if args.screenshot:
                pm = window.grab()
                pm.save(args.screenshot, "PNG")
                print("SMOKE_SCREENSHOT:", args.screenshot)
            window.quit_application()

        QtCore.QTimer.singleShot(int(args.smoke_test * 1000), finish_smoke)

    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
