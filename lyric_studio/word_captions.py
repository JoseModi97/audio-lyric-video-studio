"""Derive one-word captions from the final wording and recorded audio timing."""

from collections.abc import Iterable, Iterator
from dataclasses import replace
from unicodedata import category

from .alignment import _APOSTROPHES, _sequence_matches, _tokens
from .project import Cue, WordTiming


def _divide(start: int, end: int, count: int) -> Iterator[tuple[int, int]]:
    for index in range(count):
        yield start + (end - start) * index // count, start + (end - start) * (index + 1) // count


def _audio_tokens(cue: Cue) -> list[tuple[str, WordTiming, bool]]:
    result = []
    for timing in sorted(cue.words, key=lambda word: (word.start_ms, word.end_ms)):
        start = max(cue.start_ms, timing.start_ms)
        end = min(cue.end_ms, timing.end_ms)
        if start >= end:
            continue
        parts = _tokens(timing.text)
        for token, (first, last) in zip(parts, _divide(start, end, len(parts))):
            result.append((token.key, WordTiming(first, last, timing.text, timing.confidence), len(parts) == 1))
    return result


def _caption_token(text: str) -> str:
    return ''.join(char for char in text if char not in _APOSTROPHES and category(char)[0] in 'LNM')


def _line_words(cue: Cue) -> Iterator[Cue]:
    tokens = [(token.key, _caption_token(cue.text[token.start:token.end])) for token in _tokens(cue.text)]
    tokens = [(key, text) for key, text in tokens if text]
    if not tokens:
        return

    audio = _audio_tokens(cue)
    matches = _sequence_matches([key for key, _, _ in audio], [key for key, _ in tokens])
    count = len(tokens)
    # A hand-edited cue can be shorter than one millisecond per word. Keep every
    # word and extend that degenerate interval only as much as needed.
    line_end = max(cue.end_ms, cue.start_ms + count)
    previous_index, previous_start = -1, cue.start_ms - 1
    anchors = []
    for audio_index, index, _ in matches:
        _, word, measured = audio[audio_index]
        earliest = previous_start + index - previous_index
        latest = line_end - (count - index)
        start = min(latest, max(earliest, word.start_ms))
        anchors.append((index, start, word, measured))
        previous_index, previous_start = index, start

    first_index, first_start = anchors[0][:2] if anchors else (count, line_end)
    intervals = [(start, end, None, False) for start, end in _divide(cue.start_ms, first_start, first_index)]
    boundaries = [(index, start) for index, start, _, _ in anchors[1:]] + [(count, line_end)]
    for (index, start, word, measured), (next_index, next_start) in zip(anchors, boundaries):
        missing = next_index - index - 1
        # When omitted words sit between touching measurements, reserve some
        # display time for them while keeping the measured onset times.
        per_word = min(80, (next_start - start) // (missing + 1))
        end = min(next_start - missing * per_word, max(start + 1, word.end_ms))
        intervals.append((start, end, word, measured))
        intervals.extend((first, last, None, False) for first, last in _divide(end, next_start, missing))

    for index, ((_, text), (start, end, word, measured)) in enumerate(zip(tokens, intervals)):
        yield Cue(
            start,
            end,
            text,
            id=f'{cue.id}:word:{index}',
            confidence=word.confidence if word else None,
            alignment_status=cue.alignment_status if measured else 'estimated',
            section=cue.section,
        )


def word_captions(cues: Iterable[Cue]) -> list[Cue]:
    """Return clean one-word captions with a distinct marker time for each word."""
    ordered = sorted((word for cue in cues for word in _line_words(cue)), key=lambda word: word.start_ms)
    result = []
    previous_start = -1
    for word in ordered:
        if word.start_ms <= previous_start:
            # Overlapping source cues can contribute words at the same time.
            # Keep both because an After Effects layer can store only one marker there.
            start = previous_start + 1
            word = replace(word, start_ms=start, end_ms=max(word.end_ms, start + 1))
        if result and result[-1].end_ms > word.start_ms:
            # An earlier overlapping cue must not reappear after a new word starts.
            result[-1] = replace(result[-1], end_ms=word.start_ms)
        result.append(word)
        previous_start = word.start_ms
    return result
