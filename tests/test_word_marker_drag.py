"""Exercise dragging word markers through the desktop timeline."""

import os
from pathlib import Path
import subprocess
import sys


def test_word_marker_drag_persists_with_undo_and_redo(tmp_path):
    env = dict(os.environ, QT_QPA_PLATFORM='offscreen')
    env.pop('QT_PLUGIN_PATH', None)
    env.pop('QT_QPA_PLATFORM_PLUGIN_PATH', None)
    result = subprocess.run(
        [sys.executable, '-B', '-c',
         'import runpy, sys; runpy.run_path(sys.argv[1])["_exercise_drag"](sys.argv[2])',
         str(Path(__file__).resolve()), str(tmp_path)],
        cwd=Path(__file__).resolve().parents[1], env=env, stdin=subprocess.DEVNULL,
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _exercise_drag(directory):
    from PySide6.QtCore import QEvent, QPointF, QRect, QSettings, Qt
    from PySide6.QtGui import QKeyEvent, QMouseEvent
    from PySide6.QtWidgets import QApplication

    from lyric_studio.desktop import StudioWindow
    from lyric_studio.project import Cue, WordTiming, create_project, load_project

    root = Path(directory)
    source = root / 'fixture.wav'
    source.write_bytes(b'fixture media')
    project = create_project(root / 'session', source)
    cue = Cue(1000, 8000, 'Lead middle echo tail', words=[
        WordTiming(1000, 1400, 'Lead'),
        WordTiming(3400, 3490, 'middle'),
        WordTiming(3520, 3900, 'echo'),
        WordTiming(6000, 6500, 'tail'),
    ])
    project.replace_cues([cue])

    app = QApplication([])
    window = StudioWindow(settings=QSettings(str(root / 'studio.ini'), QSettings.Format.IniFormat))
    window.project = project
    window._set_opened(True)
    window.duration = 10_000
    window._set_timeline_media(window.duration, [0.25, 0.5] * 250)
    window._sync_cues()
    window.editor_switch.setCurrentIndex(1)
    window.resize(1000, 700)
    window.show()
    app.processEvents()

    timeline = window.marker_timeline
    editor = window.marker_editor
    changes, seeks = [], []
    editor.markersChanged.connect(changes.append)
    timeline.seek_requested.connect(seeks.append)
    left = Qt.MouseButton.LeftButton
    none = Qt.MouseButton.NoButton
    modifiers = Qt.KeyboardModifier.NoModifier
    events = QEvent.Type
    lane_y = timeline._lyrics_top() + 8

    def mouse(kind, x, button=none, buttons=none):
        point = QPointF(x, lane_y)
        app.sendEvent(timeline, QMouseEvent(kind, point, point, button, buttons, modifiers))

    def press(x):
        mouse(events.MouseButtonPress, x, left, left)

    def move(x):
        mouse(events.MouseMove, x, buttons=left)

    def release(x):
        mouse(events.MouseButtonRelease, x, left)

    def drag(start_ms, target_ms):
        start, target = timeline._x(start_ms), timeline._x(target_ms)
        press(start)
        move(target)
        release(target)

    try:
        original = list(timeline.cues)
        assert [marker.start_ms for marker in original] == [1000, 3400, 3520, 6000]
        echo = original[2]
        selection = timeline._x(echo.start_ms) - 3
        press(selection)
        release(selection)
        assert editor.table.currentRow() == 2
        assert window.position == echo.start_ms and seeks == [echo.start_ms]
        assert changes == [] and not editor.undo_button.isEnabled()

        timeline.set_zoom(2)
        assert timeline.view_start > 0
        target_ms = 4200
        target = timeline._x(target_ms)
        press(timeline._x(echo.start_ms) + 3)
        preview_region = QRect(round(target) - 3, lane_y - 3, 7, 7)
        before = timeline.grab(preview_region).toImage()
        move(target + 3)
        assert timeline.grab(preview_region).toImage() != before
        assert timeline.cues == original and project.word_markers is None
        assert changes == [] and not editor.undo_button.isEnabled()
        assert seeks == [echo.start_ms]
        release(target + 3)

        assert len(changes) == 1
        moved = project.word_markers[2]
        assert (moved.id, moved.text, moved.start_ms, moved.alignment_status) == (
            echo.id, echo.text, target_ms, 'manual',
        )
        assert editor.table.item(2, 0).text() == editor.time_edit.text() == '00:00:04.200'
        assert timeline.cues == project.word_markers and project.cues == [cue]
        editor.undo_button.click()
        assert project.word_markers is None and timeline.cues == original
        assert not editor.undo_button.isEnabled() and editor.redo_button.isEnabled()
        editor.redo_button.click()
        assert project.word_markers[2] == moved

        press(timeline._x(target_ms))
        move(timeline._x(4800))
        app.sendEvent(timeline, QKeyEvent(events.KeyPress, Qt.Key.Key_Escape, modifiers))
        release(timeline._x(4800))
        assert len(changes) == 3 and project.word_markers[2] == moved

        timeline.set_zoom(0)
        drag(target_ms, 6500)
        assert project.word_markers[2].start_ms == 5999
        drag(1000, -500)
        assert project.word_markers[0].start_ms == 0
        drag(6000, 10_500)
        assert project.word_markers[-1].start_ms == 9999
        assert [marker.id for marker in project.word_markers] == [marker.id for marker in original]

        assert window.save()
        reopened = load_project(project.file)
        assert reopened.word_markers == project.word_markers and reopened.cues == [cue]
    finally:
        window.close()
        app.processEvents()
