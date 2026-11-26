"""Derive one-word captions from the final wording and recorded audio timing."""

from collections.abc import Iterable, Iterator
from dataclasses import replace
from statistics import median
from unicodedata import category

from .alignment import _APOSTROPHES, _opening_repeat_needs_review, _sequence_matches, _tokens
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
        for offset, (token, (first, last)) in enumerate(zip(parts, _divide(start, end, len(parts)))):
            position = timing.reference_index
            measured = len(parts) == 1 and not timing.estimated and first == timing.start_ms
            result.append((token.key, replace(
                timing,
                start_ms=first,
                end_ms=last,
                reference_index=position + offset if type(position) is int else None,
            ), measured))
    return result


def _caption_token(text: str) -> str:
    return ''.join(char for char in text if char not in _APOSTROPHES and category(char)[0] in 'LNM')


def _match_positions(cue: Cue, audio: list[tuple[str, WordTiming, bool]], keys: list[str]) -> list[tuple[int, int]]:
    if cue.reference_text and keys == [token.key for token in _tokens(cue.reference_text)]:
        positions = []
        seen = set()
        for index, (key, timing, _) in enumerate(audio):
            position = timing.reference_index
            if type(position) is not int or not 0 <= position < len(keys) or keys[position] != key or position in seen:
                break
            positions.append((index, position))
            seen.add(position)
        else:
            # Reference alignment has already matched these timings. Matching
            # text a second time could move a timestamp to a repeated word.
            return sorted(positions, key=lambda pair: pair[1])
    return [(index, position) for index, position, _ in _sequence_matches([key for key, _, _ in audio], keys)]


def _line_words(cue: Cue) -> Iterator[Cue]:
    tokens = [(token.key, _caption_token(cue.text[token.start:token.end])) for token in _tokens(cue.text)]
    tokens = [(key, text) for key, text in tokens if text]
    if not tokens:
        return

    audio = _audio_tokens(cue)
    keys = [key for key, _ in tokens]
    matches = _match_positions(cue, audio, keys)
    if matches:
        audio_index, reference_index = matches[0]
        key, timing, _ = audio[audio_index]
        if key == keys[0] and _opening_repeat_needs_review(cue, keys, timing, reference_index):
            # Use the available onset for the first copy so missing repeats can
            # use the gap that follows it instead of a millisecond at the start.
            matches[0] = (audio_index, 0)
    count = len(tokens)
    # A hand-edited cue can be shorter than one millisecond per word. Keep every
    # word and extend that degenerate interval only as much as needed.
    line_end = max(cue.end_ms, cue.start_ms + count)
    previous_index, previous_start = -1, cue.start_ms - 1
    anchors = []
    for audio_index, index in matches:
        _, word, measured = audio[audio_index]
        earliest = previous_start + index - previous_index
        latest = line_end - (count - index)
        start = min(latest, max(earliest, word.start_ms))
        anchors.append((index, start, word, measured and start == word.start_ms))
        previous_index, previous_start = index, start

    first_index, first_start = anchors[0][:2] if anchors else (count, line_end)
    intervals = [(start, end, None, False) for start, end in _divide(cue.start_ms, first_start, first_index)]
    boundaries = [(index, start) for index, start, _, _ in anchors[1:]] + [(count, line_end)]
    measured_durations = [word.end_ms - word.start_ms for _, _, word, measured in anchors if measured]
    typical_duration = round(median(measured_durations)) if measured_durations else (line_end - cue.start_ms) // count
    for (index, start, word, measured), (next_index, next_start) in zip(anchors, boundaries):
        missing = next_index - index - 1
        # Reserve enough room for omitted words at the line's observed pace.
        # Tight spans are shared without changing either measured onset.
        per_word = min(typical_duration, (next_start - start) // (missing + 1))
        end = min(next_start - missing * per_word, max(start + 1, word.end_ms))
        intervals.append((start, end, word, measured))
        intervals.extend((first, last, None, False) for first, last in _divide(end, next_start, missing))

    for index, ((_, text), (start, end, word, measured)) in enumerate(zip(tokens, intervals)):
        yield Cue(
            start,
            end,
            text,
            id=f'{cue.id}:word:{index}',
            confidence=word.confidence if measured else None,
            alignment_status=cue.alignment_status if measured else 'estimated',
            section=cue.section,
        )


def word_captions(cues: Iterable[Cue]) -> list[Cue]:
    """Return clean one-word captions with a distinct marker time for each word."""
    ordered = sorted((word for cue in cues for word in _line_words(cue)), key=lambda word: word.start_ms)
    result = []
    for word in ordered:
        if result and word.start_ms <= result[-1].start_ms:
            previous = result[-1]
            if previous.alignment_status == 'estimated' and word.alignment_status != 'estimated':
                # Use a free gap before the observed onset if an estimate would hide it.
                floor = result[-2].end_ms if len(result) >= 2 else 0
                start = max(floor, word.start_ms - (previous.end_ms - previous.start_ms))
                if start < word.start_ms:
                    result[-1] = replace(previous, start_ms=start, end_ms=word.start_ms)
            if word.start_ms <= result[-1].start_ms:
                # After Effects needs distinct times even for genuinely overlapping words.
                start = result[-1].start_ms + 1
                word = replace(word, start_ms=start, end_ms=max(word.end_ms, start + 1),
                               confidence=None, alignment_status='estimated')
        if result and result[-1].end_ms > word.start_ms:
            # An earlier overlapping cue must not reappear after a new word starts.
            result[-1] = replace(result[-1], end_ms=word.start_ms)
        result.append(word)
    return result
