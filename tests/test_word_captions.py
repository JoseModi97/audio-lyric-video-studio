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
    assert ranges(word_captions([line])) == [('we', 100, 300), ('will', 300, 500), ('go', 500, 900)]

    compound = Cue(200, 700, 'bright-blue', words=[WordTiming(250, 650, 'bright-blue')])
    assert ranges(word_captions([compound])) == [('bright', 250, 450), ('blue', 450, 650)]


def test_word_captions_keep_reference_occurrence_when_case_changes():
    line = Cue(100, 700, 'GO GO AGAIN', reference_text='Go, go again!', alignment_status='review', words=[
        WordTiming(100, 200, 'Go,', 0.97, reference_index=0),
        WordTiming(520, 600, 'again!', 0.94, reference_index=2),
    ])

    words = word_captions([line])

    assert ranges(words) == [('GO', 100, 200), ('GO', 200, 520), ('AGAIN', 520, 600)]
    assert words[0].confidence == 0.97
    assert words[1].alignment_status == 'estimated'
    assert words[1].confidence is None


def test_word_captions_space_a_missed_opening_repeat_after_the_first_onset():
    text = 'Hey, hey! Now, lights!'
    line = Cue(0, 1800, text, reference_text=text, alignment_status='review', words=[
        WordTiming(0, 520, 'Hey', 0.28, reference_index=1),
        WordTiming(1500, 1800, 'lights', 0.95, reference_index=3),
    ])

    words = word_captions([line])
    assert ranges(words) == [
        ('Hey', 0, 520), ('hey', 520, 1010), ('Now', 1010, 1500), ('lights', 1500, 1800),
    ]
    assert words[1].alignment_status == words[2].alignment_status == 'estimated'
    assert words[3].confidence == 0.95


def test_word_captions_adjust_estimate_instead_of_moving_a_colliding_measured_onset():
    line = Cue(100, 700, 'after rain', alignment_status='matched', words=[
        WordTiming(100, 250, 'after', 0.97),
        WordTiming(400, 500, 'rain', 0.94, estimated=True),
    ])
    overlap = Cue(400, 700, 'again', alignment_status='matched', words=[WordTiming(400, 700, 'again', 0.96)])

    words = word_captions([line, overlap])

    assert [word.text for word in words] == ['after', 'rain', 'again']
    assert [word.start_ms for word in words] == [100, 300, 400]
    assert [word.alignment_status for word in words] == ['matched', 'estimated', 'matched']
    assert [word.confidence for word in words] == [0.97, None, 0.96]


def test_word_captions_flag_onset_moved_for_a_genuine_collision():
    first = Cue(100, 500, 'after', alignment_status='matched', words=[WordTiming(100, 500, 'after', 0.97)])
    second = Cue(100, 300, 'rain', alignment_status='matched', words=[WordTiming(100, 300, 'rain', 0.94)])

    words = word_captions([first, second])

    assert ranges(words) == [('after', 100, 101), ('rain', 101, 300)]
    assert words[1].alignment_status == 'estimated'
    assert words[1].confidence is None


def test_word_captions_keep_dense_or_overlapping_marker_times_distinct():
    short = Cue(100, 101, 'one two three')
    overlap = Cue(100, 160, 'four')

    words = word_captions([short, overlap])

    assert [word.text for word in words] == ['one', 'four', 'two', 'three']
    assert [word.start_ms for word in words] == [100, 101, 102, 103]
    assert all(word.end_ms > word.start_ms for word in words)
    assert all(left.end_ms <= right.start_ms for left, right in zip(words, words[1:]))
