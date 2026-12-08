"""Global hotkey registration shared by the host and standalone entrypoints."""

import sys

from PySide6.QtCore import QObject, Signal

from .config import uses_alt


class HotkeyBridge(QObject):
    captureTriggered = Signal()
    hudToggleTriggered = Signal()
    detailTriggered = Signal()


class GlobalHotkeyManager:
    def __init__(self, bridge, keyboard_backend=None):
        self.callbacks = (bridge.captureTriggered.emit, bridge.hudToggleTriggered.emit, bridge.detailTriggered.emit)
        self.keyboard = keyboard_backend
        self._use_windows_hotkeys = keyboard_backend is None and sys.platform == "win32"
        self.listener = None
        self.hotkeys = None

    def _prepare(self, hotkeys):
        if any(uses_alt(key) for key in hotkeys):
            raise ValueError("快捷键请避开 Alt，以免与游戏冲突")
        if self.keyboard is None:
            from pynput import keyboard
            self.keyboard = keyboard
        parsed = [frozenset(self.keyboard.HotKey.parse(key)) for key in hotkeys]
        if len(set(parsed)) != len(hotkeys):
            raise ValueError("三个全局快捷键必须互不相同")
        if self._use_windows_hotkeys:
            from app.windows_hotkeys import WindowsHotkeys
            return WindowsHotkeys(hotkeys, parsed, self.callbacks)
        return self.keyboard.GlobalHotKeys(dict(zip(hotkeys, self.callbacks)))

    def _start(self, listener):
        try:
            listener.start()
            if not self._use_windows_hotkeys:
                listener.join(timeout=0.1)
                if not listener.is_alive():
                    raise RuntimeError("无法注册全局键盘监听")
        except Exception:
            listener.stop()
            raise
        self.listener = listener

    def reload(self, capture_hk, hud_hk, detail_hk):
        hotkeys = (capture_hk, hud_hk, detail_hk)
        replacement = self._prepare(hotkeys)
        previous = self.hotkeys
        self.stop()
        try:
            self._start(replacement)
        except Exception as error:
            if previous:
                try:
                    self._start(self._prepare(previous))
                except Exception as restore_error:
                    raise RuntimeError(f"新快捷键注册失败，旧快捷键恢复也失败：{restore_error}") from error
            raise
        self.hotkeys = hotkeys

    def stop(self):
        if self.listener is not None:
            self.listener.stop()
            self.listener = None
