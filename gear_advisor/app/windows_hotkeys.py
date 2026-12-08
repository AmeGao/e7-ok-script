"""Register desktop shortcuts with the Windows message queue."""

import ctypes
from ctypes import wintypes

from PySide6.QtCore import QAbstractNativeEventFilter, QCoreApplication, QTimer

from .config import display_hotkey


_MODIFIERS = {
    0x10: 0x0004, 0xA0: 0x0004, 0xA1: 0x0004,
    0x11: 0x0002, 0xA2: 0x0002, 0xA3: 0x0002,
    0x5B: 0x0008, 0x5C: 0x0008,
}


class WindowsHotkeys(QAbstractNativeEventFilter):
    def __init__(self, hotkeys, parsed_hotkeys, callbacks):
        super().__init__()
        self._user = ctypes.WinDLL("user32", use_last_error=True)
        self._user.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
        self._user.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
        self._user.VkKeyScanW.argtypes = [wintypes.WCHAR]
        self._user.VkKeyScanW.restype = ctypes.c_short
        self._bindings = [(name, self._binding(name, keys)) for name, keys in zip(hotkeys, parsed_hotkeys)]
        self._callbacks = dict(enumerate(callbacks, 0x4600))
        self._registered = []

    def _binding(self, name, keys):
        modifiers = 0x4000  # MOD_NOREPEAT
        codes = []
        for key in keys:
            vk = getattr(getattr(key, "value", key), "vk", None)
            if vk is None:
                char = getattr(key, "char", None)
                encoded = self._user.VkKeyScanW(char) if char else -1
                if encoded < 0 or encoded & 0x0400:
                    raise ValueError(f"Windows 无法注册快捷键 {display_hotkey(name)}")
                if encoded & 0x0100:
                    modifiers |= 0x0004
                if encoded & 0x0200:
                    modifiers |= 0x0002
                vk = encoded & 0xFF
            if vk in _MODIFIERS:
                modifiers |= _MODIFIERS[vk]
            else:
                codes.append(vk)
        if len(codes) != 1:
            raise ValueError(f"快捷键需要一个普通键 {display_hotkey(name)}")
        return modifiers, codes[0]

    def start(self):
        try:
            for ident, (name, (modifiers, key)) in zip(self._callbacks, self._bindings):
                if not self._user.RegisterHotKey(None, ident, modifiers, key):
                    raise RuntimeError(f"无法注册 {display_hotkey(name)}（Windows 错误 {ctypes.get_last_error()}）")
                self._registered.append(ident)
            QCoreApplication.instance().installNativeEventFilter(self)
        except Exception:
            self.stop()
            raise

    def stop(self):
        for ident in self._registered:
            self._user.UnregisterHotKey(None, ident)
        if self._registered:
            QCoreApplication.instance().removeNativeEventFilter(self)
        self._registered.clear()

    def nativeEventFilter(self, event_type, message):
        if bytes(event_type) in (b"windows_dispatcher_MSG", b"windows_generic_MSG"):
            event = wintypes.MSG.from_address(int(message))
            callback = self._callbacks.get(event.wParam) if event.message == 0x0312 else None
            if callback is not None:
                QTimer.singleShot(0, callback)
                return True, 0
        return False, 0
