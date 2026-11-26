"""Exercise the range bar and edge scrubbing in both timeline workspaces."""

import os
from pathlib import Path
import subprocess
import sys


def test_timeline_range_bar_and_edge_scrub():
    env = dict(os.environ, QT_QPA_PLATFORM='offscreen')
    env.pop('QT_PLUGIN_PATH', None)
    env.pop('QT_QPA_PLATFORM_PLUGIN_PATH', None)
    result = subprocess.run(
        [sys.executable, '-B', '-c',
         'import runpy, sys; runpy.run_path(sys.argv[1])["_exercise_navigation"]()',
         str(Path(__file__).resolve())],
        cwd=Path(__file__).resolve().parents[1], env=env, stdin=subprocess.DEVNULL,
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _exercise_navigation():
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from lyric_studio.desktop_widgets import MarkerTimeline, Timeline

    app = QApplication([])
    left = Qt.MouseButton.LeftButton
    no_button = Qt.MouseButton.NoButton
    no_modifier = Qt.KeyboardModifier.NoModifier
    events = QEvent.Type

    def send(target, kind, x, y, button=no_button, buttons=no_button):
        point = QPointF(x, y)
        global_point = QPointF(target.mapToGlobal(point.toPoint()))
        app.sendEvent(target, QMouseEvent(kind, point, global_point, button, buttons, no_modifier))

    def press(target, x, y):
        send(target, events.MouseButtonPress, x, y, left, left)

    def move(target, x, y):
        send(target, events.MouseMove, x, y, buttons=left)

    def release(target, x, y):
        send(target, events.MouseButtonRelease, x, y, left)

    for timeline_type in (Timeline, MarkerTimeline):
        timeline = timeline_type()
        timeline.resize(1000, 185)
        timeline.set_media(120_000, [0.25, 0.5] * 100)
        timeline.set_position(60_000)
        timeline.set_zoom(4)
        seeks = []

        def seek(timestamp):
            seeks.append(timestamp)
            timeline.set_position(timestamp)

        timeline.seek_requested.connect(seek)
        timeline.show()
        app.processEvents()

        try:
            navigator = timeline.navigator
            assert navigator.isVisible()
            span, view_start = timeline.span, timeline.view_start
            thumb = navigator._thumb_rect(navigator._rail_rect())
            handle_x = thumb.right() - 4
            handle_y = thumb.center().y()
            press(navigator, handle_x, handle_y)
            move(navigator, handle_x - 60, handle_y)
            release(navigator, handle_x - 60, handle_y)
            assert timeline.span < span and timeline.position == 60_000
            assert timeline.view_start <= timeline.position <= timeline.view_start + timeline.span
            assert not seeks

            timeline.set_zoom(0)
            timeline.set_zoom(4)
            assert timeline.span == span and timeline.view_start == view_start
            center = navigator._thumb_rect(navigator._rail_rect()).center()
            press(navigator, center.x(), center.y())
            move(navigator, navigator.width() + 30, center.y())
            release(navigator, navigator.width() + 30, center.y())
            assert timeline.span == span and timeline.view_start == timeline.duration - span
            assert timeline.position < timeline.view_start and not seeks

            ruler_y = timeline.RULER_HEIGHT // 2
            indicator = timeline._playhead_indicator()
            assert indicator is not None
            reveal = indicator[0].center()
            press(timeline, reveal.x(), reveal.y())
            release(timeline, reveal.x(), reveal.y())
            assert timeline.view_start <= timeline.position <= timeline.view_start + timeline.span
            assert timeline._playhead_indicator() is None
            assert timeline.position == 60_000 and not seeks

            # A held click at the edge seeks once. Dragging starts edge scroll.
            track_edge = timeline.width() - timeline.PAD - 1
            stationary_view = timeline.view_start
            press(timeline, track_edge, ruler_y)
            QTest.qWait(100)
            assert timeline.view_start == stationary_view and len(seeks) == 1
            release(timeline, track_edge, ruler_y)

            right_edge = timeline.width() - timeline.PAD + 30
            press(timeline, timeline._x(timeline.view_start + timeline.span // 2), ruler_y)
            move(timeline, right_edge, ruler_y)
            before_hold = timeline.view_start
            QTest.qWait(180)
            assert timeline.view_start > before_hold
            assert timeline.position > 60_000
            release(timeline, right_edge, ruler_y)
            after_release = timeline.view_start, len(seeks)
            QTest.qWait(100)
            assert after_release == (timeline.view_start, len(seeks))

            press(timeline, timeline._x(timeline.view_start + timeline.span // 2), ruler_y)
            left_edge = timeline.GUTTER - 30
            move(timeline, left_edge, ruler_y)
            before_hold = timeline.view_start
            QTest.qWait(180)
            assert timeline.view_start < before_hold
            release(timeline, left_edge, ruler_y)
            assert 0 <= timeline.position <= timeline.duration
        finally:
            timeline.close()
            app.processEvents()
