"""Protect subtitle metadata, source media, and preview timing across exports."""

from dataclasses import replace
import os
import struct
import subprocess
import sys
import wave

import pytest

from lyric_studio.exports import export_project
from lyric_studio.project import Cue, WordTiming, create_project, export_subtitles, import_subtitles, load_project
from lyric_studio.runtime import media_tool


def test_project_save_reopen_reimport_and_relink(tmp_path):
    source = tmp_path / 'original.wav'
    source.write_bytes(b'original content')
    project = create_project(tmp_path / 'session', source)
    cue = Cue(123, 1200, 'Salaam\n\nこんにちは', words=[WordTiming(123, 210, 'Salaam', 0.98)],
              detected_text='Salaam', reference_text='Salaam', confidence=0.98)
    project.replace_cues([cue])
    project.replace_cues([replace(cue, text='An edit')])
    project.save()
    reopened = load_project(project.file)
    assert reopened.undo()
    assert reopened.cues == [cue]
    for extension in ('srt', 'vtt'):
        export = reopened.exports_dir / f'lyrics.{extension}'
        export_subtitles(reopened.cues, export)
        incoming = import_subtitles(export)
        assert [(item.start_ms, item.end_ms) for item in incoming] == [(123, 1200)]
        reopened.import_cues(incoming)
        assert reopened.cues == [cue]
    changed = tmp_path / 'different.wav'
    changed.write_bytes(b'wrong source')
    with pytest.raises(ValueError, match='does not match'):
        reopened.relink(changed)
    moved = source.rename(tmp_path / 'moved.wav')
    reopened.relink(moved)
    assert load_project(reopened.file).media_path == moved
    assert moved.read_bytes() == b'original content'


def test_optional_srt_metadata_and_concurrent_save(tmp_path):
    source = tmp_path / 'original.wav'
    source.write_bytes(b'local source')
    project = create_project(tmp_path / 'session', source)
    second_window = load_project(project.file)
    cue = Cue(120, 700, 'A line', confidence=0.94)
    project.replace_cues([cue, replace(cue, id='other', section='chorus')])
    project.save()
    with pytest.raises(OSError, match='changed in another window'):
        second_window.save()
    output = project.exports_dir / 'portable.srt'
    export_project(project, output, 'srt', 320, 180, 30, lambda *_: None, include_metadata=True)
    assert import_subtitles(output) == project.cues
    export_subtitles(project.cues, output)
    project.import_cues(import_subtitles(output))
    assert project.cues[1].section == 'chorus'


def test_export_refuses_to_overwrite_source_or_project(tmp_path):
    source = tmp_path / 'source.srt'
    source.write_bytes(b'original')
    project = create_project(tmp_path / 'session', source)
    for path in (source, project.file):
        with pytest.raises(ValueError, match='separate from'):
            export_project(project, path, 'srt', 320, 180, 30, lambda *_: None)
    assert source.read_bytes() == b'original'
    assert load_project(project.file).media_path == source


@pytest.mark.skipif(os.name != 'nt', reason='Windows Qt render path')
def test_legacy_karaoke_renders_a_whole_timed_line(tmp_path):
    source = tmp_path / 'original.wav'
    source.write_bytes(b'local source')
    project = create_project(tmp_path / 'session', source)
    cue = Cue(100, 600, 'Timed lyric', words=[WordTiming(100, 300, 'Timed'), WordTiming(300, 600, 'lyric')])
    project.replace_cues([cue])
    project.style.update(preset='karaoke', font_size=100)
    project.save()

    reopened = load_project(project.file)
    assert reopened.style == {'preset': 'centered', 'font_size': 100}
    assert reopened.cues == [cue]

    check_rendering = """
import sys
from pathlib import Path

from PySide6.QtGui import QGuiApplication

from lyric_studio.project import load_project
from lyric_studio.visuals import render_frame

app = QGuiApplication([])
project = load_project(Path(sys.argv[1]))
legacy_style = dict(project.style, preset='karaoke')
first_word = render_frame(project.cues, 150, 320, 180, legacy_style)
second_word = render_frame(project.cues, 450, 320, 180, legacy_style)
centered = render_frame(project.cues, 150, 320, 180, project.style)
before_cue = render_frame(project.cues, 50, 320, 180, project.style)
assert first_word == second_word == centered
assert centered != before_cue
"""
    completed = subprocess.run([sys.executable, '-B', '-c', check_rendering, str(project.file)],
                               env=os.environ | {'QT_QPA_PLATFORM': 'offscreen'}, stdin=subprocess.DEVNULL,
                               capture_output=True, text=True, timeout=30)
    assert completed.returncode == 0, (completed.stdout, completed.stderr)


@pytest.mark.skipif(os.name != 'nt', reason='Windows FFmpeg and Qt release path')
def test_video_caption_starts_at_cue(tmp_path):
    try:
        ffmpeg = media_tool('ffmpeg')
    except FileNotFoundError:
        pytest.skip('Local FFmpeg is required for the export regression test')
    media = tmp_path / 'tone.wav'
    with wave.open(str(media), 'wb') as audio:
        audio.setparams((1, 2, 8000, 0, 'NONE', 'not compressed'))
        audio.writeframes(struct.pack('<2h', 8000, -8000) * 4000)
    project = create_project(tmp_path / 'session #2', media)
    project.export['encoder'] = 'cpu'
    project.replace_cues([Cue(300, 600, 'Timed lyric')])
    project.save()
    output = project.exports_dir / 'lyric.mp4'
    completed = subprocess.run([
        sys.executable, '-B', '-m', 'lyric_studio', '--worker', 'export', '--project', str(project.file),
        '--output', str(output), '--format', 'h264', '--width', '320', '--height', '180', '--fps', '10',
    ], stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
    assert completed.returncode == 0, (completed.stdout.decode(), completed.stderr.decode(errors='replace'))
    frames = subprocess.check_output([ffmpeg, '-v', 'error', '-i', str(output), '-an', '-f', 'rawvideo',
                                      '-pix_fmt', 'gray', 'pipe:1'], stdin=subprocess.DEVNULL,
                                     stderr=subprocess.PIPE, timeout=30)
    size = 320 * 180
    assert len(frames) == size * 10
    on = [frame for frame in range(10) if max(frames[frame * size:(frame + 1) * size]) > 100]
    assert on == [3, 4, 5]
