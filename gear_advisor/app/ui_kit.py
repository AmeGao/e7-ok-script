"""Shared surfaces, compact headers and semantic labels for the desktop UI."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget


class SurfaceCard(QFrame):
    clicked = Signal()

    def __init__(self, theme, *, tone="card", margins=15):
        super().__init__()
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(margins, margins, margins, margins)
        self.body.setSpacing(8)
        self._open_on_click = False
        self.set_tone(theme, tone)

    @property
    def open_on_click(self):
        return self._open_on_click

    @open_on_click.setter
    def open_on_click(self, enabled):
        self._open_on_click = enabled
        if enabled:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self.unsetCursor()

    def mouseReleaseEvent(self, event):
        if self.open_on_click and event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def set_tone(self, theme, tone):
        theme.style(self, f"SurfaceCard {{ background: %{tone}%; border: 1px solid %soft_border%; border-radius: 14px; }}")


def text_label(theme, text="", *, size=13, tone="text", weight=400, wrap=False):
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(wrap)
    theme.style(label, f"color: %{tone}%; font-size: {size}px; font-weight: {weight}; background: transparent;")
    return label


class SectionHeader(QWidget):
    def __init__(self, theme, title, subtitle="", action=None, *, size=22):
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        column = QVBoxLayout()
        column.setSpacing(2)
        self.title = text_label(theme, title, size=size, weight=700)
        self.subtitle = text_label(theme, subtitle, tone="text_secondary", wrap=True)
        column.addWidget(self.title)
        column.addWidget(self.subtitle)
        self.subtitle.setVisible(bool(subtitle))
        row.addLayout(column, 1)
        if action is not None:
            row.addWidget(action)

    def set_copy(self, title, subtitle):
        self.title.setText(title)
        self.subtitle.setText(subtitle)
        self.subtitle.setVisible(bool(subtitle))


class StatusBadge(QLabel):
    def __init__(self, theme, text="", tone="neutral"):
        super().__init__()
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.theme = theme
        self.set_badge(text, tone)

    def set_badge(self, text, tone):
        self.setText(text)
        if self.property("tone") != tone:
            self.setProperty("tone", tone)
            self.theme.style(self, f"background: %badge_{tone}_bg%; color: %badge_{tone}_text%; "
                             "border-radius: 9px; padding: 3px 8px; font-size: 12px; font-weight: 700;")
