"""Workspace for the spoken words and their marker times."""

from bisect import bisect_left, bisect_right
from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal, InvalidOperation

from PySide6.QtCore import QRect, Qt, Signal
from PySide6.QtGui import QFont, QPalette
from PySide6.QtWidgets import (
    QAbstractItemView, QBoxLayout, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QPushButton, QStyledItemDelegate, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from .desktop_theme import StudioPalette
from .desktop_transport import TransportButton
from .project import HISTORY_LIMIT, Cue, _parse_time, format_time
from .word_markers import clamp_marker_start, normalize_word_markers


def _marker_start(text: str) -> int:
    text = text.strip()
    if ':' in text:
        return _parse_time(text)
    try:
        seconds = Decimal(text)
    except InvalidOperation:
        raise ValueError('Enter a time as HH:MM:SS.mmm or in seconds.') from None
    if not seconds.is_finite() or not 0 <= seconds < 1_000_000_000:
        raise ValueError('Enter a valid nonnegative time.')
    milliseconds = seconds * 1000
    if milliseconds != milliseconds.to_integral_value():
        raise ValueError('Use at most three decimal places for seconds.')
    return int(milliseconds)


def _button(title: str, callback: Callable[[], None], *, primary=False) -> QPushButton:
    button = QPushButton(title)
    if primary:
        button.setObjectName('primary')
    button.clicked.connect(callback)
    return button


def _section(title: str) -> tuple[QFrame, QVBoxLayout, QHBoxLayout]:
    section = QFrame(objectName='section')
    layout = QVBoxLayout(section)
    layout.setContentsMargins(15, 11, 15, 12)
    layout.setSpacing(9)
    heading = QHBoxLayout()
    heading.addWidget(QLabel(title, objectName='sectionTitle'), 1)
    layout.addLayout(heading)
    return section, layout, heading


class _MarkerDelegate(QStyledItemDelegate):
    def __init__(self, parent):
        super().__init__(parent)
        self.active_row = -1

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        if index.row() == self.active_row:
            option.backgroundBrush = option.palette.brush(QPalette.ColorRole.Light)
            if index.column() == 1:
                font = QFont(option.font)
                font.setWeight(QFont.Weight.DemiBold)
                option.font = font

    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        if index.row() == self.active_row:
            underline = QRect(option.rect)
            underline.setTop(underline.bottom() - 1)
            painter.fillRect(underline, option.palette.brush(QPalette.ColorRole.Link))


class WordMarkerEditor(QWidget):
    """Edit a draft marker in the inspector and commit it to the track."""

    markersChanged = Signal(object)
    selectionChanged = Signal(object)

    def __init__(
        self,
        playhead: Callable[[], int],
        seek: Callable[[int], None],
        play_pause: Callable[[], None],
        export: Callable[[], None],
        parent=None,
        *,
        stop: Callable[[], None],
        add_caption: Callable[[], None] | None = None,
    ):
        super().__init__(parent)
        self._generated: list[Cue] = []
        self._duration_ms = 0
        self._playhead = playhead
        self._seek = seek
        self._track: list[Cue] = []
        self._starts: list[int] = []
        self._position_ms = playhead()
        self._custom: list[Cue] | None = None
        self._undo: list[list[Cue] | None] = []
        self._redo: list[list[Cue] | None] = []
        self._adding = False
        self._compact = False
        self.timeline_widget: QWidget | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(15)
        timeline, self.timeline_layout, timeline_header = _section('Audio timeline')
        self.playhead_label = QLabel(objectName='timeDisplay')
        self.playhead_label.setAccessibleName('Current playhead time')
        timeline_header.addWidget(self.playhead_label)
        self.play_button = TransportButton('play', play_pause, primary=True)
        timeline_header.addWidget(self.play_button)
        self.stop_button = TransportButton('stop', stop)
        timeline_header.addWidget(self.stop_button)
        layout.addWidget(timeline)
        self._timeline_panel = timeline

        self._content = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._content.setSpacing(15)
        markers, marker_layout, marker_header = _section('Word markers')
        self.count = QLabel(objectName='muted')
        marker_header.addWidget(self.count)
        self.add_caption_button = _button('Add caption…', add_caption) if add_caption is not None else None
        if self.add_caption_button is not None:
            self.add_caption_button.setToolTip('Open Line captions and add a caption at the playhead.')
            self.add_caption_button.hide()
            marker_header.addWidget(self.add_caption_button)
        self.table = QTableWidget(0, 3, markers)
        self.table.setObjectName('cueTable')
        self.table.setAccessibleName('Word markers')
        self.table.setHorizontalHeaderLabels(['Start', 'Word', 'Timing'])
        self.table.verticalHeader().setVisible(False)
        table_header = self.table.horizontalHeader()
        table_header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        table_header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        table_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        table_header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setShowGrid(False)
        self._marker_delegate = _MarkerDelegate(self.table)
        self.table.setItemDelegate(self._marker_delegate)
        self.table.currentCellChanged.connect(self._selection_changed)
        self.table.cellClicked.connect(self._click_word)
        self.table.cellDoubleClicked.connect(lambda row, column: self._jump())
        marker_layout.addWidget(self.table, 1)
        list_actions = QHBoxLayout()
        self.add_button = _button('Add at playhead', self._begin_add)
        list_actions.addWidget(self.add_button)
        self.undo_button = _button('Undo', self.undo)
        self.redo_button = _button('Redo', self.redo)
        list_actions.addWidget(self.undo_button)
        list_actions.addWidget(self.redo_button)
        list_actions.addStretch(1)
        self.reset_button = _button('Reset from captions', self._reset)
        list_actions.addWidget(self.reset_button)
        marker_layout.addLayout(list_actions)
        self._content.addWidget(markers, 1)

        inspector, inspector_layout, _ = _section('Edit marker')
        self._inspector = inspector
        self._inspector_default_width = inspector.maximumWidth()
        inspector.setMaximumWidth(370)
        self._fields = QGridLayout()
        self.time_edit = QLineEdit()
        self.time_edit.setToolTip('Enter HH:MM:SS.mmm or seconds.')
        self.word_edit = QLineEdit()
        time_label = QLabel('Start time')
        time_label.setBuddy(self.time_edit)
        self._word_label = QLabel('Word')
        self._word_label.setBuddy(self.word_edit)
        self._fields.addWidget(time_label, 0, 0)
        self._fields.addWidget(self.time_edit, 0, 1)
        self._fields.addWidget(self._word_label, 1, 0)
        self._fields.addWidget(self.word_edit, 1, 1)
        self._fields.setColumnStretch(1, 1)
        inspector_layout.addLayout(self._fields)
        self._seek_actions = QHBoxLayout()
        self.jump_button = _button('Jump to marker', self._jump)
        self._seek_actions.addWidget(self.jump_button)
        self.set_time_button = _button('Use playhead time', self._set_time)
        self._seek_actions.addWidget(self.set_time_button)
        inspector_layout.addLayout(self._seek_actions)
        self._edit_actions = QHBoxLayout()
        self.delete_button = _button('Delete', self._delete)
        self._edit_actions.addWidget(self.delete_button)
        self._edit_actions.addStretch(1)
        self.cancel_button = _button('Cancel', self._selection_changed)
        self._edit_actions.addWidget(self.cancel_button)
        self.save_button = _button('Save marker', self._save, primary=True)
        self._edit_actions.addWidget(self.save_button)
        inspector_layout.addLayout(self._edit_actions)
        self.error = QLabel()
        self.error.setWordWrap(True)
        self.error.hide()
        inspector_layout.addWidget(self.error)
        inspector_layout.addStretch(1)
        self._export_button = _button('Export audio and lyrics…', export)
        inspector_layout.addWidget(self._export_button)
        self._content.addWidget(inspector)
        layout.addLayout(self._content, 1)

        for field in (self.time_edit, self.word_edit):
            field.returnPressed.connect(self._save)
            field.textChanged.connect(self._clear_error)
        self._show_track(None)
        self.set_position(self._position_ms)

    def set_timeline_widget(self, widget: QWidget):
        if self.timeline_widget is not None and self.timeline_widget is not widget:
            self.timeline_layout.removeWidget(self.timeline_widget)
            self.timeline_widget.setParent(None)
        self.timeline_widget = widget
        self.timeline_layout.addWidget(widget)

    def set_compact(self, compact: bool):
        self._compact = compact
        self._timeline_panel.setVisible(not compact)
        self._content.setDirection(QBoxLayout.Direction.TopToBottom if compact else QBoxLayout.Direction.LeftToRight)
        self._inspector.setMaximumWidth(self._inspector_default_width if compact else 370)
        if compact:
            self._fields.addWidget(self._word_label, 0, 2)
            self._fields.addWidget(self.word_edit, 0, 3)
            self._edit_actions.insertWidget(1, self.set_time_button)
        else:
            self._fields.addWidget(self._word_label, 1, 0)
            self._fields.addWidget(self.word_edit, 1, 1)
            self._seek_actions.addWidget(self.set_time_button)
        self._fields.setColumnStretch(3, int(compact))
        self.add_button.setText('Add word' if compact else 'Add at playhead')
        if self.add_caption_button is not None:
            self.add_caption_button.setVisible(compact)
        for control in (self.undo_button, self.redo_button, self.jump_button, self._export_button):
            control.setVisible(not compact)
        self._update_actions()

    def set_position(self, milliseconds: int):
        self._position_ms = milliseconds
        self.playhead_label.setText(format_time(milliseconds, '.'))
        self._follow_playhead()

    def _follow_playhead(self):
        row = bisect_right(self._starts, self._position_ms) - 1
        if row >= 0 and self._position_ms >= self._track[row].end_ms:
            row = -1
        previous = self._marker_delegate.active_row
        if row == previous:
            return
        self._marker_delegate.active_row = row
        viewport = self.table.viewport()
        for changed_row in (previous, row):
            if changed_row >= 0:
                rect = self.table.visualItemRect(self.table.item(changed_row, 0))
                rect.setWidth(viewport.width())
                viewport.update(rect)
        self._reveal_playing_marker()

    def _reveal_playing_marker(self):
        row = self._marker_delegate.active_row
        if row >= 0 and self.table.isVisible():
            self.table.scrollToItem(self.table.item(row, 0))

    def showEvent(self, event):
        super().showEvent(event)
        self._reveal_playing_marker()

    def set_playing(self, playing: bool):
        self.play_button.set_playing(playing)

    def set_transport_theme(self, palette: StudioPalette):
        self.play_button.set_theme(palette)
        self.stop_button.set_theme(palette)

    def set_duration(self, duration_ms: int):
        self._duration_ms = duration_ms

    def set_track(self, generated: list[Cue], custom: list[Cue] | None, duration_ms: int):
        self._generated = list(generated)
        self.set_duration(duration_ms)
        visible = self._generated if custom is None else custom
        if self._custom == custom and self._track == visible:
            return
        current = self._selected_marker()
        self._show_track(custom, current.id if current else None)

    def select_marker(self, marker_id: str):
        row = next((i for i, marker in enumerate(self._track) if marker.id == marker_id), None)
        if row is not None:
            self.table.setCurrentCell(row, 0)
            self.table.scrollToItem(self.table.item(row, 0))

    def navigate(self, direction: int):
        if direction > 0:
            row = bisect_right(self._starts, self._position_ms)
        else:
            row = bisect_left(self._starts, self._position_ms) - 1
        if 0 <= row < len(self._track):
            marker = self._track[row]
            self.select_marker(marker.id)
            self._seek(marker.start_ms)

    def _show_track(self, custom: list[Cue] | None, selected_id: str | None = None):
        self._custom = list(custom) if custom is not None else None
        self._track = list(self._generated if custom is None else custom)
        self._starts = [marker.start_ms for marker in self._track]
        self._marker_delegate.active_row = -1
        self.count.setText(f'{len(self._track)} {"word" if len(self._track) == 1 else "words"}')
        self.reset_button.setEnabled(custom is not None)
        self.table.blockSignals(True)
        self.table.clearContents()
        self.table.setRowCount(len(self._track))
        for row, marker in enumerate(self._track):
            self.table.setItem(row, 0, QTableWidgetItem(format_time(marker.start_ms, '.')))
            self.table.setItem(row, 1, QTableWidgetItem(marker.text))
            if marker.alignment_status == 'estimated':
                timing = QTableWidgetItem('Estimated')
                timing.setToolTip('This word has an estimated timing. Listen and adjust its start time if needed.')
                self.table.setItem(row, 2, timing)
        row = next((i for i, marker in enumerate(self._track) if marker.id == selected_id), 0)
        self.table.setCurrentCell(row, 0) if self._track else self.table.setCurrentCell(-1, -1)
        self.table.blockSignals(False)
        self._update_history()
        self._selection_changed()
        self._follow_playhead()

    def _update_history(self):
        self.undo_button.setEnabled(bool(self._undo))
        self.redo_button.setEnabled(bool(self._redo))

    def clear_history(self):
        self._undo.clear()
        self._redo.clear()
        self._update_history()

    def undo(self):
        if self._undo:
            self._redo.append(self._custom)
            self._apply_history(self._undo.pop())

    def redo(self):
        if self._redo:
            self._undo.append(self._custom)
            self._apply_history(self._redo.pop())

    def _apply_history(self, custom: list[Cue] | None):
        marker = self._selected_marker()
        self._show_track(custom, marker.id if marker else None)
        self.markersChanged.emit(custom)

    def _replace_track(self, custom: list[Cue] | None, selected_id: str | None = None):
        if custom == self._custom:
            return
        self._undo.append(self._custom)
        del self._undo[:-HISTORY_LIMIT]
        self._redo.clear()
        self._show_track(custom, selected_id)
        self.markersChanged.emit(custom)

    def _selected_marker(self) -> Cue | None:
        row = self.table.currentRow()
        return self._track[row] if 0 <= row < len(self._track) else None

    def _selection_changed(self, *_):
        self._adding = False
        marker = self._selected_marker()
        self.time_edit.setText(format_time(marker.start_ms, '.') if marker else '')
        self.word_edit.setText(marker.text if marker else '')
        self._update_actions()
        self._clear_error()
        self.selectionChanged.emit(marker.id if marker else None)

    def _update_actions(self):
        selected = self._selected_marker() is not None and not self._adding
        for control in (self.jump_button, self.delete_button):
            control.setEnabled(selected)
        for control in (self.time_edit, self.word_edit, self.set_time_button, self.save_button):
            control.setEnabled(selected or self._adding)
        self.cancel_button.setVisible(self._adding)
        if self._compact:
            self.save_button.setText('Add word' if self._adding else 'Save word')
        else:
            self.save_button.setText('Add marker' if self._adding else 'Save marker')

    def _clear_error(self, *_):
        self.error.hide()

    def _playhead_start(self) -> int:
        start = max(0, self._playhead())
        return min(start, self._duration_ms - 1) if self._duration_ms > 0 else start

    def _begin_add(self):
        self.table.setCurrentCell(-1, -1)
        self._adding = True
        self._set_time()
        self.word_edit.clear()
        self._update_actions()
        self.word_edit.setFocus()

    def _set_time(self):
        self.time_edit.setText(format_time(self._playhead_start(), '.'))

    def _jump(self):
        if marker := self._selected_marker():
            self._seek(marker.start_ms)

    def _click_word(self, *_):
        if self._compact:
            self._jump()

    def _commit(self, markers: list[Cue], selected_id: str | None = None):
        try:
            edited = normalize_word_markers(markers, duration_ms=self._duration_ms)
        except ValueError as error:
            self.error.setText(str(error))
            self.error.show()
            return
        self._replace_track(edited, selected_id)

    def move_marker(self, marker_id: str, start_ms: int):
        for index, marker in enumerate(self._track):
            if marker.id == marker_id:
                start = clamp_marker_start(self._track, index, start_ms, self._duration_ms)
                self._edit_marker(marker, start, marker.text)
                return

    def _edit_marker(self, previous: Cue, start_ms: int, text: str):
        if start_ms == previous.start_ms and text == previous.text:
            return
        marker = replace(
            previous, start_ms=start_ms, end_ms=start_ms + previous.end_ms - previous.start_ms,
            text=text, alignment_status='manual',
        )
        self._commit([marker if other.id == marker.id else other for other in self._track], marker.id)

    def _save(self):
        if not self.save_button.isEnabled():
            return
        try:
            start = _marker_start(self.time_edit.text())
        except ValueError as error:
            self.error.setText(str(error))
            self.error.show()
            return
        text = self.word_edit.text()
        if self._adding:
            marker = Cue(start, start + 200, text, alignment_status='manual')
            self._commit([*self._track, marker], marker.id)
        elif previous := self._selected_marker():
            self._edit_marker(previous, start, text)

    def _delete(self):
        if marker := self._selected_marker():
            index = self.table.currentRow()
            remaining = [other for other in self._track if other.id != marker.id]
            selected_id = remaining[min(index, len(remaining) - 1)].id if remaining else None
            self._commit(remaining, selected_id)

    def _reset(self):
        self._replace_track(None)
