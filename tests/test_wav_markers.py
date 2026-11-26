import struct
import wave
from xml.etree import ElementTree

import pytest

from lyric_studio.project import Cue
from lyric_studio.wav_markers import write_wav_markers


_AUDIO = b'\x01\x02' * 16_000
_NAMESPACES = {
    'rdf': 'http://www.w3.org/1999/02/22-rdf-syntax-ns#',
    'xmpDM': 'http://ns.adobe.com/xmp/1.0/DynamicMedia/',
}


def _wav(path):
    with wave.open(str(path), 'wb') as audio:
        audio.setparams((1, 2, 8_000, 0, 'NONE', 'not compressed'))
        audio.writeframes(_AUDIO)
    original = path.read_bytes()
    extra_chunk = struct.pack('<4sI', b'JUNK', 3) + b'abc\0'
    data = original[:4] + struct.pack('<I', len(original) - 8 + len(extra_chunk)) + original[8:] + extra_chunk
    path.write_bytes(data)
    return data


@pytest.mark.parametrize('second_start, padded', [(123, True), (1234, False)])
def test_wav_embeds_chronological_unicode_point_markers_and_keeps_pcm(tmp_path, second_start, padded):
    path = tmp_path / 'audio.wav'
    source = _wav(path)
    words = [Cue(0, 90, 'Élan'), Cue(second_start, second_start + 40, 'R&B')]

    write_wav_markers(path, words)

    result = path.read_bytes()
    assert struct.unpack_from('<I', result, 4)[0] == len(result) - 8
    assert result[:4] == source[:4] and result[8:len(source)] == source[8:]
    chunk_id, chunk_size = struct.unpack_from('<4sI', result, len(source))
    assert chunk_id == b'_PMX'
    packet_start = len(source) + 8
    assert result[packet_start + chunk_size:] == (b'\x00' if padded else b'')
    assert chunk_size % 2 == padded

    root = ElementTree.fromstring(result[packet_start:packet_start + chunk_size])
    track = root.find('.//xmpDM:Tracks/rdf:Bag/rdf:li', _NAMESPACES)
    assert track.findtext('xmpDM:trackType', namespaces=_NAMESPACES) == 'Cue'
    assert track.findtext('xmpDM:frameRate', namespaces=_NAMESPACES) == 'f1000'
    markers = track.findall('xmpDM:markers/rdf:Seq/rdf:li', _NAMESPACES)
    assert len(markers) == len(words)
    for marker, word in zip(markers, words, strict=True):
        for property_name, expected in {'startTime': str(word.start_ms), 'duration': '0',
                                        'name': word.text, 'comment': word.text}.items():
            assert marker.findtext(f'xmpDM:{property_name}', namespaces=_NAMESPACES) == expected

    with wave.open(str(path), 'rb') as audio:
        assert audio.readframes(audio.getnframes()) == _AUDIO


def test_rejects_rf64_and_duplicate_timestamps_without_writing(tmp_path):
    path = tmp_path / 'audio.wav'
    original = _wav(path)
    with pytest.raises(ValueError, match='distinct'):
        write_wav_markers(path, [Cue(12, 13, 'One'), Cue(12, 15, 'Two')])
    assert path.read_bytes() == original

    rf64 = b'RF64' + original[4:]
    path.write_bytes(rf64)
    with pytest.raises(ValueError, match='4 GiB'):
        write_wav_markers(path, [Cue(12, 13, 'Word')])
    assert path.read_bytes() == rf64
