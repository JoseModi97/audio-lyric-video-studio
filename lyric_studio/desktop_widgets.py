from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable
from dataclasses import dataclass
from html import escape
from math import ceil, floor, log10, log2

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QApplication, QSizePolicy, QStyle, QStyledItemDelegate, QWidget

from .desktop_theme import PALETTES, StudioPalette
from .project import Cue
from .timeline_navigation import TimelineNavigator
from .word_markers import clamp_marker_start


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


@dataclass
class _CueTrim:
    cue: Cue
    edge: str
    origin_x: float
    start_ms: int
    end_ms: int


class Timeline(QWidget):
    seek_requested = Signal(int)
    zoom_changed = Signal(int)
    cue_trim_requested = Signal(str, int, int)
    cue_delete_requested = Signal(str)
    GUTTER = 94
    TRACK_TITLE = "Lyrics"
    PAD = 10
    RULER_HEIGHT = 26
    MIN_ZOOM = 0
    MAX_ZOOM = 60
    WHEEL_UNITS_PER_STEP = 120
    PIXEL_UNITS = 3
    EDGE_TARGET_WIDTH = 7
    SCRUB_EDGE_WIDTH = 24
    ZOOM_STEP = 0.325

    def __init__(self, parent=None):
        super().__init__(parent)
        self.duration = 0
        self.position = 0
        self.view_start = 0
        self.zoom = self.MIN_ZOOM
        self._visible_span: int | None = None
        self._wheel_units = 0
        self.peaks: list[float] = []
        self.cues: list[Cue] = []
        self.selected_ids: set[str] = set()
        self.snap_time: Callable[[int], int] = lambda timestamp: timestamp
        self._trim: _CueTrim | None = None
        self._hovered_cue: str | None = None
        self._seeking = False
        self._scrub_x = 0.0
        self._scrub_scroll = QTimer(self)
        self._scrub_scroll.setInterval(25)
        self._scrub_scroll.timeout.connect(self._scroll_during_scrub)
        self.mark_in: int | None = None
        self.mark_out: int | None = None
        self.palette = PALETTES["Dark"]
        self.navigator = TimelineNavigator(self)
        self.navigator.pan_requested.connect(self.pan_to)
        self.navigator.zoom_requested.connect(self._set_navigator_range)
        self._navigator_dragging = False
        self.navigator.interaction_changed.connect(self._set_navigator_dragging)
        self.setMinimumHeight(84 + self.navigator.HEIGHT)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("Audio waveform and cue timeline")
        self.setToolTip("Drag the ruler or waveform to scrub. Hold near an edge to scroll while scrubbing. "
                        "Scroll to zoom or drag the navigation bar to pan. "
                        "Click the Playhead indicator to return to the current time. "
                        "Drag a lyric edge to trim or right-click a lyric to delete it.")
        self.setMouseTracking(True)

    def set_theme(self, palette: StudioPalette):
        self.palette = palette
        self.navigator.set_theme(palette)
        self.update()

    @property
    def span(self) -> int:
        if self.duration <= 0:
            return 1
        if self._visible_span is not None:
            return min(self.duration, self._visible_span)
        return self._span_for_zoom(self.zoom)

    def _span_for_zoom(self, zoom: int) -> int:
        return max(1, round(self.duration / (2 ** (zoom * self.ZOOM_STEP))))

    def _sync_navigator(self):
        self.navigator.set_view(self.duration, self.view_start, self.span, self.position)

    def _set_navigator_dragging(self, dragging: bool):
        self._navigator_dragging = dragging

    def pan_to(self, view_start: int):
        self.view_start = view_start
        self._clamp_view_start()
        self._sync_navigator()
        self.update()

    def _set_navigator_range(self, view_start: int, span: int):
        if not self.duration or self._seeking or self._trim is not None:
            return
        keep_playhead = self._playhead_visible()
        self._visible_span = max(self._span_for_zoom(self.MAX_ZOOM), min(span, self.duration))
        self.zoom = round(log2(self.duration / self.span) / self.ZOOM_STEP)
        self.zoom = max(self.MIN_ZOOM, min(self.MAX_ZOOM, self.zoom))
        self._wheel_units = 0
        self._set_zoom_view(view_start, keep_playhead)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.navigator.setGeometry(self.GUTTER, self._track_bottom(), self._track_width(), self.navigator.HEIGHT)

    def set_media(self, duration: int, peaks: list[float]):
        duration = max(0, duration)
        if duration != self.duration:
            self._visible_span = None
        self.duration = duration
        if duration:
            self.position = min(self.position, duration)
        self.peaks = peaks
        self._wheel_units = 0
        self._trim = None
        self._hovered_cue = None
        self._stop_scrub()
        self._fit_position()
        self._sync_navigator()
        self.update()

    def set_zoom(self, zoom: int, *, anchor: float | None = None):
        zoom = max(self.MIN_ZOOM, min(self.MAX_ZOOM, zoom))
        if zoom == self.zoom and self._visible_span is None:
            return
        keep_playhead = self._playhead_visible()
        timestamp = self.position if anchor is None else self.view_start + anchor * self.span
        self.zoom = zoom
        self._visible_span = None
        offset = self.span // 2 if anchor is None else anchor * self.span
        if anchor is None or zoom in (self.MIN_ZOOM, self.MAX_ZOOM):
            self._wheel_units = 0
        self._set_zoom_view(round(timestamp - offset), keep_playhead)

    def _set_zoom_view(self, view_start: int, keep_playhead: bool):
        if keep_playhead:
            view_start = min(self.position, max(self.position - self.span, view_start))
        self.pan_to(view_start)
        self.zoom_changed.emit(self.zoom)

    def set_position(self, milliseconds: int):
        position = max(0, min(milliseconds, self.duration) if self.duration else milliseconds)
        if position != self.position:
            self.position = position
            if self._trim is None and not self._seeking and not self._navigator_dragging:
                self._fit_position()
            self._sync_navigator()
        self.update()

    def _playhead_visible(self) -> bool:
        return self.view_start <= self.position <= self.view_start + self.span

    def reveal_playhead(self):
        self.pan_to(self.position - self.span // 2)

    def _fit_position(self):
        if not self._playhead_visible():
            self.view_start = self.position - self.span // 4
        self._clamp_view_start()

    def _clamp_view_start(self):
        self.view_start = max(0, min(self.view_start, self.duration - self.span))

    def _track_width(self) -> int:
        return max(0, self.width() - self.GUTTER - self.PAD)

    def _track_bottom(self) -> int:
        return self.height() - self.navigator.HEIGHT

    def _x(self, milliseconds: int) -> float:
        return self.GUTTER + (milliseconds - self.view_start) * self._track_width() / self.span

    def _ms(self, x: float) -> int:
        return int(self.view_start + (x - self.GUTTER) * self.span / max(1, self._track_width()))

    def _seek(self, x: float):
        if self.duration and self._track_width():
            x = max(self.GUTTER, min(x, self.GUTTER + self._track_width()))
            self.seek_requested.emit(max(0, min(self.duration, self._ms(x))))

    def _scrub_to(self, x: float):
        self._scrub_x = x
        self._seek(x)
        if self._scrub_pan_step():
            if not self._scrub_scroll.isActive():
                self._scrub_scroll.start()
        else:
            self._scrub_scroll.stop()

    def _scrub_pan_step(self) -> int:
        width = self._track_width()
        edge = min(self.SCRUB_EDGE_WIDTH, width / 3)
        if not self._seeking or edge == 0:
            return 0
        left = self.GUTTER + edge
        right = self.GUTTER + width - edge
        if self._scrub_x < left and self.view_start > 0:
            return -max(1, round(self.span / 35 * min(1, (left - self._scrub_x) / edge)))
        if self._scrub_x > right and self.view_start + self.span < self.duration:
            return max(1, round(self.span / 35 * min(1, (self._scrub_x - right) / edge)))
        return 0

    def _scroll_during_scrub(self):
        step = self._scrub_pan_step()
        if step:
            self.pan_to(self.view_start + step)
            self._seek(self._scrub_x)
        else:
            self._scrub_scroll.stop()

    def _stop_scrub(self):
        self._seeking = False
        self._scrub_scroll.stop()

    def _lyrics_top(self) -> int:
        return max(self.RULER_HEIGHT + 24, self._track_bottom() - 37)

    def _playhead_indicator(self) -> tuple[QRectF, str] | None:
        if not self.duration or self._playhead_visible():
            return None
        left = self.position < self.view_start
        label = "‹ Playhead" if left else "Playhead ›"
        width = min(self.fontMetrics().horizontalAdvance(label) + 14, self._track_width())
        x = self.GUTTER if left else self.GUTTER + self._track_width() - width
        return QRectF(x, 2, width, self.RULER_HEIGHT - 5), label

    def _cue_rect(self, start_ms: int, end_ms: int) -> QRectF:
        if end_ms <= self.view_start or start_ms >= self.view_start + self.span:
            return QRectF()
        start = max(self.GUTTER, self._x(start_ms))
        end = min(self.width() - self.PAD, self._x(end_ms))
        return QRectF(start + 2, self._lyrics_top() + 5, max(2.0, end - start - 4), 26)

    def _cue_hit(self, point: QPointF) -> tuple[Cue | None, str | None]:
        if not self.duration or not self.GUTTER <= point.x() <= self.width() - self.PAD:
            return None, None
        if not self._lyrics_top() + 5 <= point.y() <= self._lyrics_top() + 31:
            return None, None
        for cue in reversed(self.cues):
            rect = self._cue_rect(cue.start_ms, cue.end_ms)
            if not rect.contains(point):
                continue
            left = point.x() - rect.left() if cue.start_ms >= self.view_start else float("inf")
            right = rect.right() - point.x() if cue.end_ms <= self.view_start + self.span else float("inf")
            if min(left, right) <= min(self.EDGE_TARGET_WIDTH, rect.width() / 2):
                return cue, "start" if left <= right else "end"
            return cue, None
        return None, None

    def _update_hover(self, point: QPointF):
        cue, edge = self._cue_hit(point)
        indicator = self._playhead_indicator()
        if indicator and indicator[0].contains(point):
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self.setCursor(Qt.CursorShape.SizeHorCursor if edge else Qt.CursorShape.ArrowCursor)
        cue_id = cue.id if cue else None
        if self._hovered_cue != cue_id:
            self._hovered_cue = cue_id
            self.update()

    def _update_trim(self, x: float):
        trim = self._trim
        if trim is None:
            return
        track_width = max(1, self.width() - self.GUTTER - self.PAD)
        delta = round((x - trim.origin_x) * self.span / track_width)
        if trim.edge == "start":
            proposed = trim.cue.start_ms
            if delta:
                proposed = self.snap_time(proposed + delta)
            trim.start_ms = max(0, min(proposed, trim.end_ms - 1, self.duration - 1))
        else:
            proposed = trim.cue.end_ms
            if delta:
                proposed = self.snap_time(proposed + delta)
            trim.end_ms = max(trim.start_ms + 1, min(proposed, self.duration)) if delta else proposed
        self.update()

    def mousePressEvent(self, event):
        point = event.position()
        cue, edge = self._cue_hit(point)
        if event.button() == Qt.MouseButton.RightButton:
            if cue is not None and self._trim is None:
                self.cue_delete_requested.emit(cue.id)
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            indicator = self._playhead_indicator()
            if indicator and indicator[0].contains(point):
                self.reveal_playhead()
                self._update_hover(point)
                event.accept()
                return
            if cue is not None and edge is not None:
                self._trim = _CueTrim(cue, edge, point.x(), cue.start_ms, cue.end_ms)
                self._hovered_cue = cue.id
                self.setCursor(Qt.CursorShape.SizeHorCursor)
                self.update()
            elif (self.duration and self.GUTTER <= point.x() <= self.GUTTER + self._track_width()
                  and point.y() < self._track_bottom()):
                self._seeking = True
                self._scrub_x = point.x()
                self._seek(self._scrub_x)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        point = event.position()
        dragging = bool(event.buttons() & Qt.MouseButton.LeftButton)
        if self._trim is not None and dragging:
            self._update_trim(point.x())
        elif self._seeking and dragging:
            if point.x() != self._scrub_x:
                self._scrub_to(point.x())
        else:
            if self._seeking:
                self._stop_scrub()
            if self._trim is not None:
                self._trim = None
                self.update()
            self._update_hover(point)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._seeking:
            if event.position().x() != self._scrub_x:
                self._seek(event.position().x())
            self._stop_scrub()
            self._update_hover(event.position())
            event.accept()
            return
        if event.button() != Qt.MouseButton.LeftButton or self._trim is None:
            super().mouseReleaseEvent(event)
            return
        self._update_trim(event.position().x())
        trim = self._trim
        self._trim = None
        if (trim.start_ms, trim.end_ms) != (trim.cue.start_ms, trim.cue.end_ms):
            self.cue_trim_requested.emit(trim.cue.id, trim.start_ms, trim.end_ms)
        self._update_hover(event.position())
        self.update()
        event.accept()

    def leaveEvent(self, event):
        if self._trim is None:
            self._hovered_cue = None
            self.unsetCursor()
            self.update()
        super().leaveEvent(event)

    def focusOutEvent(self, event):
        self._stop_scrub()
        super().focusOutEvent(event)

    def hideEvent(self, event):
        self._stop_scrub()
        super().hideEvent(event)

    def wheelEvent(self, event):
        if self._trim is not None or self._seeking:
            event.accept()
            return
        if event.phase() in (Qt.ScrollPhase.ScrollBegin, Qt.ScrollPhase.ScrollEnd):
            self._wheel_units = 0
        x = event.position().x()
        track_width = self._track_width()
        delta = event.angleDelta().y() or self.PIXEL_UNITS * event.pixelDelta().y()
        horizontal = event.angleDelta().x() or self.PIXEL_UNITS * event.pixelDelta().x()
        if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            horizontal = horizontal or delta
        if self.duration and track_width and self.GUTTER <= x <= self.GUTTER + track_width and horizontal:
            amount = max(1, round(abs(horizontal) * self.span / (self.WHEEL_UNITS_PER_STEP * 8)))
            self.pan_to(self.view_start - amount if horizontal > 0 else self.view_start + amount)
            event.accept()
            return
        if not self.duration or not delta or track_width <= 0 or not self.GUTTER <= x <= self.GUTTER + track_width:
            event.ignore()
            return
        event.accept()
        if (delta > 0 and self.span <= self._span_for_zoom(self.MAX_ZOOM)) or (delta < 0 and self.span == self.duration):
            self._wheel_units = 0
            return
        self._wheel_units += delta
        steps = int(self._wheel_units / self.WHEEL_UNITS_PER_STEP)
        if steps:
            self._wheel_units -= steps * self.WHEEL_UNITS_PER_STEP
            self.set_zoom(self.zoom + steps, anchor=(x - self.GUTTER) / track_width)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape and self._seeking:
            self._stop_scrub()
            event.accept()
        elif event.key() == Qt.Key.Key_Escape and self._trim is not None:
            self._trim = None
            self.update()
            event.accept()
        elif event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right):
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
        ruler_height = self.RULER_HEIGHT
        lyrics_top = self._lyrics_top()
        middle = (ruler_height + lyrics_top) / 2
        width = self._track_width()
        bottom = self._track_bottom()
        painter.fillRect(QRectF(0, 0, self.GUTTER, self.height()), QColor(palette.panel))
        painter.fillRect(QRectF(self.GUTTER, lyrics_top, width, bottom - lyrics_top), QColor(palette.field))
        painter.setPen(QColor(palette.muted))
        for name, top, end in (("Audio", ruler_height, lyrics_top), (self.TRACK_TITLE, lyrics_top, bottom)):
            painter.drawText(QRectF(11, top, self.GUTTER - 16, end - top), Qt.AlignmentFlag.AlignVCenter, name)
        painter.setPen(QPen(QColor(palette.rule), 1))
        for y in (ruler_height, lyrics_top, bottom - 1):
            painter.drawLine(QPointF(0, y), QPointF(self.width(), y))
        painter.drawLine(QPointF(self.GUTTER - 1, 0), QPointF(self.GUTTER - 1, bottom))
        painter.setClipRect(QRectF(self.GUTTER, 0, width, bottom))
        if self.mark_in is not None and self.mark_out is not None and self.mark_out > self.mark_in:
            left, right = self._x(self.mark_in), self._x(self.mark_out)
            painter.fillRect(QRectF(left, ruler_height, right - left, bottom - ruler_height), QColor(palette.active))
        painter.setPen(QPen(QColor(palette.rule), 1))
        painter.drawLine(QPointF(self.GUTTER, middle), QPointF(self.width() - self.PAD, middle))
        indicator = self._playhead_indicator()
        if self.duration:
            self._paint_ruler(painter, ruler_height, indicator[0] if indicator else None)
        if self.peaks and self.duration:
            self._paint_waveform(painter, middle, max(5, (lyrics_top - ruler_height - 10) / 2))
        elif self.duration:
            painter.setPen(QColor(palette.muted))
            painter.drawText(self.GUTTER + 12, round(middle - 9), "Waveform loading")
        self._paint_cues(painter)
        if indicator:
            rect, label = indicator
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(palette.accent))
            painter.drawRoundedRect(rect, 4, 4)
            painter.setPen(QColor(palette.accent_ink))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, label)
        elif self.duration and width > 1:
            x = min(self._x(self.position), self.GUTTER + width - 1)
            painter.setPen(QPen(QColor(palette.accent), 2))
            painter.drawLine(QPointF(x, ruler_height - 5), QPointF(x, bottom))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(palette.accent))
            painter.drawPolygon(QPolygonF([QPointF(x - 5, ruler_height - 6), QPointF(x + 5, ruler_height - 6), QPointF(x, ruler_height)]))
        painter.end()

    def _paint_ruler(self, painter: QPainter, top: float, indicator: QRectF | None):
        count = max(1, (self.width() - self.GUTTER - self.PAD) // 112)
        ideal = self.span / count
        power = 10 ** floor(log10(max(1, ideal)))
        step = next((m * power for m in (1, 2, 5, 10) if m * power >= ideal), power)
        first = ceil(self.view_start / step) * step
        painter.save()
        font = QFont(painter.font())
        font.setFamily("Consolas")
        painter.setFont(font)
        metrics = painter.fontMetrics()
        for mark in range(first, self.view_start + self.span + 1, step):
            x = self._x(mark)
            painter.setPen(QPen(QColor(self.palette.rule), 1))
            painter.drawLine(QPointF(x, top - 5), QPointF(x, self._track_bottom()))
            text = timecode(mark)
            left = x + 5
            if indicator is None or left >= indicator.right() or left + metrics.horizontalAdvance(text) <= indicator.left():
                painter.setPen(QColor(self.palette.muted))
                painter.drawText(QPointF(left, top - 8), text)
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

    def _paint_cues(self, painter: QPainter):
        for cue in self.cues:
            if cue.start_ms >= self.view_start + self.span:
                break
            trim = self._trim if self._trim is not None and self._trim.cue.id == cue.id else None
            start_ms, end_ms = (trim.start_ms, trim.end_ms) if trim else (cue.start_ms, cue.end_ms)
            rect = self._cue_rect(start_ms, end_ms)
            if rect.isEmpty():
                continue
            active = start_ms <= self.position < end_ms
            color = self.palette.accent if active else self.palette.selected if cue.id in self.selected_ids else self.palette.active
            painter.setPen(QPen(QColor(self.palette.accent if active else self.palette.rule), 1))
            painter.setBrush(QColor(color))
            painter.drawRoundedRect(rect, 4, 4)
            if rect.width() > 24:
                painter.setPen(QColor(self.palette.accent_ink if active else self.palette.ink))
                available = max(1, int(rect.width()) - 11)
                label = painter.fontMetrics().elidedText(cue.text.replace("\n", " "), Qt.TextElideMode.ElideRight, available)
                painter.drawText(rect.adjusted(6, 0, -5, 0), Qt.AlignmentFlag.AlignVCenter, label)
            if rect.width() >= 14 and (trim is not None or self._hovered_cue == cue.id):
                painter.setPen(QPen(QColor(self.palette.accent_ink if active else self.palette.accent), 2))
                if start_ms >= self.view_start:
                    x = rect.left() + 4
                    painter.drawLine(QPointF(x, rect.top() + 8), QPointF(x, rect.bottom() - 8))
                if end_ms <= self.view_start + self.span:
                    x = rect.right() - 4
                    painter.drawLine(QPointF(x, rect.top() + 8), QPointF(x, rect.bottom() - 8))


@dataclass
class _MarkerDrag:
    marker: Cue
    index: int
    origin_x: float
    start_ms: int
    moved: bool = False


class MarkerTimeline(Timeline):
    marker_selected = Signal(str)
    marker_time_changed = Signal(str, int)
    TRACK_TITLE = "Markers"

    def __init__(self, parent=None):
        super().__init__(parent)
        self._marker_drag: _MarkerDrag | None = None
        self.setMinimumHeight(145)
        self.setAccessibleName("Audio waveform and word markers")
        self.setToolTip("Drag the ruler or waveform to scrub. Hold near an edge to scroll while scrubbing. "
                        "Scroll to zoom or drag the navigation bar to pan. "
                        "Click the Playhead indicator to return to the current time. Drag a word marker to retime it.")

    def set_media(self, duration: int, peaks: list[float]):
        self._cancel_marker_drag()
        super().set_media(duration, peaks)

    def _fit_position(self):
        if self._marker_drag is None:
            super()._fit_position()

    def _cue_hit(self, point: QPointF) -> tuple[Cue | None, str | None]:
        if not (self.duration and self.GUTTER <= point.x() <= self.width() - self.PAD
                and self._lyrics_top() <= point.y() < self._track_bottom()):
            return None, None
        timestamp = self._ms(point.x())
        marker = min(self.cues, key=lambda cue: abs(cue.start_ms - timestamp), default=None)
        if marker and abs(self._x(marker.start_ms) - point.x()) <= 8:
            return marker, None
        return None, None

    def mousePressEvent(self, event):
        point = event.position()
        marker, _ = self._cue_hit(point)
        if marker and event.button() == Qt.MouseButton.LeftButton:
            self._stop_scrub()
            self._marker_drag = _MarkerDrag(marker, self.cues.index(marker), point.x(), marker.start_ms)
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self._update_hover(point)
            self.marker_selected.emit(marker.id)
            event.accept()
        else:
            super().mousePressEvent(event)

    def _update_hover(self, point: QPointF):
        super()._update_hover(point)
        if self._hovered_cue is not None:
            self.setCursor(Qt.CursorShape.OpenHandCursor)

    def _move_marker(self, x: float):
        drag = self._marker_drag
        if drag is None:
            return
        offset = x - drag.origin_x
        if not drag.moved and abs(offset) < QApplication.startDragDistance():
            return
        drag.moved = True
        track_width = max(1, self.width() - self.GUTTER - self.PAD)
        delta = round(offset * self.span / track_width)
        proposed = self.snap_time(drag.marker.start_ms + delta) if delta else drag.marker.start_ms
        if drag.index < len(self.cues) and self.cues[drag.index] == drag.marker:
            drag.start_ms = clamp_marker_start(self.cues, drag.index, proposed, self.duration)
        else:
            drag.start_ms = drag.marker.start_ms
        self.setCursor(Qt.CursorShape.ClosedHandCursor)
        self.update()

    def mouseMoveEvent(self, event):
        if self._marker_drag is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self._move_marker(event.position().x())
            event.accept()
            return
        self._cancel_marker_drag()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        drag = self._marker_drag
        if drag is None or event.button() != Qt.MouseButton.LeftButton:
            super().mouseReleaseEvent(event)
            return
        self._move_marker(event.position().x())
        self._marker_drag = None
        if not drag.moved:
            self.seek_requested.emit(drag.marker.start_ms)
        elif drag.start_ms != drag.marker.start_ms:
            self.marker_time_changed.emit(drag.marker.id, drag.start_ms)
        self._update_hover(event.position())
        self.update()
        event.accept()

    def _cancel_marker_drag(self):
        if self._marker_drag is not None:
            self._marker_drag = None
            self.unsetCursor()
            self.update()

    def focusOutEvent(self, event):
        self._cancel_marker_drag()
        super().focusOutEvent(event)

    def keyPressEvent(self, event):
        if self._marker_drag is not None and event.key() == Qt.Key.Key_Escape:
            self._cancel_marker_drag()
            event.accept()
            return
        super().keyPressEvent(event)

    def wheelEvent(self, event):
        if self._marker_drag is not None:
            event.accept()
            return
        super().wheelEvent(event)

    def select_marker(self, marker_id: str | None):
        self.selected_ids = {marker_id} if marker_id is not None else set()
        self.update()

    def _paint_cues(self, painter: QPainter):
        top = self._lyrics_top()
        drag = self._marker_drag
        for index, marker in enumerate(self.cues):
            moving = drag is not None and drag.moved and marker == drag.marker
            start_ms = drag.start_ms if moving else marker.start_ms
            if start_ms < self.view_start:
                continue
            if start_ms >= self.view_start + self.span:
                break
            x = self._x(start_ms)
            selected = moving or marker.id in self.selected_ids or marker.id == self._hovered_cue
            color = QColor(self.palette.accent if selected else self.palette.waveform)
            if moving:
                painter.setPen(QPen(color, 1, Qt.PenStyle.DashLine))
                painter.drawLine(QPointF(x, self.RULER_HEIGHT), QPointF(x, top + 6))
            painter.setPen(QPen(color, 2 if selected else 1))
            painter.drawLine(QPointF(x, top + 7), QPointF(x, top + 29))
            painter.setBrush(color)
            painter.drawPolygon(QPolygonF([QPointF(x, top + 4), QPointF(x + 4, top + 8),
                                           QPointF(x, top + 12), QPointF(x - 4, top + 8)]))
            following = self.width()
            if index + 1 < len(self.cues):
                next_marker = self.cues[index + 1]
                following = self._x(drag.start_ms if drag is not None and next_marker == drag.marker else next_marker.start_ms)
            width = min(following, self.width() - self.PAD) - x - 12
            if width >= 22:
                painter.setPen(QColor(self.palette.ink if selected else self.palette.muted))
                text = painter.fontMetrics().elidedText(marker.text, Qt.TextElideMode.ElideRight, int(width))
                painter.drawText(QPointF(x + 8, top + 25), text)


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
