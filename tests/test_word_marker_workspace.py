"""Check the workspace switch and how editor changes reach the preview and project."""

import os
from pathlib import Path
import subprocess
import sys


def test_two_editor_workspaces_share_the_saved_marker_track(tmp_path):
    completed = subprocess.run([
        sys.executable, '-B', '-c',
        'import runpy, sys; runpy.run_path(sys.argv[1])["_exercise_workspace"](sys.argv[2])',
        str(Path(__file__).resolve()), str(tmp_path),
    ], cwd=Path(__file__).resolve().parents[1], env=os.environ | {'QT_QPA_PLATFORM': 'offscreen'},
        stdin=subprocess.DEVNULL, capture_output=True, encoding='utf-8', errors='replace', timeout=30)
    assert completed.returncode == 0, completed.stdout + completed.stderr


def _exercise_workspace(directory):
    from PySide6.QtCore import QPoint, QSettings, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from lyric_studio.desktop import StudioWindow
    from lyric_studio.project import Cue, WordTiming, create_project, load_project

    root = Path(directory)
    source = root / 'fixture.wav'
    source.write_bytes(b'fixture media')
    project = create_project(root / 'session', source)
    cue = Cue(100, 1_000, '(Meet) me', words=[WordTiming(230, 450, 'Meet'), WordTiming(640, 800, 'me')])
    project.replace_cues([cue])

    app = QApplication([])
    window = StudioWindow(settings=QSettings(str(root / 'studio.ini'), QSettings.Format.IniFormat))
    window.project = project
    window._set_opened(True)
    window._set_timeline_media(1_500, [0.3, 0.6] * 250)
    window._sync_cues()
    window.resize(1000, 700)
    window.show()
    app.processEvents()

    def open_editor(index):
        click = window.editor_switch.tabRect(index).center()
        QTest.mouseClick(window.editor_switch, Qt.MouseButton.LeftButton, pos=click)
        assert window.editors.currentIndex() == index

    try:
        assert window.editor_switch.tabText(0) == 'Caption Editor'
        assert window.editor_switch.tabText(1) == 'Word Markers'
        open_editor(1)
        editor = window.marker_editor
        assert editor.table.rowCount() == 2
        timeline = window.marker_timeline
        second_point = QPoint(round(timeline._x(640)), timeline._lyrics_top() + 8)
        QTest.mouseClick(timeline, Qt.MouseButton.LeftButton, pos=second_point)
        assert editor.table.currentRow() == 1 and window.position == 640

        editor.word_edit.setText('(you!)')
        editor.time_edit.setText('0.710')
        editor.save_button.click()
        assert project.word_markers[1].text == 'you'
        assert project.word_markers[1].start_ms == 710
        assert window.save()
        assert load_project(project.file).word_markers == project.word_markers

        open_editor(0)
        window.caption_mode.setCurrentIndex(window.caption_mode.findData('word'))
        window._position_changed(720)
        assert window.active_text.text() == 'you'
        assert window.model.cues == [cue]
        open_editor(1)
        assert editor.table.item(1, 1).text() == 'you'
    finally:
        window.close()
