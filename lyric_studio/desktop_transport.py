"""Accessible, theme-aware icons for Studio's playback controls."""

from collections.abc import Callable

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap, QPolygonF
from PySide6.QtWidgets import QPushButton

from .desktop_theme import DEFAULT_THEME, PALETTES, StudioPalette


def _glyph(action: str, color: str, scale: int) -> QPixmap:
    pixmap = QPixmap(18 * scale, 18 * scale)
    pixmap.setDevicePixelRatio(scale)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(color))
    if action == 'play':
        painter.drawPolygon(QPolygonF([QPointF(5, 2.75), QPointF(14.5, 9), QPointF(5, 15.25)]))
    elif action == 'pause':
        painter.drawRoundedRect(QRectF(3.5, 3, 4, 12), 1, 1)
        painter.drawRoundedRect(QRectF(10.5, 3, 4, 12), 1, 1)
    else:
        painter.drawRoundedRect(QRectF(3, 3, 12, 12), 1.5, 1.5)
    painter.end()
    return pixmap


class TransportButton(QPushButton):
    def __init__(self, action: str, callback: Callable[[], None], *, primary: bool = False, parent=None):
        super().__init__(parent)
        self._action = action
        self._primary = primary
        self._theme = PALETTES[DEFAULT_THEME]
        self.setObjectName('primary' if primary else 'transportIcon')
        self.setIconSize(QSize(18, 18))
        self.setMinimumWidth(42)
        self.clicked.connect(callback)
        self._refresh_icon()

    def set_playing(self, playing: bool):
        action = 'pause' if playing else 'play'
        if self._action != action:
            self._action = action
            self._refresh_icon()

    def set_theme(self, theme: StudioPalette):
        if theme != self._theme:
            self._theme = theme
            self._refresh_icon()

    def _refresh_icon(self):
        title = self._action.title()
        self.setAccessibleName(title)
        self.setToolTip(f'{title} (Space)' if self._action in ('play', 'pause') else title)
        color = self._theme.accent_ink if self._primary else self._theme.ink
        icon = QIcon()
        for scale in (1, 2, 3):
            icon.addPixmap(_glyph(self._action, color, scale))
            icon.addPixmap(_glyph(self._action, self._theme.muted, scale), QIcon.Mode.Disabled)
        self.setIcon(icon)
