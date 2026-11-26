"""Verify the dedicated marker workspace through its normal controls."""

import os
from pathlib import Path
import subprocess
import sys


def test_word_marker_editor_retimes_validates_and_resets():
    environment = dict(os.environ, QT_QPA_PLATFORM='offscreen')
    environment.pop('QT_PLUGIN_PATH', None)
    environment.pop('QT_QPA_PLATFORM_PLUGIN_PATH', None)
    result = subprocess.run(
        [sys.executable, '-B', '-c', 'import runpy, sys; runpy.run_path(sys.argv[1])["_exercise"]()',
         str(Path(__file__).resolve())], cwd=Path(__file__).resolve().parents[1], env=environment,
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _exercise():
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QApplication, QLabel

    from lyric_studio.desktop_markers import WordMarkerEditor
    from lyric_studio.project import Cue

    app = QApplication([])
    now = 750
    events = []
    changes = []
    selections = []
    editor = WordMarkerEditor(lambda: now, lambda time: events.append(time),
                             lambda: events.append('play'), lambda: events.append('export'),
                             stop=lambda: events.append('stop'))
    editor.markersChanged.connect(changes.append)
    editor.selectionChanged.connect(selections.append)
    waveform = QLabel('waveform')
    editor.set_timeline_widget(waveform)
    assert waveform.parentWidget() is not None
    first = Cue(100, 350, 'Hello')
    last = Cue(900, 1150, 'world')
    editor.set_track([first, last], None, 2000)
    editor.show()
    app.processEvents()

    assert editor.playhead_label.text() == '00:00:00.750'
    assert editor.table.rowCount() == 2
    assert selections[-1] == first.id and editor.word_edit.text() == 'Hello'
    editor.select_marker(last.id)
    assert selections[-1] == last.id and editor.word_edit.text() == 'world'
    editor.jump_button.click()
    editor.play_button.click()
    editor.set_playing(True)
    assert editor.play_button.accessibleName() == 'Pause' and events == [900, 'play']
    assert editor.stop_button.accessibleName() == 'Stop'
    editor.stop_button.click()
    editor.set_playing(False)
    assert editor.play_button.accessibleName() == 'Play' and events[-1] == 'stop'

    editor.set_time_button.click()
    editor.word_edit.setText('(World)!')
    editor.set_duration(1800)
    editor.set_track([first, last], None, 2000)
    assert editor.word_edit.text() == '(World)!'
    editor.save_button.click()
    assert [(marker.start_ms, marker.text) for marker in changes[-1]] == [(100, 'Hello'), (750, 'World')]
    assert selections[-1] == last.id

    editor.time_edit.setText('0.100')
    editor.save_button.click()
    assert editor.error.isVisible() and len(changes) == 1
    editor.time_edit.setText('not a time')
    editor.save_button.click()
    assert editor.error.isVisible() and len(changes) == 1

    editor.add_button.click()
    assert editor.save_button.text() == 'Add marker' and selections[-1] is None
    editor.cancel_button.click()
    assert len(changes) == 1
    now = 1250
    editor.add_button.click()
    editor.word_edit.setText('Nice day')
    editor.save_button.click()
    assert editor.error.isVisible() and len(changes) == 1
    editor.word_edit.setText('(Again)')
    editor.save_button.click()
    assert len(changes) == 2 and changes[-1][-1].text == 'Again'
    assert changes[-1][-1].start_ms == 1250

    for _ in range(3):
        editor.delete_button.click()
    assert changes[-1] == [] and editor.table.rowCount() == 0
    assert selections[-1] is None
    editor.set_track([first, last], [], 2000)
    assert editor.table.rowCount() == 0
    editor.reset_button.click()
    assert changes[-1] is None and editor.table.rowCount() == 2
    editor.undo_button.click()
    assert changes[-1] == [] and editor.table.rowCount() == 0
    editor.redo_button.click()
    assert changes[-1] is None and editor.table.rowCount() == 2
    editor.clear_history()
    assert not editor.undo_button.isEnabled() and not editor.redo_button.isEnabled()

    markers = [Cue(i * 100 + 50, i * 100 + 100, f'word{i}') for i in range(60)]
    editor.set_track(markers, None, 6100)
    editor.select_marker(markers[0].id)
    editor.word_edit.setFocus()
    editor.word_edit.setText('unsaved word')
    app.processEvents()
    changes_before_playback = list(changes)
    selections_before_playback = list(selections)
    delegate = editor.table.itemDelegate()
    editor.set_position(markers[-1].start_ms)
    assert delegate.active_row == len(markers) - 1
    assert editor.table.verticalScrollBar().value() > 0
    assert editor.table.currentRow() == 0 and editor.word_edit.hasFocus()
    assert editor.word_edit.text() == 'unsaved word'
    assert changes == changes_before_playback and selections == selections_before_playback

    editor.set_position(markers[-1].end_ms)
    assert delegate.active_row == -1
    editor.set_position(markers[0].start_ms)
    assert delegate.active_row == 0 and editor.table.verticalScrollBar().value() == 0
    editor.hide()
    editor.set_position(markers[-1].start_ms)
    editor.show()
    app.processEvents()
    assert delegate.active_row == len(markers) - 1
    assert editor.table.verticalScrollBar().value() > 0
    editor.close()
    editor.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
