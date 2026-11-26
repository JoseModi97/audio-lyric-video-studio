from dataclasses import replace

from lyric_studio.alignment import align_reference
from lyric_studio.project import Cue, WordTiming
from lyric_studio.word_captions import word_captions


def ranges(cues):
    return [(cue.text, cue.start_ms, cue.end_ms) for cue in cues]


def test_word_captions_use_aligned_reference_and_fill_missing_words():
    audio = Cue(0, 900, 'We color night', words=[
        WordTiming(100, 200, 'We', 0.96),
        WordTiming(235, 400, 'color', 0.92),
        WordTiming(580, 820, 'night', 0.94),
    ])
    aligned, = align_reference([audio], '(We) colour [the] NIGHT!')

    words = word_captions([aligned])

    assert ranges(words) == [
        ('We', 100, 200), ('colour', 235, 400), ('the', 400, 580), ('NIGHT', 580, 820)
    ]
    assert words[1].confidence is not None
    assert words[2].alignment_status == 'estimated'
    assert words[2].confidence is None
    assert aligned.text == '(We) colour [the] NIGHT!'
    assert aligned.unmatched_reference

    edited = replace(aligned, text='(We) paint the night')
    assert [word.text for word in word_captions([edited])] == ['We', 'paint', 'the', 'night']
    assert [word.id for word in word_captions([edited])] == [word.id for word in words]


def test_word_captions_strip_symbols_and_preserve_unicode_and_word_order():
    first = Cue(0, 900, '(Cafe\u0301), “DON’T” rock‑and‑roll! 🎵 [2026] ...')
    blank = Cue(0, 99, '🎤 [] (...)')

    assert ranges(word_captions([first, blank])) == [
        ('Cafe\u0301', 0, 150), ('DONT', 150, 300), ('rock', 300, 450),
        ('and', 450, 600), ('roll', 600, 750), ('2026', 750, 900),
    ]


def test_word_captions_reserve_time_for_untimed_words_between_touching_anchors():
    line = Cue(100, 900, 'we will go', words=[WordTiming(100, 500, 'we'), WordTiming(500, 900, 'go')])
    assert ranges(word_captions([line])) == [('we', 100, 420), ('will', 420, 500), ('go', 500, 900)]

    compound = Cue(200, 700, 'bright-blue', words=[WordTiming(250, 650, 'bright-blue')])
    assert ranges(word_captions([compound])) == [('bright', 250, 450), ('blue', 450, 650)]


def test_word_captions_keep_dense_or_overlapping_marker_times_distinct():
    short = Cue(100, 101, 'one two three')
    overlap = Cue(100, 160, 'four')

    words = word_captions([short, overlap])

    assert [word.text for word in words] == ['one', 'four', 'two', 'three']
    assert [word.start_ms for word in words] == [100, 101, 102, 103]
    assert all(word.end_ms > word.start_ms for word in words)
    assert all(left.end_ms <= right.start_ms for left, right in zip(words, words[1:]))
