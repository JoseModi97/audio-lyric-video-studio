import pytest

from lyric_studio.project import Cue, Project
from lyric_studio.word_markers import normalize_word_markers, project_word_captions


def test_normalizing_markers_cleans_words_and_clips_intervals():
    middle = Cue(500, 1100, '(don’t)', id='middle', confidence=0.91)
    first = Cue(0, 700, '“Cafe\u0301!”', id='first')
    last = Cue(900, 900, '[2026]', id='last')

    result = normalize_word_markers(iter((middle, last, first)), duration_ms=901)

    assert [(marker.id, marker.text, marker.start_ms, marker.end_ms) for marker in result] == [
        ('first', 'Cafe\u0301', 0, 500),
        ('middle', 'dont', 500, 900),
        ('last', '2026', 900, 901),
    ]
    assert result[1].confidence == middle.confidence
    assert middle.text == '(don’t)' and middle.end_ms == 1100
    assert normalize_word_markers([middle], duration_ms=800)[0].end_ms == 800
    assert normalize_word_markers([middle])[0].end_ms == 1100


@pytest.mark.parametrize(('markers', 'duration_ms', 'error'), [
    ([Cue(0, 100, '🎵 […]')], 0, 'one word'),
    ([Cue(0, 100, 'more than one')], 0, 'one word'),
    ([Cue(0, 100, 'one-two')], 0, 'one word'),
    ([Cue(-1, 100, 'one')], 0, 'after zero'),
    ([Cue(0, 100.5, 'one')], 0, 'whole milliseconds'),
    ([Cue(1000, 1100, 'one')], 1000, 'before the end'),
    ([Cue(0, 100, 'one'), Cue(0, 150, 'two')], 0, 'different start'),
    ([Cue(0, 100, 'one', id='duplicate'), Cue(100, 150, 'two', id='duplicate')], 0, 'unique identifier'),
])
def test_normalizing_markers_rejects_invalid_entries(markers, duration_ms, error):
    with pytest.raises(ValueError, match=error):
        normalize_word_markers(markers, duration_ms=duration_ms)


def test_project_word_captions_distinguishes_automatic_and_custom_markers(tmp_path):
    source = Cue(0, 1000, '(hello) world!')
    project = Project(tmp_path, 'Demo', tmp_path / 'audio.wav', '', cues=[source])

    assert [cue.text for cue in project_word_captions(project)] == ['hello', 'world']

    project.word_markers = [Cue(250, 750, 'edited')]
    custom = project_word_captions(project)
    assert custom == project.word_markers
    assert custom is not project.word_markers
    assert project.cues == [source]

    project.word_markers = []
    assert project_word_captions(project) == []
