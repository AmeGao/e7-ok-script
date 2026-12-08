"""Follow wheel input and changes in the visible inventory grid.

The screen sampler also catches drags that the system mouse hook cannot see.
"""

from typing import Dict, Optional, Tuple
import numpy as np
from PIL import Image

from . import capture
from .inventory_scene import INVENTORY, detect_gear_scene


def estimate_vertical_scroll(
    prev_gray: np.ndarray,
    curr_gray: np.ndarray,
    max_shift: int = 44,
) -> Tuple[str, float, float, float]:
    """Pure-numpy 1D overlapping vertical cross-correlation (retained as utility & tested)."""
    h, w = prev_gray.shape
    mad = float(np.abs(curr_gray - prev_gray).mean())
    if mad < 1.35:
        return "static", 0.0, 1.0, mad

    best_dy = 0
    best_corr = -1.0
    max_s = min(max_shift, h // 2 - 4)

    for dy in range(-max_s, max_s + 1):
        if dy >= 0:
            a = prev_gray[: h - dy, :]
            b = curr_gray[dy:, :]
        else:
            s = -dy
            a = prev_gray[s:, :]
            b = curr_gray[: h - s, :]
        a0 = a - a.mean()
        b0 = b - b.mean()
        denom = float(np.linalg.norm(a0) * np.linalg.norm(b0))
        if denom < 1e-6:
            continue
        corr = float((a0 * b0).sum() / denom)
        if corr > best_corr:
            best_corr = corr
            best_dy = dy

    if best_corr >= 0.78 and abs(best_dy) >= 1:
        return "scroll", float(best_dy), best_corr, mad
    if best_corr >= 0.88 and best_dy == 0:
        if mad > 8.0:
            return "scene_change", 0.0, best_corr, mad
        return "static", 0.0, best_corr, mad
    if mad >= 7.5 and best_corr < 0.76:
        return "scene_change", 0.0, best_corr, mad
    return "static", 0.0, best_corr, mad


def inventory_grid_changed(previous: np.ndarray, current: np.ndarray) -> bool:
    """Require the same vertical translation in at least three equipment columns."""
    unchanged_position = np.abs(current - previous).mean(axis=(0, 2))
    if np.count_nonzero(unchanged_position >= 5.0) < 3:
        return False

    for offset in range(1, previous.shape[0] // 2 + 1):
        for before, after in ((previous[:-offset], current[offset:]),
                              (previous[offset:], current[:-offset])):
            aligned_error = np.abs(after - before).mean(axis=(0, 2))
            agrees = ((unchanged_position >= 5.0) & (aligned_error <= 14.0)
                      & (aligned_error <= unchanged_position * 0.70))
            if np.count_nonzero(agrees) >= 3:
                return True
    return False


def build_scroll_tracker(parent=None, *, frame_source=None):
    """Build a Qt tracker with a wheel hook and a local grid sampler."""
    from PySide6.QtCore import QObject, QTimer, Signal

    class ScrollTracker(QObject):
        scrollStarted = Signal()
        settledForRescan = Signal()
        inventoryLeft = Signal()
        _wheelEventFromThread = Signal()

        def __init__(self):
            super().__init__(parent)
            self._active = False
            self._paused = False
            self._listener = None
            self._viewport_phys = None
            self._capture_rect = None
            self._grid_rect = None
            self._scene = None
            self._inventory_visible = False
            self._previous_grid = None
            self._last_sample = None
            self._screen = None
            self._sample_timer = QTimer(self)
            self._sample_timer.setInterval(200 if frame_source is not None else 100)
            self._sample_timer.timeout.connect(self._sample_grid)
            self._settle_timer = QTimer(self)
            self._settle_timer.setSingleShot(True)
            self._settle_timer.setInterval(480)
            self._settle_timer.timeout.connect(self._on_settled)
            self._wheelEventFromThread.connect(self._handle_wheel_on_main_thread)
            if frame_source is not None:
                frame_source.sampled.connect(self._inspect_frame)

        def start_tracking(self, capture_rect: Dict[str, int], viewport_norm: Dict[str, float], scene: str = INVENTORY):
            width, height = capture_rect["width"], capture_rect["height"]
            left, top = capture_rect["left"], capture_rect["top"]
            x1 = left + round(viewport_norm["x"] * width)
            y1 = top + round(viewport_norm["y"] * height)
            x2 = left + round((viewport_norm["x"] + viewport_norm["w"]) * width)
            y2 = top + round((viewport_norm["y"] + viewport_norm["h"]) * height)
            self._viewport_phys = (
                x1 - 6, y1 - 6, x2 + 28, y2 + 6,
            )
            self._grid_rect = {"left": x1, "top": y1, "width": x2 - x1, "height": y2 - y1}
            self._capture_rect = capture_rect.copy()
            self._scene = scene
            self._inventory_visible = True
            self._active = True
            self.set_paused(False)
            if self._listener is None:
                self._ensure_mouse_listener()

        def stop_tracking(self):
            self._active = False
            self._viewport_phys = None
            self._capture_rect = None
            self._grid_rect = None
            self._scene = None
            self._inventory_visible = False
            self.set_paused(True)
            if self._screen is not None:
                self._screen.close()
                self._screen = None

        def dispose(self):
            self.stop_tracking()
            if self._listener is not None:
                self._listener.stop()
                self._listener = None

        def _is_game_foreground(self):
            if frame_source is not None:
                return frame_source.is_game_foreground()
            return capture.is_game_window_foreground()

        def set_paused(self, paused: bool):
            self._paused = paused
            self._previous_grid = None
            self._last_sample = None
            if paused:
                self._sample_timer.stop()
                self._settle_timer.stop()
            elif self._active:
                self._sample_timer.start()

        def _sample_grid(self):
            rect = self._grid_rect
            game_rect = self._capture_rect
            if self._paused or rect is None or game_rect is None or not self._is_game_foreground():
                return
            if frame_source is not None:
                frame_source.request_sample()
                return
            from mss import mss
            from mss.exception import ScreenShotError

            try:
                if self._screen is None:
                    self._screen = mss()
                shot = self._screen.grab(game_rect)
            except ScreenShotError:
                return
            frame = np.frombuffer(shot.raw, dtype=np.uint8).reshape(shot.height, shot.width, 4)
            self._inspect_frame(frame, game_rect)

        def _inspect_frame(self, frame, game_rect):
            rect = self._grid_rect
            if self._paused or rect is None or not self._is_game_foreground():
                return
            if game_rect != self._capture_rect:
                if not self._settle_timer.isActive():
                    self._queue_rescan()
                return
            image = Image.fromarray(frame[:, :, :3][:, :, ::-1])
            if detect_gear_scene(image) != self._scene:
                self._previous_grid = None
                self._last_sample = None
                self._settle_timer.stop()
                if self._inventory_visible:
                    self._inventory_visible = False
                    self.inventoryLeft.emit()
                return
            self._inventory_visible = True
            if self._scene != INVENTORY:
                return
            x0, y0 = rect["left"] - game_rect["left"], rect["top"] - game_rect["top"]
            if frame.shape[:2] != (game_rect["height"], game_rect["width"]):
                sx = frame.shape[1] / game_rect["width"]
                sy = frame.shape[0] / game_rect["height"]
                x0, y0 = round(x0 * sx), round(y0 * sy)
                width, height = round(rect["width"] * sx), round(rect["height"] * sy)
            else:
                width, height = rect["width"], rect["height"]
            # Compare the equipment image in each column. The stat text and HUD
            # card borders are outside these horizontal sample positions.
            columns = np.arange(4)[:, None] + np.linspace(0.13, 0.40, 9)
            xs = x0 + (columns * width / 4).astype(int)
            grid = frame[y0 + 8 : y0 + height : 3, xs, :3].mean(axis=-1)
            previous = self._previous_grid
            last_sample = self._last_sample
            self._last_sample = grid
            if previous is None:
                self._previous_grid = grid
            elif (inventory_grid_changed(previous, grid)
                  or (last_sample is not None and last_sample is not previous
                      and inventory_grid_changed(last_sample, grid))):
                # The last sample also follows a newly selected equipment tab
                # while the anchor still picks up slow movement on one tab.
                self._previous_grid = grid
                self._queue_rescan()

        def _ensure_mouse_listener(self):
            try:
                from pynput import mouse
            except ImportError:
                return

            def _on_scroll(x, y, dx, dy, injected=False):
                viewport = self._viewport_phys
                if not self._active or self._paused or not (dx or dy) or viewport is None:
                    return
                left, top, right, bottom = viewport
                if left <= x < right and top <= y < bottom and self._is_game_foreground():
                    self._wheelEventFromThread.emit()

            try:
                self._listener = mouse.Listener(on_scroll=_on_scroll)
                self._listener.daemon = True
                self._listener.start()
            except Exception:
                self._listener = None

        def _handle_wheel_on_main_thread(self):
            if not self._active or self._paused:
                return
            self._sample_grid()

        def _queue_rescan(self):
            if not self._settle_timer.isActive():
                self.scrollStarted.emit()
            self._settle_timer.start()

        def _on_settled(self):
            if self._active and not self._paused and self._inventory_visible:
                if self._is_game_foreground():
                    self.settledForRescan.emit()
                else:
                    self._settle_timer.start()

    return ScrollTracker()
