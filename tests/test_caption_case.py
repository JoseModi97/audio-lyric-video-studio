"""Verify case conversions and caption history through the Qt editing menus."""

import os
from pathlib import Path
import subprocess
import sys

from lyric_studio.text_case import capitalize_first, capitalize_words, sentence_case


def test_case_transforms_keep_punctuation_and_line_spacing():
    assert sentence_case('  «DÉJÀ!»  DON’T STOP.\n\n  TONE AT 3.14KHZ\tPULSE') == (
        '  «Déjà!»  Don’t stop.\n\n  Tone at 3.14khz\tpulse'
    )
    assert capitalize_words("  don't STOP\nROCK-AND-ROLL  2ND e\u0301CHO") == (
        "  Don't Stop\nRock-And-Roll  2nd E\u0301cho"
    )
    assert capitalize_first('  🙂 “ßETA”') == '  🙂 “SsETA”'
    assert sentence_case('  …\n  42!') == '  …\n  42!'


def test_caption_and_reference_case_menus(tmp_path):
    env = dict(os.environ, QT_QPA_PLATFORM='offscreen')
    env.pop('QT_PLUGIN_PATH', None)
    env.pop('QT_QPA_PLATFORM_PLUGIN_PATH', None)
    run = subprocess.run(
        [sys.executable, '-B', '-c',
         'import runpy, sys; runpy.run_path(sys.argv[1])["_check_case_menus"](sys.argv[2])',
         str(Path(__file__).resolve()), str(tmp_path)],
        cwd=Path(__file__).resolve().parents[1], env=env, stdin=subprocess.DEVNULL,
        capture_output=True, text=True, timeout=30,
    )
    assert run.returncode == 0, run.stdout + run.stderr


def _check_case_menus(folder):
    from dataclasses import replace

    from PySide6.QtCore import QItemSelectionModel, QSettings, QTimer
    from PySide6.QtGui import QTextCursor
    from PySide6.QtWidgets import QApplication, QPlainTextEdit, QPushButton

    from lyric_studio.desktop import StudioWindow
    from lyric_studio.project import Cue, Project, WordTiming, export_subtitles, load_project

    def choose(menu, title):
        next(action for action in menu.actions() if action.text() == title).trigger()

    folder = Path(folder)
    app = QApplication([])
    settings = QSettings(str(folder / 'studio.ini'), QSettings.Format.IniFormat)
    window = StudioWindow(settings=settings)
    first = Cue(0, 1500, '“HELLO.  WORLD!”', words=[WordTiming(10, 50, 'hello')],
                detected_text='hello world', reference_text='HELLO. WORLD!',
                alignment_status='matched', confidence=0.9)
    second = Cue(2000, 3000, 'DON’T STOP\nmoving')
    third = Cue(3500, 4000, 'unselected')
    originals = [first, second, third]
    project = Project(folder, 'Fixture', folder / 'media.wav', '', cues=originals,
                      reference_text='🙂 ßETA\nLEAVE ME')
    window.project = project
    window._set_opened(True)
    window._sync_cues(first.id)

    try:
        window.table.selectionModel().select(window.model.index(1, 0),
            QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
        assert window.caption_case_button.isEnabled()
        choose(window.caption_case_button.menu(), 'Sentence case')
        changed = [replace(first, text='“Hello.  World!”'), replace(second, text='Don’t stop\nMoving'), third]
        assert project.cues == window.timeline.cues == changed
        assert window._selected_rows() == [0, 1]
        assert window.active_text.text() == '“Hello.  World!”'
        choose(window.caption_case_button.menu(), 'Sentence case')
        window.undo_button.click()
        assert project.cues == originals
        assert not window.undo_button.isEnabled()
        window.redo_button.click()
        assert project.cues == changed
        assert window.save()
        assert load_project(project.file).cues == changed

        output = folder / 'test.srt'
        export_subtitles(project.cues, output)
        assert 'Don’t stop\nMoving' in output.read_text(encoding='utf-8')

        errors = []

        def edit_reference_dialog():
            dialog = app.activeModalWidget()
            try:
                editor = dialog.findChild(QPlainTextEdit)
                case_button = next(widget for widget in dialog.findChildren(QPushButton)
                                   if widget.text() == 'Change case')
                assert editor.find('ßETA')
                choose(case_button.menu(), 'UPPERCASE')
                assert editor.toPlainText() == '🙂 SSETA\nLEAVE ME'
                assert editor.textCursor().selectedText() == 'SSETA'
                editor.undo()
                assert editor.toPlainText() == project.reference_text
                editor.moveCursor(QTextCursor.MoveOperation.End)
                choose(case_button.menu(), 'lowercase')
                assert editor.toPlainText() == '🙂 ßeta\nleave me'
            except BaseException as error:
                errors.append(error)
            finally:
                dialog.accept()

        QTimer.singleShot(0, edit_reference_dialog)
        window.edit_reference()
        if errors:
            raise errors[0]
        assert project.reference_text == '🙂 ßeta\nleave me'

        formatted_sections = [
            replace(first, text='first chorus', section='Chorus'),
            replace(second, text='second chorus line', section='Chorus'),
            replace(third, text='next verse', section='Verse'),
            Cue(4300, 4700, 'later chorus', section='Chorus'),
            Cue(5000, 5500, 'unlabeled start'),
            Cue(5600, 5900, 'unlabeled finish'),
        ]
        project.replace_cues(formatted_sections)
        window._sync_cues(formatted_sections[1].id)
        section_menu = next(action.menu() for action in window.caption_case_button.menu().actions()
                            if action.text() == 'Whole section')
        choose(section_menu, 'UPPERCASE')
        expected = [replace(item, text=item.text.upper()) if row < 2 else item
                    for row, item in enumerate(formatted_sections)]
        assert project.cues == expected
        assert window._selected_rows() == [1]
        window.undo_button.click()
        assert project.cues == formatted_sections
        window.redo_button.click()
        assert project.cues == expected

        window.table.clearSelection()
        window._position_changed(5650)
        choose(section_menu, 'Capitalize Each Word')
        assert project.cues[:4] == expected[:4]
        assert [cue.text for cue in project.cues[4:]] == ['Unlabeled Start', 'Unlabeled Finish']
        window.undo_button.click()
        assert project.cues == expected
    finally:
        window.close()
        app.processEvents()
