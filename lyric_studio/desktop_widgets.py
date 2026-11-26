from __future__ import annotations

from bisect import bisect_right
from html import escape
from math import ceil, floor, log10

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QSizePolicy, QStyle, QStyledItemDelegate, QWidget

from .desktop_theme import PALETTES, StudioPalette
from .project import Cue


def timecode(milliseconds: int) -> str:
    seconds, ms = divmod(max(0, milliseconds), 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}.{ms:03}"


def matching_cue(cues: list[Cue], time_ms: int, starts: list[int]) -> int:
    # Overlapping imported cues can remain active after a later cue has ended.
    for row in range(bisect_right(starts, time_ms) - 1, -1, -1):
        if cues[row].start_ms <= time_ms < cues[row].end_ms:
            return row
    return -1


class CueTableModel(QAbstractTableModel):
    headings = ("Start", "End", "Lyric", "Alignment")

    def __init__(self, parent=None):
        super().__init__(parent)
        self.cues: list[Cue] = []
        self.starts: list[int] = []
        self.active = -1

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.cues)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headings)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return self.headings[section]
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        cue = self.cues[index.row()]
        column = index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            if column == 0:
                return timecode(cue.start_ms)
            if column == 1:
                return timecode(cue.end_ms)
            if column == 2:
                return cue.text.replace("\n", " ")
            if cue.confidence is None:
                return (cue.alignment_status or "Manual").replace("_", " ").replace("-", " ").title()
            status = (cue.alignment_status or "Detected").replace("_", " ").replace("-", " ").title()
            return f"{status} · {cue.confidence:.0%}"
        if role == Qt.ItemDataRole.ToolTipRole:
            tooltip = filter(None, (
                    f"Detected: {cue.detected_text}" if cue.detected_text else "",
                    f"Reference: {cue.reference_text}" if cue.reference_text else "",
                    f"Final: {cue.text}",
                    f"Unmatched: {', '.join(cue.unmatched_reference)}" if cue.unmatched_reference else "",
            ))
            return "<p>" + "<br>".join(escape(line) for line in tooltip) + "</p>"
        return None

    def reset_cues(self, cues: list[Cue]):
        self.beginResetModel()
        self.cues = list(cues)
        self.starts = [cue.start_ms for cue in cues]
        self.active = -1
        self.endResetModel()

    def update_cue(self, row: int, cue: Cue):
        self.cues[row] = cue
        self.dataChanged.emit(self.index(row, 0), self.index(row, len(self.headings) - 1))

    def set_position(self, milliseconds: int) -> int:
        previous = self.active
        self.active = matching_cue(self.cues, milliseconds, self.starts)
        if self.active != previous:
            for row in (previous, self.active):
                if row >= 0:
                    self.dataChanged.emit(self.index(row, 0), self.index(row, len(self.headings) - 1))
        return self.active


class CueDelegate(QStyledItemDelegate):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.palette = PALETTES["Dark"]

    @staticmethod
    def _font(option, column, active=False):
        font = QFont(option.font)
        if column in (0, 1):
            font.setFamily("Consolas")
        elif column == 2 and active:
            font.setWeight(QFont.Weight.DemiBold)
        return font

    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        text_width = QFontMetrics(self._font(option, index.column())).horizontalAdvance(str(index.data() or ""))
        return QSize(max(size.width(), text_width + 17), size.height())

    def paint(self, painter, option, index):
        palette = self.palette
        active = index.row() == index.model().active
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        column = index.column()
        painter.save()
        rect = option.rect
        if active or selected:
            painter.fillRect(rect, QColor(palette.active if active else palette.selected))
        if column == 0 and (active or selected):
            painter.fillRect(rect.x(), rect.y(), 3, rect.height(), QColor(palette.accent if active else palette.muted))
        painter.setPen(QColor(palette.rule))
        painter.drawLine(rect.bottomLeft(), rect.bottomRight())
        painter.setFont(self._font(option, column, active))
        cue = index.model().cues[index.row()]
        color = palette.accent if active and column != 2 else palette.ink
        if column == 3 and not active:
            color = palette.warning if cue.alignment_status == "review" else palette.muted
        painter.setPen(QColor(color))
        text = str(index.data() or "")
        inset = rect.adjusted(8, 0, -6, 0)
        text = painter.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, inset.width())
        painter.drawText(inset, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)
        if column == 0 and option.state & QStyle.StateFlag.State_HasFocus:
            painter.setPen(QPen(QColor(palette.accent), 1, Qt.PenStyle.DotLine))
            painter.drawLine(rect.topLeft(), rect.bottomLeft())
        painter.restore()


class Timeline(QWidget):
    seek_requested = Signal(int)
    zoom_changed = Signal(int)
    GUTTER = 94
    PAD = 10
    MIN_ZOOM = 0
    MAX_ZOOM = 60
    WHEEL_UNITS_PER_STEP = 120
    PIXEL_UNITS = 3

    def __init__(self, parent=None):
        super().__init__(parent)
        self.duration = 0
        self.position = 0
        self.view_start = 0
        self.zoom = self.MIN_ZOOM
        self._wheel_units = 0
        self.peaks: list[float] = []
        self.cues: list[Cue] = []
        self.selected_ids: set[str] = set()
        self.mark_in: int | None = None
        self.mark_out: int | None = None
        self.palette = PALETTES["Dark"]
        self.setMinimumHeight(84)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("Audio waveform and cue timeline")
        self.setToolTip("Scroll to zoom. Click or drag to seek. Use Left and Right for precise movement.")
        self.setCursor(Qt.CursorShape.SizeHorCursor)

    def set_theme(self, palette: StudioPalette):
        self.palette = palette
        self.update()

    @property
    def span(self) -> int:
        if self.duration <= 0:
            return 1
        return min(self.duration, max(1, round(self.duration / (2 ** (self.zoom * 0.325)))))

    def set_media(self, duration: int, peaks: list[float]):
        self.duration = max(0, duration)
        self.peaks = peaks
        self._wheel_units = 0
        self._fit_position()
        self.update()

    def set_zoom(self, zoom: int, *, anchor: float | None = None):
        zoom = max(self.MIN_ZOOM, min(self.MAX_ZOOM, zoom))
        if zoom == self.zoom:
            return
        timestamp = self.position if anchor is None else self.view_start + anchor * self.span
        self.zoom = zoom
        offset = self.span // 2 if anchor is None else anchor * self.span
        self.view_start = round(timestamp - offset)
        self._clamp_view_start()
        if anchor is None or zoom in (self.MIN_ZOOM, self.MAX_ZOOM):
            self._wheel_units = 0
        self.update()
        self.zoom_changed.emit(zoom)

    def set_position(self, milliseconds: int):
        position = max(0, milliseconds)
        if position != self.position:
            self.position = position
            self._fit_position()
        self.update()

    def _fit_position(self):
        if self.position < self.view_start or self.position >= self.view_start + self.span:
            self.view_start = self.position - self.span // 4
        self._clamp_view_start()

    def _clamp_view_start(self):
        self.view_start = max(0, min(self.view_start, self.duration - self.span))

    def _x(self, milliseconds: int) -> float:
        return self.GUTTER + (milliseconds - self.view_start) * (self.width() - self.GUTTER - self.PAD) / self.span

    def _ms(self, x: float) -> int:
        return int(self.view_start + (x - self.GUTTER) * self.span / max(1, self.width() - self.GUTTER - self.PAD))

    def _seek(self, x: float):
        if self.duration and x >= self.GUTTER:
            self.seek_requested.emit(max(0, min(self.duration, self._ms(x))))

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._seek(event.position().x())

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.MouseButton.LeftButton:
            self._seek(event.position().x())

    def wheelEvent(self, event):
        if event.phase() in (Qt.ScrollPhase.ScrollBegin, Qt.ScrollPhase.ScrollEnd):
            self._wheel_units = 0
        x = event.position().x()
        track_width = self.width() - self.GUTTER - self.PAD
        delta = event.angleDelta().y() or self.PIXEL_UNITS * event.pixelDelta().y()
        if not self.duration or not delta or track_width <= 0 or not self.GUTTER <= x <= self.GUTTER + track_width:
            event.ignore()
            return
        event.accept()
        if (delta > 0 and self.zoom == self.MAX_ZOOM) or (delta < 0 and self.zoom == self.MIN_ZOOM):
            self._wheel_units = 0
            return
        self._wheel_units += delta
        steps = int(self._wheel_units / self.WHEEL_UNITS_PER_STEP)
        if steps:
            self._wheel_units -= steps * self.WHEEL_UNITS_PER_STEP
            self.set_zoom(self.zoom + steps, anchor=(x - self.GUTTER) / track_width)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            direction = -1 if event.key() == Qt.Key.Key_Left else 1
            step = 1000 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 10
            self.seek_requested.emit(max(0, min(self.duration, self.position + direction * step)))
            event.accept()
        else:
            super().keyPressEvent(event)

    def paintEvent(self, event):
        palette = self.palette
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor(palette.track))
        ruler_height = 26
        lyrics_top = max(ruler_height + 24, self.height() - 37)
        middle = (ruler_height + lyrics_top) / 2
        width = self.width() - self.GUTTER - self.PAD
        painter.fillRect(QRectF(0, 0, self.GUTTER, self.height()), QColor(palette.panel))
        painter.fillRect(QRectF(self.GUTTER, lyrics_top, width, self.height() - lyrics_top), QColor(palette.field))
        painter.setPen(QColor(palette.muted))
        for name, top, bottom in (("Audio", ruler_height, lyrics_top), ("Lyrics", lyrics_top, self.height())):
            painter.drawText(QRectF(11, top, self.GUTTER - 16, bottom - top), Qt.AlignmentFlag.AlignVCenter, name)
        painter.setPen(QPen(QColor(palette.rule), 1))
        for y in (ruler_height, lyrics_top, self.height() - 1):
            painter.drawLine(QPointF(0, y), QPointF(self.width(), y))
        painter.drawLine(QPointF(self.GUTTER - 1, 0), QPointF(self.GUTTER - 1, self.height()))
        painter.setClipRect(QRectF(self.GUTTER, 0, width, self.height()))
        if self.mark_in is not None and self.mark_out is not None and self.mark_out > self.mark_in:
            left, right = self._x(self.mark_in), self._x(self.mark_out)
            painter.fillRect(QRectF(left, ruler_height, right - left, self.height() - ruler_height), QColor(palette.active))
        painter.setPen(QPen(QColor(palette.rule), 1))
        painter.drawLine(QPointF(self.GUTTER, middle), QPointF(self.width() - self.PAD, middle))
        if self.duration:
            self._paint_ruler(painter, ruler_height)
        if self.peaks and self.duration:
            self._paint_waveform(painter, middle, max(5, (lyrics_top - ruler_height - 10) / 2))
        elif self.duration:
            painter.setPen(QColor(palette.muted))
            painter.drawText(self.GUTTER + 12, round(middle - 9), "Waveform loading")
        self._paint_cues(painter, lyrics_top)
        if self.duration:
            x = self._x(self.position)
            painter.setPen(QPen(QColor(palette.accent), 2))
            painter.drawLine(QPointF(x, ruler_height - 5), QPointF(x, self.height()))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(palette.accent))
            painter.drawPolygon(QPolygonF([QPointF(x - 5, ruler_height - 6), QPointF(x + 5, ruler_height - 6), QPointF(x, ruler_height)]))
        painter.end()

    def _paint_ruler(self, painter: QPainter, top: float):
        count = max(1, (self.width() - self.GUTTER - self.PAD) // 112)
        ideal = self.span / count
        power = 10 ** floor(log10(max(1, ideal)))
        step = next((m * power for m in (1, 2, 5, 10) if m * power >= ideal), power)
        first = ceil(self.view_start / step) * step
        painter.save()
        font = QFont(painter.font())
        font.setFamily("Consolas")
        painter.setFont(font)
        for mark in range(first, self.view_start + self.span + 1, step):
            x = self._x(mark)
            painter.setPen(QPen(QColor(self.palette.rule), 1))
            painter.drawLine(QPointF(x, top - 5), QPointF(x, self.height()))
            painter.setPen(QColor(self.palette.muted))
            painter.drawText(QPointF(x + 5, top - 8), timecode(mark))
        painter.restore()

    def _paint_waveform(self, painter: QPainter, middle: float, amplitude: float):
        painter.setPen(QPen(QColor(self.palette.waveform), 1.2))
        per_ms = len(self.peaks) / self.duration
        for x in range(self.GUTTER, self.width() - self.PAD, 2):
            first = max(0, min(len(self.peaks) - 1, int(self._ms(x) * per_ms)))
            last = min(len(self.peaks), max(first + 1, ceil(self._ms(x + 2) * per_ms)))
            value = max(self.peaks[first:last])
            height = max(1.0, min(1.0, value) * amplitude)
            painter.drawLine(QPointF(x, middle - height), QPointF(x, middle + height))

    def _paint_cues(self, painter: QPainter, top: float):
        for cue in self.cues:
            if cue.end_ms <= self.view_start:
                continue
            if cue.start_ms >= self.view_start + self.span:
                break
            start = max(self.GUTTER, self._x(cue.start_ms))
            end = min(self.width() - self.PAD, self._x(cue.end_ms))
            rect = QRectF(start + 2, top + 5, max(2.0, end - start - 4), 26)
            active = cue.start_ms <= self.position < cue.end_ms
            color = self.palette.accent if active else self.palette.selected if cue.id in self.selected_ids else self.palette.active
            painter.setPen(QPen(QColor(self.palette.accent if active else self.palette.rule), 1))
            painter.setBrush(QColor(color))
            painter.drawRoundedRect(rect, 4, 4)
            if rect.width() > 24:
                painter.setPen(QColor(self.palette.accent_ink if active else self.palette.ink))
                available = max(1, int(rect.width()) - 11)
                label = painter.fontMetrics().elidedText(cue.text.replace("\n", " "), Qt.TextElideMode.ElideRight, available)
                painter.drawText(rect.adjusted(6, 0, -5, 0), Qt.AlignmentFlag.AlignVCenter, label)


class Preview(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.image = QImage()
        self.guides = True
        self.transparent = False
        self.safe_margin = 0.10
        self.palette = PALETTES["Dark"]
        self.setMinimumSize(285, 160)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setAccessibleName("Lyric video preview")

    def set_frame(self, image: QImage):
        self.image = image
        self.update()

    def set_theme(self, palette: StudioPalette):
        self.palette = palette
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(self.palette.track))
        if not self.image.isNull():
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            size = self.image.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
            target = QRectF((self.width() - size.width()) / 2, (self.height() - size.height()) / 2, size.width(), size.height())
            if self.transparent:
                step = 12
                painter.save()
                painter.setClipRect(target)
                for y in range(0, size.height(), step):
                    for x in range(0, size.width(), step):
                        color = QColor("#323844" if (x // step + y // step) % 2 else "#252b36")
                        painter.fillRect(QRectF(target.x() + x, target.y() + y, step, step), color)
                painter.restore()
            painter.drawImage(target, self.image)
            if self.guides:
                for fraction, opacity in ((self.safe_margin, 105), (self.safe_margin / 2, 70)):
                    x, y = target.width() * fraction, target.height() * fraction
                    color = QColor(self.palette.muted)
                    color.setAlpha(opacity)
                    painter.setPen(QPen(color, 1, Qt.PenStyle.DashLine))
                    painter.drawRect(target.adjusted(x, y, -x, -y))
        painter.end()
