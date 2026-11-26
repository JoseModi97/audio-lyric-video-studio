"""Run the desktop ad-lib path with a synthetic worker result."""

import os
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.parametrize('use_reference', [False, True])
@pytest.mark.parametrize('show_adlibs', [False, True])
def test_adlib_toggle_controls_detection_and_preview(tmp_path, use_reference, show_adlibs):
    completed = subprocess.run(
        [sys.executable, '-B', '-c',
         'import runpy, sys; runpy.run_path(sys.argv[1])["_exercise"](sys.argv[2], sys.argv[3] == "True", sys.argv[4] == "True")',
         str(Path(__file__).resolve()), str(tmp_path), str(use_reference), str(show_adlibs)],
        cwd=Path(__file__).resolve().parents[1],
        env=os.environ | {'QT_QPA_PLATFORM': 'offscreen'},
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


def _exercise(directory, use_reference, show_adlibs):
    from types import SimpleNamespace
    from unittest.mock import patch

    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication

    from lyric_studio.desktop import StudioWindow
    from lyric_studio.project import Cue, create_project, load_project, write_json

    app = QApplication([])
    folder = Path(directory)
    source = folder / 'fixture.wav'
    source.write_bytes(b'fixture media')
    project = create_project(folder / 'session', source)
    project.reference_text = 'Official lyric\n[Ad-lib] Hey!' if use_reference else ''
    project.style['fade_ms'] = 0
    official = Cue(100, 1500, 'Official lyric')
    saved_adlib = Cue(500, 800, 'Oh!')
    adlib = Cue(500, 800, 'Hey!', detected_text='hey', reference_text='Hey!', alignment_status='adlib')
    project.adlibs = [saved_adlib]

    window = StudioWindow(settings=QSettings(str(folder / 'studio.ini'), QSettings.Format.IniFormat))
    window.make_waveform = lambda: None
    window._use_project(project)
    assert not window.adlibs_check.isChecked()
    window.adlibs_check.setChecked(show_adlibs)
    window._replace_cues_confirmed = lambda *_args, **_kwargs: True

    def run_worker(task, args, done, *, marker):
        assert task == 'transcription'
        output = Path(args[args.index('--output') + 1])
        artifacts = [output, marker]
        assert ('--adlibs-output' in args) == show_adlibs
        if show_adlibs:
            adlibs_output = Path(args[args.index('--adlibs-output') + 1])
            write_json(adlibs_output, [adlib.to_dict()])
            artifacts.append(adlibs_output)
        if use_reference:
            reference = Path(args[args.index('--reference') + 1])
            assert reference.read_text(encoding='utf-8') == project.reference_text
            artifacts.append(reference)
        else:
            assert '--reference' not in args
        write_json(output, [official.to_dict()])
        done()
        assert not any(path.exists() for path in artifacts)

    dialog = SimpleNamespace(
        exec=lambda: True, reference=SimpleNamespace(isChecked=lambda: use_reference),
        settings=lambda: {'model': 'base', 'device': 'cpu', 'profile': 'fast', 'language': '', 'model_dir': ''},
    )
    window._start_job = run_worker
    try:
        with patch('lyric_studio.desktop.TranscriptionDialog', return_value=dialog), patch(
            'lyric_studio.transcription.runtime_capabilities', return_value={}
        ):
            window.transcribe()
        assert project.cues == [official] == window.model.cues == window.timeline.cues
        assert project.adlibs == [adlib if show_adlibs else saved_adlib]
        assert window.editor_switch.count() == 2

        window.seek(499)
        before = window.preview.image
        window.seek(550)
        assert (window.preview.image != before) == show_adlibs
        assert window.active_text.text() == official.text
        window.adlibs_check.setChecked(True)
        assert window.preview.image != before
        window.adlibs_check.setChecked(False)
        assert window.preview.image == before
        window.adlibs_check.setChecked(True)
        window.seek(800)
        assert window.preview.image == before

        assert window.save()
        saved = load_project(project.file)
        assert saved.adlibs == project.adlibs and saved.style['show_adlibs']
    finally:
        window.close()
        app.processEvents()
