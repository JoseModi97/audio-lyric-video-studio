"""Check desktop caption edits and history in an isolated, offscreen Qt process."""

import os
from pathlib import Path
import subprocess
import sys


def test_timeline_edits_undo_and_redo(tmp_path):
    env = dict(os.environ, QT_QPA_PLATFORM='offscreen')
    env.pop('QT_PLUGIN_PATH', None)
    env.pop('QT_QPA_PLATFORM_PLUGIN_PATH', None)
    result = subprocess.run(
        [sys.executable, '-B', '-c',
         'import runpy, sys; runpy.run_path(sys.argv[1])["_check_timeline_history"](sys.argv[2])',
         str(Path(__file__).resolve()), str(tmp_path)],
        cwd=Path(__file__).resolve().parents[1], env=env, stdin=subprocess.DEVNULL,
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _check_timeline_history(folder):
    from dataclasses import replace

    from PySide6.QtCore import QSettings, Qt
    from PySide6.QtGui import QTextCursor
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from lyric_studio.desktop import StudioWindow
    from lyric_studio.project import Cue, Project, WordTiming, load_project

    folder = Path(folder)
    app = QApplication([])
    settings = QSettings(str(folder / 'studio.ini'), QSettings.Format.IniFormat)
    window = StudioWindow(settings=settings)
    original = Cue(500, 1500, 'First line', id='first',
                   words=[WordTiming(550, 950, 'First')], reference_text='First line')
    other = Cue(2000, 3000, 'Next line', id='second')
    trimmed = replace(original, start_ms=400, end_ms=1800)
    project = Project(folder, 'Fixture', folder / 'media.wav', '', cues=[original, other])
    window.project = project
    window._set_opened(True)
    window._sync_cues()
    window.show()
    window.activateWindow()
    window.timeline.setFocus()
    app.processEvents()

    try:
        assert not window.undo_button.isEnabled() and not window.redo_button.isEnabled()
        window.timeline.cue_trim_requested.emit('first', 400, 1800)
        assert project.cues == [trimmed, other] and window.selected_id == 'first'
        assert window.undo_button.isEnabled() and not window.redo_button.isEnabled()

        window.timeline.cue_delete_requested.emit('second')
        assert project.cues == [trimmed]
        window.undo_button.click()
        assert project.cues == [trimmed, other] and window.redo_action.isEnabled()

        window.timeline.setFocus()
        QTest.keyClick(window.timeline, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        assert project.cues == [original, other] and not window.undo_action.isEnabled()
        QTest.keyClick(window.timeline, Qt.Key.Key_Y, Qt.KeyboardModifier.ControlModifier)
        assert project.cues == [trimmed, other]
        window.redo_button.click()
        assert project.cues == [trimmed] and not window.redo_button.isEnabled()

        assert window.save()
        restored = load_project(project.file)
        assert restored.undo() and restored.cues == [trimmed, other]
        assert restored.redo() and restored.cues == [trimmed]

        window._select_row(0)
        window.cue_edit.moveCursor(QTextCursor.MoveOperation.End)
        window.cue_edit.setFocus()
        QTest.keyClicks(window.cue_edit, ' edited')
        assert project.cues[0].text == 'First line edited'
        QTest.keyClick(window.cue_edit, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        assert project.cues[0].text == original.text
        assert [cue.id for cue in project.cues] == ['first']
    finally:
        window.close()
        app.processEvents()
