"""Exercise the word-caption toggle through the editor's preview and save paths."""

import os
from pathlib import Path
import subprocess
import sys


def test_word_caption_mode_follows_speech_and_keeps_source_lines(tmp_path):
    environment = dict(os.environ, QT_QPA_PLATFORM='offscreen')
    environment.pop('QT_PLUGIN_PATH', None)
    environment.pop('QT_QPA_PLATFORM_PLUGIN_PATH', None)
    result = subprocess.run(
        [sys.executable, '-B', '-c',
         'import runpy, sys; runpy.run_path(sys.argv[1])["_check_preview"](sys.argv[2])',
         str(Path(__file__).resolve()), str(tmp_path)],
        cwd=Path(__file__).resolve().parents[1], env=environment, stdin=subprocess.DEVNULL,
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _check_preview(directory):
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication

    from lyric_studio.desktop import StudioWindow
    from lyric_studio.project import Cue, Project, WordTiming, load_project
    from lyric_studio.visuals import render_frame
    from lyric_studio.word_captions import word_captions

    app = QApplication([])
    folder = Path(directory)
    line = Cue(100, 1250, '(Hello), real words!', words=[
        WordTiming(180, 400, 'hello'),
        WordTiming(525, 750, 'real'),
        WordTiming(960, 1200, 'words'),
    ], detected_text='hello real words', reference_text='(Hello), real words!', alignment_status='matched')
    project = Project(folder, 'Preview test', folder / 'media.wav', '', cues=[line], style={'preset': 'context'})
    window = StudioWindow(settings=QSettings(str(folder / 'studio.ini'), QSettings.Format.IniFormat))
    try:
        window._use_project(project)
        window.seek(240)
        assert window.caption_mode.currentData() == 'line'
        assert window.active_text.text() == '(Hello), real words!'
        window.caption_mode.setCurrentIndex(window.caption_mode.findData('word'))
        assert window.active_text.text() == 'Hello'
        window.seek(500)
        assert window.active_text.text() == ''
        window.seek(550)
        assert window.active_text.text() == 'real'
        assert project.cues == [line] == window.timeline.cues
        words = word_captions(project.cues)
        style = project.style
        frame = render_frame(words, 550, 480, 270, style)
        assert frame == render_frame([words[1]], 550, 480, 270, style)
        assert frame != render_frame(words, 550, 480, 270, style | {'caption_mode': 'line'})

        window._select_row(0)
        window.cue_edit.setPlainText('(Hello), REAL words!')
        assert window.active_text.text() == 'REAL'
        window.undo()
        assert window.active_text.text() == 'real'
        assert project.cues == [line]

        assert window.save()
        reopened = load_project(project.file)
        assert reopened.style['caption_mode'] == 'word'
        window._use_project(reopened)
        assert window.caption_mode.currentData() == 'word'
        window.seek(1000)
        assert window.active_text.text() == 'words'
    finally:
        window.close()
        app.processEvents()
