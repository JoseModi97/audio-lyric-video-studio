"""A draggable overview of the timeline's visible range."""

from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget

from .desktop_theme import DEFAULT_THEME, PALETTES, StudioPalette


@dataclass(frozen=True)
class _RangeDrag:
    part: str
    x: float
    start_ms: int
    span_ms: int
    ms_per_pixel: float


class TimelineNavigator(QWidget):
    pan_requested = Signal(int)
    zoom_requested = Signal(int, int)
    interaction_changed = Signal(bool)
    HEIGHT = 20
    _MIN_THUMB = 38
    _HANDLE = 9

    def __init__(self, parent=None):
        super().__init__(parent)
        self._theme = PALETTES[DEFAULT_THEME]
        self._duration = self._start = self._position = 0
        self._span = 1
        self._drag: _RangeDrag | None = None
        self._hover: str | None = None
        self.setFixedHeight(self.HEIGHT)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("Timeline navigator")
        instructions = "Drag the center to pan. Drag either edge to zoom. Arrow keys pan when focused."
        self.setToolTip(instructions)
        self.setAccessibleDescription(instructions)

    def set_theme(self, palette: StudioPalette):
        self._theme = palette
        self.update()

    def set_view(self, duration: int, start: int, span: int, position: int):
        if self._duration != duration:
            self._finish_drag()
        self._duration = duration
        self._span = max(1, min(span, duration))
        self._start = max(0, min(start, duration - self._span))
        self._position = max(0, min(position, duration))
        self.update()

    def _rail_rect(self) -> QRectF:
        return QRectF(1, 5, max(0, self.width() - 2), self.height() - 10)

    def _thumb_rect(self, rail: QRectF) -> QRectF:
        if not self._duration:
            return QRectF()
        width = min(rail.width(), max(self._MIN_THUMB, rail.width() * self._span / self._duration))
        remaining_ms = self._duration - self._span
        fraction = self._start / remaining_ms if remaining_ms else 0
        offset = (rail.width() - width) * fraction
        return QRectF(rail.left() + offset, 3, width, self.height() - 6)

    def _part(self, x: float) -> str | None:
        thumb = self._thumb_rect(self._rail_rect())
        if thumb.isEmpty() or not thumb.left() <= x <= thumb.right():
            return None
        handle = min(self._HANDLE, thumb.width() / 3)
        if x < thumb.left() + handle:
            return "left"
        if x > thumb.right() - handle:
            return "right"
        return "center" if self._span < self._duration else None

    def _set_hover(self, x: float):
        part = self._part(x)
        if part != self._hover:
            self._hover = part
            self.update()
        if part in ("left", "right"):
            self.setCursor(Qt.CursorShape.SizeHorCursor)
        elif part == "center":
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            self.unsetCursor()

    def paintEvent(self, event):
        palette = self._theme
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor(palette.track))
        rail = self._rail_rect()
        painter.setPen(QPen(QColor(palette.accent if self.hasFocus() else palette.rule), 1))
        painter.setBrush(QColor(palette.panel))
        painter.drawRoundedRect(rail, 4, 4)
        thumb = self._thumb_rect(rail)
        if thumb.isEmpty():
            painter.end()
            return

        active = self._drag.part if self._drag else self._hover
        painter.setPen(QPen(QColor(palette.waveform), 1))
        painter.setBrush(QColor(palette.active if active else palette.selected))
        painter.drawRoundedRect(thumb, 4, 4)
        for part, edge, direction in (("left", thumb.left(), 1), ("right", thumb.right(), -1)):
            painter.setPen(QPen(QColor(palette.accent if part == active else palette.muted), 1))
            x = edge + direction * min(5, thumb.width() / 4)
            painter.drawLine(QPointF(x, thumb.top() + 4), QPointF(x, thumb.bottom() - 4))

        # At very high zoom the thumb is widened for the mouse. Only the
        # overview playhead uses a full-track scale.
        overview_x = rail.left() + rail.width() * self._position / self._duration
        painter.setPen(QPen(QColor(palette.accent), 2))
        painter.drawLine(QPointF(overview_x, 1), QPointF(overview_x, self.height() - 1))
        painter.end()

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or not self._duration:
            super().mousePressEvent(event)
            return
        x = event.position().x()
        rail = self._rail_rect()
        thumb = self._thumb_rect(rail)
        part = self._part(x)
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        if part is None:
            if x < thumb.left():
                self._pan(self._start - self._span)
            elif x > thumb.right():
                self._pan(self._start + self._span)
            event.accept()
            return
        if part == "center":
            ms_per_pixel = (self._duration - self._span) / max(1, rail.width() - thumb.width())
        else:
            ms_per_pixel = self._span / max(1, thumb.width())
        self._drag = _RangeDrag(part, x, self._start, self._span, ms_per_pixel)
        if part == "center":
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        self.interaction_changed.emit(True)
        self.update()
        event.accept()

    def _pan(self, start: int):
        start = max(0, min(start, self._duration - self._span))
        if start != self._start:
            self.pan_requested.emit(start)

    def _move_range(self, x: float):
        drag = self._drag
        delta = round((x - drag.x) * drag.ms_per_pixel)
        if drag.part == "center":
            self._pan(drag.start_ms + delta)
            return
        start = drag.start_ms
        end = start + drag.span_ms
        if drag.part == "left":
            start = max(0, min(start + delta, end - 1))
        else:
            end = min(self._duration, max(start + 1, end + delta))
        requested = (start, end - start)
        if requested != (self._start, self._span):
            self.zoom_requested.emit(*requested)

    def mouseMoveEvent(self, event):
        x = event.position().x()
        if self._drag is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self._move_range(x)
        else:
            self._finish_drag()
            self._set_hover(x)
        event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._drag is not None:
            x = event.position().x()
            self._move_range(x)
            self._finish_drag()
            self._set_hover(x)
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def _finish_drag(self):
        if self._drag is not None:
            self._drag = None
            self.interaction_changed.emit(False)
            self.unsetCursor()
            self.update()

    def leaveEvent(self, event):
        self._hover = None
        if self._drag is None:
            self.unsetCursor()
        self.update()
        super().leaveEvent(event)

    def focusOutEvent(self, event):
        self._finish_drag()
        self.update()
        super().focusOutEvent(event)

    def focusInEvent(self, event):
        self.update()
        super().focusInEvent(event)

    def keyPressEvent(self, event):
        step = max(1, self._span // 10)
        offsets = {
            Qt.Key.Key_Left: -step,
            Qt.Key.Key_Right: step,
            Qt.Key.Key_PageUp: -self._span,
            Qt.Key.Key_PageDown: self._span,
            Qt.Key.Key_Home: -self._start,
            Qt.Key.Key_End: self._duration - self._start,
        }
        if event.key() in offsets:
            self._pan(self._start + offsets[event.key()])
            event.accept()
        elif event.key() == Qt.Key.Key_Escape and self._drag is not None:
            self._finish_drag()
            event.accept()
        else:
            super().keyPressEvent(event)
