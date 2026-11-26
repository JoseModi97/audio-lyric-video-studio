"""Verify the playback shortcut and icon controls in both project workspaces."""

import os
from pathlib import Path
import subprocess
import sys


def test_space_toggles_transport_without_interrupting_text_entry(tmp_path):
    environment = dict(os.environ, QT_QPA_PLATFORM='offscreen')
    environment.pop('QT_PLUGIN_PATH', None)
    environment.pop('QT_QPA_PLATFORM_PLUGIN_PATH', None)
    if sys.platform == 'win32':
        environment.setdefault('QT_QPA_FONTDIR', str(Path(os.environ.get('SystemRoot', 'C:/Windows')) / 'Fonts'))
    result = subprocess.run([
        sys.executable, '-B', '-c',
        'import runpy, sys; runpy.run_path(sys.argv[1])["_exercise"](sys.argv[2])',
        str(Path(__file__).resolve()), str(tmp_path),
    ], cwd=Path(__file__).resolve().parents[1], env=environment,
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr


def _exercise(directory):
    from PySide6.QtCore import QEvent, QSettings, Qt
    from PySide6.QtGui import QKeyEvent, QTextCursor
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QDialog, QLineEdit, QVBoxLayout

    from lyric_studio.desktop import QMediaPlayer, StudioWindow
    from lyric_studio.project import Cue, create_project

    class TestWindow(StudioWindow):
        def toggle_play(self):
            self.play_requests += 1

    root = Path(directory)
    source = root / 'fixture.wav'
    source.write_bytes(b'fixture media')
    project = create_project(root / 'session', source)
    project.replace_cues([Cue(100, 1_000, 'One word')])
    app = QApplication([])
    window = TestWindow(settings=QSettings(str(root / 'studio.ini'), QSettings.Format.IniFormat))
    window.play_requests = 0
    window.project = project
    window._set_opened(True)
    window._sync_cues(project.cues[0].id)
    window.resize(890, 650)
    window._set_scale(150)
    window.show()
    app.processEvents()

    def space(widget, modifiers=Qt.KeyboardModifier.NoModifier):
        widget.setFocus()
        QTest.keyClick(widget, Qt.Key.Key_Space, modifiers)

    try:
        tabs = window.editor_switch
        assert not tabs.usesScrollButtons()
        assert all(tabs.rect().contains(tabs.tabRect(index)) for index in range(tabs.count()))

        space(window.timeline)
        space(window.play)
        space(window.loop)
        assert window.play_requests == 3 and not window.loop.isChecked()
        space(window.timeline, Qt.KeyboardModifier.ControlModifier)
        assert window.play_requests == 4
        for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            app.sendEvent(window.timeline, QKeyEvent(kind, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier, ' ', True))
        assert window.play_requests == 4

        window.cue_edit.moveCursor(QTextCursor.MoveOperation.End)
        word = window.cue_edit.toPlainText()
        space(window.cue_edit)
        assert window.cue_edit.toPlainText() == word + ' ' and window.play_requests == 4

        tabs.setCurrentIndex(1)
        marker = window.marker_editor
        space(marker.table)
        space(marker.play_button)
        assert window.play_requests == 6
        marker.word_edit.setCursorPosition(len(marker.word_edit.text()))
        word = marker.word_edit.text()
        space(marker.word_edit)
        assert marker.word_edit.text() == word + ' ' and window.play_requests == 6

        if QMediaPlayer is not None:
            window._playback_state(QMediaPlayer.PlaybackState.PlayingState)
            assert window.play.accessibleName() == marker.play_button.accessibleName() == 'Pause'
            window._playback_state(QMediaPlayer.PlaybackState.PausedState)
        assert window.play.accessibleName() == marker.play_button.accessibleName() == 'Play'
        assert window.stop_button.accessibleName() == marker.stop_button.accessibleName() == 'Stop'
        for button in (window.play, window.stop_button, marker.play_button, marker.stop_button):
            assert button.text() == '' and not button.icon().isNull()
        for stop_button in (marker.stop_button, window.stop_button):
            window._position_changed(500)
            stop_button.click()
            assert window.position == 0

        dialog = QDialog(window)
        dialog.setModal(True)
        field = QLineEdit('Two', dialog)
        QVBoxLayout(dialog).addWidget(field)
        dialog.show()
        app.processEvents()
        field.setCursorPosition(len(field.text()))
        space(field)
        assert field.text() == 'Two ' and window.play_requests == 6
        dialog.close()
    finally:
        window.close()
