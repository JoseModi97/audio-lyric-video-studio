"""Exercise the Recent projects deletion controls in an isolated Qt session."""

import os
from pathlib import Path
import subprocess
import sys


def test_recent_project_delete_requires_confirmation_and_updates_home(tmp_path):
    completed = subprocess.run([
        sys.executable, '-B', '-c',
        'import runpy, sys; runpy.run_path(sys.argv[1])["_check_recent_deletion"](sys.argv[2])',
        str(Path(__file__).resolve()), str(tmp_path),
    ], cwd=Path(__file__).resolve().parents[1], env=os.environ | {'QT_QPA_PLATFORM': 'offscreen'},
        stdin=subprocess.DEVNULL, capture_output=True, encoding='utf-8', errors='replace', timeout=30)
    assert completed.returncode == 0, completed.stdout + completed.stderr


def _check_recent_deletion(directory):
    from PySide6.QtCore import QSettings, QTimer, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton

    from lyric_studio.desktop import StudioWindow
    from lyric_studio.project import create_project

    root = Path(directory)
    audio = root / 'original audio.wav'
    audio.write_bytes(b'recording')
    target = create_project(root / 'lyric session', audio, 'A long lyric project name')
    other = create_project(root / 'another session', audio, 'Another project')
    unrelated = target.root / 'notes.txt'
    unrelated.write_text('personal notes', encoding='utf-8')

    app = QApplication([])
    settings = QSettings(str(root / 'recent.ini'), QSettings.Format.IniFormat)
    settings.setValue('recentProjects', [str(target.file), str(other.file)])
    settings.setValue('recentProjectDetails', {
        str(target.file): {'name': target.name, 'media': audio.name},
        str(other.file): {'name': other.name},
    })
    window = StudioWindow(settings=settings)
    window.resize(890, 650)
    window.show()
    app.processEvents()

    row = window.recent.itemWidget(window.recent.item(0))
    remove = next(button for button in row.findChildren(QPushButton) if button.text() == 'Delete…')
    assert remove.accessibleName() == f'Delete project {target.name}'
    assert row.rect().contains(remove.geometry())

    def respond(accept):
        errors = []

        def choose():
            dialog = app.activeModalWidget()
            try:
                assert isinstance(dialog, QMessageBox)
                assert dialog.windowTitle() == 'Delete project'
                assert target.name in dialog.text()
                assert str(target.file) in dialog.informativeText()
                assert dialog.defaultButton() == dialog.button(QMessageBox.StandardButton.Cancel)
                if accept:
                    delete = next(button for button in dialog.buttons()
                                  if dialog.buttonRole(button) == QMessageBox.ButtonRole.DestructiveRole)
                    QTest.mouseClick(delete, Qt.MouseButton.LeftButton)
                else:
                    QTest.keyClick(dialog, Qt.Key.Key_Return)
            except BaseException as error:
                errors.append(error)
                if dialog:
                    dialog.reject()

        QTimer.singleShot(0, choose)
        remove.click()
        if errors:
            raise errors[0]

    try:
        respond(False)
        assert target.file.is_file()
        assert window.recent.count() == 2

        errors = []
        window._error = lambda title, message: errors.append(title)
        window.project = target
        remove.click()
        assert errors == ['Project is open'] and target.file.is_file()
        window.project = None

        respond(True)
        assert not errors[1:]
        assert not target.file.exists()
        assert unrelated.read_text(encoding='utf-8') == 'personal notes'
        assert audio.read_bytes() == b'recording'
        assert other.file.is_file()
        assert window.recent.count() == 1
        assert settings.value('recentProjects', [], type=list) == [str(other.file)]
        assert str(target.file) not in settings.value('recentProjectDetails', {})
    finally:
        window.close()
