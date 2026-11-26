"""Exercise cooperative worker shutdown before its media subprocess can be orphaned."""

import os
from pathlib import Path
import subprocess
import sys

import pytest

from lyric_studio import media


@pytest.mark.parametrize("operation", ["probe", "waveform", "playback"])
def test_cancelling_audio_preparation_reaps_child(tmp_path, monkeypatch, operation):
    source = tmp_path / "input.wav"
    source.touch()
    proxy = tmp_path / "playback.wav"
    children = []
    original_popen = subprocess.Popen

    def start_slow_media(command, **options):
        child = original_popen([sys.executable, "-B", "-c", "import time; time.sleep(15)"], **options)
        children.append(child)
        return child

    monkeypatch.setattr(media, "media_tool", lambda name: name)
    monkeypatch.setattr(subprocess, "Popen", start_slow_media)

    def cancelled():
        return bool(children)

    with pytest.raises(RuntimeError, match="cancelled"):
        if operation == "probe":
            media.duration_ms(source, cancelled=cancelled)
        elif operation == "waveform":
            monkeypatch.setattr(media, "duration_ms", lambda path, **options: 1000)
            media.waveform(source, tmp_path, cancelled=cancelled)
        else:
            media.playback_proxy(source, proxy, cancelled=cancelled)

    assert len(children) == 1 and children[0].poll() is not None
    assert set(tmp_path.iterdir()) == {source}


def test_desktop_waveform_worker_observes_cancellation_before_closing(tmp_path):
    pytest.importorskip("PySide6")
    environment = os.environ | {"QT_QPA_PLATFORM": "offscreen"}
    if os.name == "nt" and "SystemRoot" in os.environ:
        environment["QT_QPA_FONTDIR"] = str(Path(os.environ["SystemRoot"]) / "Fonts")
    result = subprocess.run(
        [sys.executable, "-B", "-c",
         'import runpy, sys; runpy.run_path(sys.argv[1])["_close_worker"](sys.argv[2])',
         str(Path(__file__).resolve()), str(tmp_path)],
        cwd=Path(__file__).resolve().parents[1], env=environment, stdin=subprocess.DEVNULL,
        capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _close_worker(directory):
    from unittest.mock import patch

    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication

    from lyric_studio.desktop import StudioWindow

    folder = Path(directory)
    marker = folder / "cancel"
    acknowledged = folder / "acknowledged"
    worker = """
from pathlib import Path
import sys
import time
cancel, acknowledged = map(Path, sys.argv[1:])
while not cancel.is_file():
    time.sleep(0.02)
acknowledged.touch()
"""
    app = QApplication([])
    settings = QSettings(str(folder / "window.ini"), QSettings.Format.IniFormat)
    window = StudioWindow(settings=settings)
    finished = []
    try:
        with patch("lyric_studio.desktop.worker_command", return_value=[
            sys.executable, "-B", "-c", worker, str(marker), str(acknowledged),
        ]):
            process = window._start_job("waveform", [], lambda: finished.append(True), background=True, marker=marker)
            assert process.waitForStarted(2000)
            assert window.close()
        assert acknowledged.is_file()
        assert not marker.exists()
        assert not finished
        assert "waveform" not in window._jobs
    finally:
        window.close()
        app.processEvents()
