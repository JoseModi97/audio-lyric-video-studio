"""Verify the offline worker writes matching lyrics and embedded word markers."""

import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import wave
from xml.etree import ElementTree

import pytest

from lyric_studio.exports import export_project
from lyric_studio.project import Cue, WordTiming, create_project, load_project
from lyric_studio.runtime import media_tool


@pytest.fixture
def lyric_project(tmp_path):
    source = tmp_path / 'local song.wav'
    with wave.open(str(source), 'wb') as audio:
        audio.setparams((1, 2, 8_000, 0, 'NONE', 'not compressed'))
        audio.writeframes(struct.pack('<h', 300) * 16_000)
    project = create_project(tmp_path / 'project', source)
    project.reference_text = '(Meet) me, café!'
    project.replace_cues([Cue(200, 1_650, project.reference_text, words=[
        WordTiming(240, 450, 'Meet'), WordTiming(715, 920, 'me'), WordTiming(1_220, 1_600, 'café'),
    ])])
    project.save()
    return project


def test_worker_exports_readable_wav_with_matching_typemonkey_words(lyric_project):
    try:
        ffmpeg = media_tool('ffmpeg')
        media_tool('ffprobe')
    except FileNotFoundError:
        pytest.skip('FFmpeg and FFprobe are required for the local audio export')
    output = lyric_project.exports_dir / 'monkey package'
    completed = subprocess.run([
        sys.executable, '-B', '-m', 'lyric_studio', '--worker', 'export',
        '--project', str(lyric_project.file), '--output', str(output), '--format', 'typemonkey',
        '--width', '0', '--height', '0', '--fps', '0',
    ], cwd=Path(__file__).resolve().parents[1], env=os.environ | {'QT_QPA_PLATFORM': 'no-render-needed'},
        stdin=subprocess.DEVNULL, capture_output=True, encoding='utf-8', errors='replace', timeout=30)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert json.loads(completed.stdout.splitlines()[-1])['message'] == 'Export complete'
    assert {file.name for file in output.iterdir()} == {'audio.wav', 'lyrics.txt'}
    text = (output / 'lyrics.txt').read_text(encoding='utf-8')
    assert text == 'Meet me café\n'

    sound = output / 'audio.wav'
    # A regular WAV decoder must accept the same file that carries the XMP.
    decoded = subprocess.run([ffmpeg, '-nostdin', '-v', 'error', '-i', str(sound), '-f', 's24le', 'pipe:1'],
                             stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=30)
    assert decoded.stdout == b'\x00\x2c\x01' * 16_000
    data = sound.read_bytes()
    size, = struct.unpack_from('<I', data, 4)
    assert size == len(data) - 8
    offset = data.index(b'_PMX', 12)
    packet_size, = struct.unpack_from('<I', data, offset + 4)
    markers = ElementTree.fromstring(data[offset + 8:offset + 8 + packet_size])
    ns = {'dm': 'http://ns.adobe.com/xmp/1.0/DynamicMedia/'}
    assert markers.findtext('.//dm:frameRate', namespaces=ns) == 'f1000'
    assert [marker.text for marker in markers.findall('.//dm:startTime', ns)] == ['240', '715', '1220']
    assert [marker.text for marker in markers.findall('.//dm:name', ns)] == text.split()


def test_word_caption_setting_changes_subtitle_export_without_modifying_project(lyric_project):
    line = lyric_project.exports_dir / 'line.srt'
    words = lyric_project.exports_dir / 'words.srt'
    export_project(lyric_project, line, 'srt', 320, 180, 30, lambda *_: None)
    assert '(Meet) me, café!' in line.read_text(encoding='utf-8')
    lyric_project.style['caption_mode'] = 'word'
    export_project(lyric_project, words, 'srt', 320, 180, 30, lambda *_: None)
    lines = words.read_text(encoding='utf-8').splitlines()
    assert lines[2::4] == ['Meet', 'me', 'café']
    assert lyric_project.cues[0].text == '(Meet) me, café!'


def test_marker_export_rejects_empty_captions_and_existing_folder(lyric_project):
    output = lyric_project.exports_dir / 'type'
    lyric_project.cues = [Cue(200, 400, '(…)')]
    with pytest.raises(ValueError, match='Add word markers'):
        export_project(lyric_project, output, 'typemonkey', 0, 0, 0, lambda *_: None)
    assert not output.exists()
    output.mkdir()
    with pytest.raises(FileExistsError, match='new folder'):
        export_project(lyric_project, output, 'typemonkey', 0, 0, 0, lambda *_: None)


def test_marker_edits_survive_save_and_are_used_in_word_exports(lyric_project):
    assert load_project(lyric_project.file).word_markers is None
    lyric_project.word_markers = [Cue(299, 410, 'Near'), Cue(605, 800, 'me')]
    lyric_project.style['caption_mode'] = 'word'
    lyric_project.save()
    reopened = load_project(lyric_project.file)
    assert reopened.word_markers == lyric_project.word_markers
    output = reopened.exports_dir / 'updated.srt'
    export_project(reopened, output, 'srt', 320, 180, 30, lambda *_: None)
    assert '00:00:00,299 --> 00:00:00,410\nNear' in output.read_text(encoding='utf-8')
    assert reopened.cues[0].text == '(Meet) me, café!'

    reopened.word_markers = []
    reopened.save()
    assert load_project(reopened.file).word_markers == []
