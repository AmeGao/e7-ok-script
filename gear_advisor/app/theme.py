"""Use the ok-script design tokens when embedded; leave the game HUD independent."""

import re
import sys
from weakref import WeakKeyDictionary

from PySide6.QtGui import QColor
from shiboken6 import isValid


_DARK = {
    "window": "#0b0e14", "surface": "#151b26", "surface_alt": "#0f141e",
    "control": "#1a2232", "control_hover": "#232e44", "control_pressed": "#172030",
    "border": "#222c3f", "border_strong": "#334155", "separator": "#202a3d",
    "text": "#f1f5f9", "text_secondary": "#a6b5c7", "text_tertiary": "#94a3b8",
    "text_disabled": "#64748b", "accent": "#4f46e5", "on_accent": "#ffffff",
    "success": "#86efac", "warning": "#fcd34d", "danger": "#fca5a5",
}
_TOKEN = re.compile(r"%([a-z_]+)%")

SEMANTIC_TONES = ("neutral", "push", "speed", "lock", "stop", "warning")


def embedded_theme():
    # The host has already installed this kit. Standalone builds need not
    # import or package ok-script just to render an advisor window.
    module = sys.modules.get("ok.ui.qt.kit.theme")
    return module.theme if module else None


def _mix(base, ink, amount):
    a, b = QColor(base), QColor(ink)
    return QColor(*(round((1 - amount) * x + amount * y)
                    for x, y in zip(a.getRgb()[:3], b.getRgb()[:3]))).name()


class AdvisorTheme:
    def __init__(self, host=None):
        self.host = host
        self._styles = WeakKeyDictionary()
        self._html = WeakKeyDictionary()
        self._read_tokens()

    def _read_tokens(self):
        self.dark = self.host.is_dark() if self.host else True
        tokens = {**_DARK}
        if self.host:
            tokens.update({key: self.host.color(key).name() for key in _DARK})
        tokens["accent_text"] = self.host.palette().link().color().name() if self.host else "#93c5fd"
        tokens["accent_soft"] = _mix(tokens["surface"], tokens["accent"], .17 if self.dark else .09)
        tokens["accent_hover"] = _mix(tokens["accent"], tokens["text"], .13)
        tokens["danger_soft"] = _mix(tokens["surface"], tokens["danger"], .14 if self.dark else .08)
        tokens["success_fill"] = "#15803d" if self.dark else tokens["success"]
        tokens["epic"] = tokens["danger"]
        tokens["heroic"] = "#c084fc" if self.dark else "#7e22ce"
        tokens["card"] = _mix(tokens["surface"], tokens["accent"], .025 if self.dark else .012)
        tokens["hero_card"] = _mix(tokens["surface"], tokens["accent"], .12 if self.dark else .055)
        tokens["soft_border"] = _mix(tokens["surface"], tokens["text"], .12 if self.dark else .085)
        inks = ("#b6c3d7", "#9ce3bd", "#ffda97", "#a9ccff", "#fcb3be", "#ffe28a") if self.dark else (
            "#45546a", "#136142", "#784a08", "#254f94", "#9a3148", "#744a00")
        for tone, ink in zip(SEMANTIC_TONES, inks):
            tokens[f"badge_{tone}_text"] = ink
            tokens[f"badge_{tone}_bg"] = _mix(tokens["card"], ink, .16 if self.dark else .095)
        self.tokens = tokens

    def render(self, source):
        return _TOKEN.sub(lambda match: self.tokens.get(match[1], match[0]), source)

    def style(self, widget, source):
        self._styles[widget] = source
        widget.setStyleSheet(self.render(source))

    def rich(self, widget, source):
        self._html[widget] = source
        widget.setText(self.render(source))

    def refresh(self):
        self._read_tokens()
        for widgets, setter in ((self._styles, "setStyleSheet"), (self._html, "setText")):
            for widget, source in list(widgets.items()):
                if isValid(widget):
                    getattr(widget, setter)(self.render(source))

    def grade_pill(self, accent, dark_background, dark_text):
        if self.dark:
            return dark_background, dark_text
        surface = self.tokens["surface"]
        return _mix(surface, accent, .12), _mix(self.tokens["text"], accent, .35)
