"""Exercise caption edge gestures through Qt mouse events in an offscreen process."""

import os
from pathlib import Path
import subprocess
import sys


def test_timeline_caption_mouse_gestures():
    env = dict(os.environ, QT_QPA_PLATFORM='offscreen')
    env.pop('QT_PLUGIN_PATH', None)
    env.pop('QT_QPA_PLATFORM_PLUGIN_PATH', None)
    result = subprocess.run(
        [sys.executable, '-B', '-c',
         'import runpy, sys; runpy.run_path(sys.argv[1])["_check_caption_mouse_gestures"]()',
         str(Path(__file__).resolve())],
        cwd=Path(__file__).resolve().parents[1], env=env, stdin=subprocess.DEVNULL,
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _check_caption_mouse_gestures():
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QKeyEvent, QMouseEvent
    from PySide6.QtWidgets import QApplication

    from lyric_studio.desktop_widgets import Timeline
    from lyric_studio.project import Cue

    app = QApplication([])
    timeline = Timeline()
    timeline.resize(1000, 160)
    timeline.set_media(10_000, [])
    timeline.snap_time = lambda timestamp: round(timestamp / 100) * 100
    first = Cue(2_000, 4_000, 'First cue')
    second = Cue(3_000, 5_000, 'Top overlapping cue')
    tiny = Cue(9_010, 9_011, 'Tiny cue')
    timeline.cues = [first, second, tiny]
    trims, deletions, seeks = [], [], []
    timeline.cue_trim_requested.connect(lambda *values: trims.append(values))
    timeline.cue_delete_requested.connect(deletions.append)
    timeline.seek_requested.connect(seeks.append)

    event = QEvent.Type
    left = Qt.MouseButton.LeftButton
    right = Qt.MouseButton.RightButton
    none = Qt.MouseButton.NoButton
    modifiers = Qt.KeyboardModifier.NoModifier

    def mouse(kind, x, y, button=none, buttons=none):
        point = QPointF(x, y)
        QApplication.sendEvent(timeline, QMouseEvent(kind, point, point, button, buttons, modifiers))

    first_clip = timeline._cue_rect(first.start_ms, first.end_ms)
    second_clip = timeline._cue_rect(second.start_ms, second.end_ms)
    tiny_clip = timeline._cue_rect(tiny.start_ms, tiny.end_ms)
    y = first_clip.center().y()

    try:
        start_handle = first_clip.left() + 1
        mouse(event.MouseMove, start_handle, y)
        assert timeline.cursor().shape() == Qt.CursorShape.SizeHorCursor
        mouse(event.MouseButtonPress, start_handle, y, left, left)
        new_start = start_handle + timeline._x(1_177) - timeline._x(2_000)
        mouse(event.MouseMove, new_start, y, buttons=left)
        assert (timeline._trim.start_ms, timeline._trim.end_ms) == (1_200, 4_000)
        assert trims == [] and timeline.cues[0] == first
        mouse(event.MouseButtonRelease, new_start, y, left)
        assert trims == [(first.id, 1_200, 4_000)] and seeks == []

        end_handle = second_clip.right() - 1
        mouse(event.MouseButtonPress, end_handle, y, left, left)
        mouse(event.MouseButtonRelease, timeline.width() + 100, y, left)
        assert trims[-1] == (second.id, 3_000, 10_000)

        mouse(event.MouseButtonPress, start_handle, y, left, left)
        mouse(event.MouseMove, new_start, y, buttons=left)
        QApplication.sendEvent(timeline, QKeyEvent(event.KeyPress, Qt.Key.Key_Escape, modifiers))
        mouse(event.MouseMove, start_handle, y, buttons=left)
        mouse(event.MouseButtonRelease, start_handle, y, left)
        assert len(trims) == 2 and seeks == []

        mouse(event.MouseButtonPress, timeline._x(3_500), y, right, right)
        mouse(event.MouseButtonPress, tiny_clip.center().x(), y, right, right)
        mouse(event.MouseButtonPress, timeline._x(3_500), 60, right, right)
        mouse(event.MouseButtonPress, timeline._x(6_000), y, right, right)
        assert deletions == [second.id, tiny.id]

        mouse(event.MouseButtonPress, timeline._x(3_500), 60, left, left)
        mouse(event.MouseMove, timeline._x(3_600), 60, buttons=left)
        mouse(event.MouseButtonRelease, timeline._x(3_600), 60, left)
        assert seeks == [3_500, 3_600]
    finally:
        timeline.close()
        app.processEvents()
