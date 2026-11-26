"""Exercise timeline wheel input in an isolated, offscreen Qt process."""

import os
from pathlib import Path
import subprocess
import sys


def test_timeline_zoom_links_wheel_and_slider(tmp_path):
    env = dict(os.environ, QT_QPA_PLATFORM='offscreen')
    env.pop('QT_PLUGIN_PATH', None)
    env.pop('QT_QPA_PLATFORM_PLUGIN_PATH', None)
    result = subprocess.run(
        [sys.executable, '-B', '-c',
         'import runpy, sys; runpy.run_path(sys.argv[1])["_check_wheel_zoom"](sys.argv[2])',
         str(Path(__file__).resolve()), str(tmp_path / 'studio.ini')],
        cwd=Path(__file__).resolve().parents[1], env=env, stdin=subprocess.DEVNULL,
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _check_wheel_zoom(settings_path):
    from PySide6.QtCore import QPoint, QPointF, QSettings, Qt
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtWidgets import QApplication

    from lyric_studio.desktop import StudioWindow

    app = QApplication([])
    settings = QSettings(settings_path, QSettings.Format.IniFormat)
    window = StudioWindow(settings=settings)
    timeline = window.timeline
    timeline.resize(1000, 160)
    timeline.set_media(120_000, [])
    timeline.set_position(2_500)
    seeks = []
    timeline.seek_requested.connect(seeks.append)
    pointer = QPointF(timeline.GUTTER + 600, 57)

    def wheel(angle=0, pixels=0, horizontal=0):
        event = QWheelEvent(
            pointer, pointer, QPoint(0, pixels), QPoint(horizontal, angle), Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False,
        )
        timeline.wheelEvent(event)

    try:
        initial_span = timeline.span
        wheel(angle=120)
        assert timeline.zoom == window.zoom.value() == 1
        assert 1.24 < initial_span / timeline.span < 1.26
        assert timeline.view_start <= timeline.position <= timeline.view_start + timeline.span
        assert timeline.position == 2_500 and seeks == []

        anchored_start = timeline.view_start
        timeline.set_position(2_500)
        assert timeline.view_start == anchored_start
        timeline.set_position(2_501)
        assert timeline.view_start == anchored_start

        wheel(angle=-120)
        assert timeline.zoom == window.zoom.value() == timeline.MIN_ZOOM
        assert timeline.view_start == 0
        timeline.set_position(60_000)
        timestamp = timeline._ms(pointer.x())
        wheel(angle=120)
        assert abs(timeline._ms(pointer.x()) - timestamp) <= 1
        assert timeline.view_start <= timeline.position <= timeline.view_start + timeline.span
        wheel(angle=-120)
        wheel(angle=-120)
        wheel(horizontal=120)
        assert timeline.zoom == timeline.MIN_ZOOM

        wheel(angle=60)
        assert timeline.zoom == timeline.MIN_ZOOM
        wheel(angle=60)
        assert timeline.zoom == 1
        wheel(pixels=20)
        assert timeline.zoom == 1
        wheel(pixels=20)
        assert timeline.zoom == window.zoom.value() == 2

        timeline.set_position(60_000)
        window.zoom.setValue(7)
        assert timeline.zoom == 7
        assert timeline.view_start == timeline.position - timeline.span // 2

        window.zoom.setValue(window.zoom.maximum())
        wheel(angle=120)
        wheel(angle=60)
        assert timeline.zoom == window.zoom.value() == timeline.MAX_ZOOM
        wheel(angle=-120)
        assert timeline.zoom == window.zoom.value() == timeline.MAX_ZOOM - 1
        assert timeline.position == 60_000 and seeks == []

        timeline.set_position(timeline.duration + 1)
        window.zoom.setValue(6)
        assert timeline.position == timeline.view_start + timeline.span == timeline.duration
        assert seeks == []
    finally:
        window.close()
        app.processEvents()
