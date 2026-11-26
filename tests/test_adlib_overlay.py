"""Check that backing vocals retain timing and placement through project and render paths."""

from fractions import Fraction
import json

import pytest

from lyric_studio.exports import _frame_schedule
from lyric_studio.project import ADLIB_PROJECT_VERSION, PROJECT_VERSION, Cue, Project, load_project


def test_adlib_cues_save_and_undo_with_their_transcription(tmp_path):
    official = Cue(100, 2500, 'Official words')
    adlib = Cue(650, 900, 'Hey!')
    project = Project(tmp_path, 'Overlap', tmp_path / 'audio.wav', '', cues=[official])
    project.save()
    assert json.loads(project.file.read_text(encoding='utf-8'))['version'] == PROJECT_VERSION
    reopened = load_project(project.file)
    assert not reopened.adlibs

    reopened.replace_cues([official], adlibs=[adlib])
    reopened.save()
    assert json.loads(project.file.read_text(encoding='utf-8'))['version'] == ADLIB_PROJECT_VERSION
    reopened = load_project(project.file)
    assert reopened.cues == [official]
    assert reopened.adlibs == [adlib]

    with pytest.raises(ValueError):
        reopened.replace_cues([], adlibs=[Cue(900, 850, 'Oops')])
    assert reopened.cues == [official] and reopened.adlibs == [adlib]
    assert reopened.undo()
    assert reopened.cues == [official] and not reopened.adlibs
    reopened.save()
    reopened = load_project(project.file)
    assert reopened.redo()
    assert reopened.cues == [official] and reopened.adlibs == [adlib]
    reopened.replace_cues([Cue(100, 3500, 'Edited official words')])
    assert reopened.adlibs == [adlib]


def test_render_schedule_includes_adlib_boundaries_when_enabled(tmp_path):
    project = Project(tmp_path, 'Overlap', tmp_path / 'audio.wav', '',
                      cues=[Cue(0, 3000, 'Official words')], adlibs=[Cue(650, 900, 'Hey!')])
    assert _frame_schedule(project, 72, Fraction(24)) == [0, 72]
    project.style['show_adlibs'] = True
    assert _frame_schedule(project, 72, Fraction(24)) == [0, 16, 22, 72]


def test_shared_renderer_keeps_official_position_during_an_adlib(monkeypatch):
    pytest.importorskip('PySide6')
    from PySide6.QtWidgets import QApplication
    from lyric_studio.visuals import render_frame

    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    application = QApplication.instance() or QApplication([])
    official = Cue(100, 2000, 'Official words')
    adlib = Cue(650, 900, 'Hey!')
    style = {'font_size': 90}
    for transparent in (False, True):
        def frame(time, *, lines=(official,), adlibs=()):
            return render_frame(list(lines), time, 480, 270, style, transparent=transparent, adlibs=adlibs)

        main = frame(750)
        together = frame(750, adlibs=[adlib])
        assert together != main
        # The center is pixel-identical. Only the lower part changes.
        assert together.copy(0, 0, 480, 193) == main.copy(0, 0, 480, 193)
        assert together.copy(0, 193, 480, 77) != main.copy(0, 193, 480, 77)
        assert frame(649, adlibs=[adlib]) == main == frame(900, adlibs=[adlib])
        assert frame(750, lines=[], adlibs=[adlib]) != frame(750, lines=[])
    application.processEvents()
