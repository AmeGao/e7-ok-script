"""Screen capture helpers: automatic Epic Seven game window detection + optional region selector."""

import io
import sys
from typing import Dict, List, Optional

GAME_WINDOW_KEYWORDS = ("epic seven", "第七史诗", "第七史詩")


def is_game_window_foreground() -> bool:
    """Return True if the Epic Seven game window is currently the active foreground window on Windows."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return False
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return False
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.lower()
        return any(kw in title for kw in GAME_WINDOW_KEYWORDS)
    except Exception:
        return False


def find_game_window_rect() -> Optional[Dict[str, int]]:
    """Find the visible Epic Seven game window client area on Windows via ctypes (zero extra deps)."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        # Enable DPI awareness so coordinates match mss physical pixels
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                user32.SetProcessDPIAware()
            except Exception:
                pass

        matches: List[Dict[str, int]] = []

        class RECT(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

        class POINT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _cb(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value.lower()
            if any(kw in title for kw in GAME_WINDOW_KEYWORDS):
                rect = RECT()
                if user32.GetClientRect(hwnd, ctypes.byref(rect)):
                    w = rect.right - rect.left
                    h = rect.bottom - rect.top
                    if w >= 400 and h >= 300:
                        pt = POINT(0, 0)
                        user32.ClientToScreen(hwnd, ctypes.byref(pt))
                        matches.append({"left": int(pt.x), "top": int(pt.y), "width": int(w), "height": int(h), "title": buf.value})
            return True

        user32.EnumWindows(EnumWindowsProc(_cb), 0)
        if matches:
            # Prefer largest visible matching window
            matches.sort(key=lambda m: m["width"] * m["height"], reverse=True)
            best = matches[0]
            return {"left": best["left"], "top": best["top"], "width": best["width"], "height": best["height"]}
    except Exception:
        return None
    return None


def capture_region_with_rect(region: Optional[Dict[str, int]] = None, auto_game_window: bool = True):
    """Capture explicit region, or auto-detected Epic Seven window, or primary monitor.
    Returns (png_bytes, physical_rect_dict).
    """
    try:
        import mss
        from PIL import Image
    except ImportError as e:
        raise RuntimeError("截屏需要安装 mss 和 Pillow：pip install mss Pillow") from e

    target = region
    if not target and auto_game_window:
        target = find_game_window_rect()

    with mss.mss() as sct:
        if target and target.get("width", 0) > 40 and target.get("height", 0) > 40:
            mon = {
                "left": int(target["left"]),
                "top": int(target["top"]),
                "width": int(target["width"]),
                "height": int(target["height"]),
            }
        else:
            m0 = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
            mon = {"left": int(m0["left"]), "top": int(m0["top"]), "width": int(m0["width"]), "height": int(m0["height"])}
        raw = sct.grab(mon)
        img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue(), mon


def capture_region_png(region: Optional[Dict[str, int]] = None, auto_game_window: bool = True) -> bytes:
    png, _ = capture_region_with_rect(region=region, auto_game_window=auto_game_window)
    return png


def qimage_to_png_bytes(qimage) -> bytes:
    from PySide6.QtCore import QBuffer, QIODevice

    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    qimage.save(buf, "PNG")
    return bytes(buf.data())


def build_region_selector_dialog(parent=None):
    """Optional full-screen drag selector returning {"left","top","width","height"}."""
    from PySide6.QtCore import QPoint, QRect, Qt, Signal
    from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPen
    from PySide6.QtWidgets import QWidget

    class RegionSelectorOverlay(QWidget):
        regionSelected = Signal(dict)
        cancelled = Signal()

        def __init__(self):
            super().__init__(parent)
            self.setWindowFlags(
                Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.WindowStaysOnTopHint
                | Qt.WindowType.Tool
            )
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            self.setCursor(Qt.CursorShape.CrossCursor)

            geo = QGuiApplication.primaryScreen().virtualGeometry()
            self.setGeometry(geo)
            self._origin = QPoint()
            self._current = QPoint()
            self._selecting = False

        def paintEvent(self, event):
            painter = QPainter(self)
            painter.fillRect(self.rect(), QColor(0, 0, 0, 105))
            painter.setPen(QColor(255, 255, 255))
            painter.drawText(
                24, 38,
                "拖拽框选自定义识别区域（留空则自动识别整个游戏窗口，按 ESC 取消）"
            )
            if self._selecting:
                rect = QRect(self._origin, self._current).normalized()
                painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
                painter.fillRect(rect, Qt.GlobalColor.transparent)
                painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
                pen = QPen(QColor(88, 166, 255), 2)
                painter.setPen(pen)
                painter.drawRect(rect)
                painter.setPen(QColor(255, 255, 255))
                painter.drawText(rect.left(), max(16, rect.top() - 6), f"{rect.width()} × {rect.height()}")

        def mousePressEvent(self, event):
            if event.button() == Qt.MouseButton.LeftButton:
                self._origin = event.position().toPoint()
                self._current = self._origin
                self._selecting = True
                self.update()

        def mouseMoveEvent(self, event):
            if self._selecting:
                self._current = event.position().toPoint()
                self.update()

        def mouseReleaseEvent(self, event):
            if event.button() == Qt.MouseButton.LeftButton and self._selecting:
                self._selecting = False
                rect = QRect(self._origin, event.position().toPoint()).normalized()
                dpr = self.devicePixelRatioF()
                global_top_left = self.mapToGlobal(rect.topLeft())
                self.close()
                if rect.width() >= 40 and rect.height() >= 40:
                    self.regionSelected.emit({
                        "left": int(round(global_top_left.x() * dpr)),
                        "top": int(round(global_top_left.y() * dpr)),
                        "width": int(round(rect.width() * dpr)),
                        "height": int(round(rect.height() * dpr)),
                    })
                else:
                    self.cancelled.emit()

        def keyPressEvent(self, event):
            if event.key() == Qt.Key.Key_Escape:
                self.close()
                self.cancelled.emit()

    return RegionSelectorOverlay()
