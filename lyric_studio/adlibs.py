"""Find separately timed backing vocals supported by the offline transcript."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import Sequence

from .alignment import _SECTION_HEADING, _confidence, _join_words, _similarity, _tokens
from .project import Cue, WordTiming


_LABEL = r"ad[ -]?libs?"
_INLINE = re.compile(
    rf"\[\s*{_LABEL}\s*\](?P<paired>.+?)\[\s*/\s*{_LABEL}\s*\][ \t]*"
    rf"|\[\s*{_LABEL}\s*:\s*(?P<named>[^\[\]]+)\][ \t]*",
    re.IGNORECASE,
)
_PREFIX = re.compile(rf"^\s*\[\s*{_LABEL}\s*\]\s*(\S.*?)\s*$", re.IGNORECASE)
_OPEN = re.compile(rf"\[\s*{_LABEL}\s*\]", re.IGNORECASE)
_CLOSE = re.compile(rf"\[\s*/\s*{_LABEL}\s*\]", re.IGNORECASE)
_HEADING = re.compile(r"\[[^\[\]]+\]")
_INTERJECTIONS = frozenset({
    "ah", "ahh", "aye", "eh", "ha", "haha", "hey", "hmm", "oh", "ooh", "uh", "uhh", "uhuh",
    "woah", "whoa", "woo", "yeah", "yep", "yo",
})
_MAX_GAP_MS = 450
_MIN_AUTOMATIC_CONFIDENCE = 0.72
_MIN_OVERLAP_WORD_CONFIDENCE = 0.75
_MIN_OVERLAP_CONFIDENCE = 0.85


def split_adlib_reference(reference: str) -> tuple[str, list[str]]:
    """Split authored ad-libs from the primary lyrics while preserving wording and headings."""
    official: list[str] = []
    adlibs: list[str] = []
    adlib_section = False

    def capture(match: re.Match[str]) -> str:
        adlibs.append((match["paired"] or match["named"]).strip())
        return ""

    for raw_line in reference.splitlines():
        line = raw_line.strip()
        if _OPEN.fullmatch(line):
            adlib_section = True
            continue
        if _CLOSE.fullmatch(line):
            adlib_section = False
            continue
        line = _INLINE.sub(capture, line).strip()
        if prefixed := _PREFIX.fullmatch(line):
            adlibs.append(prefixed[1])
            continue
        if _HEADING.fullmatch(line) or (
            (line.isupper() or line.endswith(":")) and _SECTION_HEADING.fullmatch(line.rstrip(":").strip())
        ):
            adlib_section = False
        if adlib_section:
            if line:
                adlibs.append(line)
        elif line or not raw_line.strip():
            official.append(line)

    return "\n".join(official).strip(), [phrase for phrase in adlibs if _tokens(phrase)]


@dataclass(frozen=True)
class _Observation:
    timing: WordTiming
    keys: tuple[str, ...]
    word_timed: bool
    is_official: bool
    in_uncertain_lyrics: bool
    overlaps_official_word: bool


@lru_cache(maxsize=8192)
def _keys(text: str) -> tuple[str, ...]:
    return tuple(token.key for token in _tokens(text))


def _same_time(first: WordTiming | Cue, second: WordTiming | Cue) -> bool:
    overlap = min(first.end_ms, second.end_ms) - max(first.start_ms, second.start_ms)
    return 2 * overlap >= min(first.end_ms - first.start_ms, second.end_ms - second.start_ms)


def _same_occurrence(first: WordTiming | Cue, second: WordTiming | Cue) -> bool:
    return _same_time(first, second) or (
        abs(first.start_ms - second.start_ms) <= 70 and abs(first.end_ms - second.end_ms) <= 70
    )


def _explains(keys: tuple[str, ...], text: str) -> bool:
    return any(_similarity(heard, reference) >= 80 for reference in _keys(text) for heard in keys)


def _observations(detected: Sequence[Cue], official: Sequence[Cue], *, independent: bool = False) -> list[_Observation]:
    raw = []
    for cue in detected:
        if cue.words:
            raw.extend((word, not word.estimated) for word in cue.words)
        else:
            raw.append((WordTiming(cue.start_ms, cue.end_ms, cue.detected_text or cue.text, cue.confidence), False))
    raw.sort(key=lambda item: (item[0].start_ms, item[0].end_ms))
    remaining = iter(sorted(official, key=lambda cue: cue.start_ms))
    upcoming = next(remaining, None)
    active: list[Cue] = []
    observations = []
    seen = set()
    for timing, word_timed in raw:
        keys = _keys(timing.text)
        signature = timing.start_ms, timing.end_ms, keys
        if not keys or signature in seen or not 0 <= timing.start_ms < timing.end_ms:
            continue
        seen.add(signature)
        while upcoming is not None and upcoming.start_ms < timing.end_ms:
            active.append(upcoming)
            upcoming = next(remaining, None)
        active = [cue for cue in active if cue.end_ms > timing.start_ms]
        nearby = [cue for cue in active if cue.start_ms < timing.end_ms]
        is_official = any(
            any(_same_occurrence(timing, word) and _explains(keys, word.text) for word in cue.words)
            or (not cue.words and _explains(keys, cue.reference_text or cue.text))
            for cue in nearby
        )
        overlaps_official_word = any(
            not word.estimated and _same_time(timing, word) for cue in nearby for word in cue.words
        )
        uncertain = any(cue.unmatched_reference or not any(not word.estimated for word in cue.words) for cue in nearby)
        if uncertain and independent:
            uncertain = not overlaps_official_word
        observations.append(_Observation(timing, keys, word_timed, is_official, uncertain, overlaps_official_word))
    return observations


def _connected(first: _Observation, second: _Observation) -> bool:
    return second.timing.start_ms - first.timing.end_ms <= _MAX_GAP_MS


def _matching_runs(
    observations: list[_Observation], available: list[int], keys: tuple[str, ...], used: set[int],
) -> list[list[int]]:
    matches = []
    for start, index in enumerate(available):
        first = observations[index]
        if index in used or first.keys != keys[:len(first.keys)]:
            continue
        end = start + 1
        matched = len(first.keys)
        while matched < len(keys) and end < len(available):
            previous, following = available[end - 1:end + 1]
            word = observations[following]
            if (
                following in used or not observations[previous].word_timed or not word.word_timed
                or not _connected(observations[previous], word)
                or word.keys != keys[matched:matched + len(word.keys)]
            ):
                break
            matched += len(word.keys)
            end += 1
        if matched == len(keys):
            matches.append(available[start:end])
    return matches


def _duplicates(first: _Observation, second: _Observation) -> bool:
    return first.keys == second.keys and _same_occurrence(first.timing, second.timing)


def _authored_cues(
    streams: list[list[_Observation]], authored: Sequence[str],
) -> tuple[list[Cue], list[set[int]]]:
    available = [[index for index, word in enumerate(stream) if not word.is_official] for stream in streams]
    expected = [(phrase, _keys(phrase)) for phrase in authored]
    counts = Counter(keys for _, keys in expected)
    used: list[set[int]] = [set() for _ in streams]
    cues = []
    for phrase, keys in expected:
        if not keys:
            continue
        matches = []
        for source, observations in enumerate(streams):
            for run in _matching_runs(observations, available[source], keys, used[source]):
                words = [observations[index] for index in run]
                matches.append((source, run, words, _make_cue(words, phrase)))
        matches.sort(key=lambda match: (match[3].start_ms, match[3].end_ms))
        occurrences = []
        for match in matches:
            if occurrences and _same_occurrence(occurrences[-1][0][3], match[3]):
                occurrences[-1].append(match)
            else:
                occurrences.append([match])
        if occurrences:
            source, _, words, selected = max(
                occurrences[0], key=lambda match: (match[3].alignment_status == "adlib", match[3].confidence or 0),
            )
            cues.append(replace(selected, alignment_status="review") if len(occurrences) > counts[keys] else selected)
            for duplicate_source, duplicate_run, _, _ in occurrences[0]:
                used[duplicate_source].update(duplicate_run)
            for other_source, observations in enumerate(streams):
                if other_source != source:
                    used[other_source].update(
                        index for index in available[other_source]
                        if any(_duplicates(observations[index], word) for word in words)
                    )
        counts[keys] -= 1
    return cues, used


def _automatic_word(word: _Observation) -> bool:
    confidence = word.timing.confidence
    return (
        word.word_timed and not word.is_official and not word.in_uncertain_lyrics
        and confidence is not None and confidence >= _MIN_AUTOMATIC_CONFIDENCE
        and word.timing.end_ms - word.timing.start_ms <= 2000
        and all(key in _INTERJECTIONS for key in word.keys)
    )


def _independent_overlap(run: list[_Observation]) -> bool:
    return (
        1 <= sum(len(word.keys) for word in run) <= 4
        and run[-1].timing.end_ms - run[0].timing.start_ms <= 2200
        and sum(word.overlaps_official_word for word in run) * 2 >= len(run)
        and all(word.word_timed and not word.in_uncertain_lyrics
                and (word.timing.confidence or 0) >= _MIN_OVERLAP_WORD_CONFIDENCE for word in run)
        and (_confidence([word.timing for word in run]) or 0) >= _MIN_OVERLAP_CONFIDENCE
    )


def _automatic_runs(
    observations: list[_Observation], used: set[int], *, independent: bool,
) -> list[list[_Observation]]:
    runs = []
    run: list[_Observation] = []

    def end_run() -> None:
        if run and (all(_automatic_word(word) for word in run) or (independent and _independent_overlap(run))):
            runs.append(run.copy())
        run.clear()

    for index, word in enumerate(observations):
        if run and not _connected(run[-1], word):
            end_run()
        if index in used or word.is_official:
            end_run()
        else:
            run.append(word)
    end_run()
    return runs


def _make_cue(words: list[_Observation], phrase: str = "") -> Cue:
    timings = [word.timing for word in words]
    detected = _join_words([timing.text for timing in timings])
    displayed: list[WordTiming] = []
    tokens = _tokens(phrase)
    position = 0
    for word in words:
        if word.word_timed:
            text = word.timing.text.strip()
            if tokens:
                start = tokens[position].start
                end = tokens[position + len(word.keys) - 1].end
                text = phrase[start:end]
            displayed.append(replace(word.timing, text=text, reference_index=None))
        position += len(word.keys)
    review = not phrase or any(
        word.in_uncertain_lyrics or not word.word_timed or word.timing.confidence is None
        or word.timing.confidence < 0.60 for word in words
    )
    return Cue(
        start_ms=timings[0].start_ms,
        end_ms=max(timing.end_ms for timing in timings),
        text=phrase or detected,
        words=displayed,
        confidence=_confidence(timings),
        detected_text=detected,
        reference_text=phrase,
        alignment_status="review" if review else "adlib",
    )


def _automatic_cues(streams: list[list[_Observation]], used: list[set[int]], first_source: int) -> list[Cue]:
    runs = [
        (source, run)
        for source in range(first_source, len(streams))
        for run in _automatic_runs(streams[source], used[source], independent=source == 1)
    ]
    runs.sort(key=lambda item: (len(item[1]), _confidence([word.timing for word in item[1]]) or 0), reverse=True)
    cues = []
    accepted: list[list[_Observation]] = [[] for _ in streams]
    for source, run in runs:
        other_words = [word for index, words in enumerate(accepted) if index != source for word in words]
        independent = []
        for word in run:
            if any(_duplicates(word, other) for other in other_words):
                if independent:
                    cues.append(_make_cue(independent))
                    independent = []
            else:
                independent.append(word)
                accepted[source].append(word)
        if independent:
            cues.append(_make_cue(independent))
    return cues


def detect_adlibs(
    detected: Sequence[Cue], official: Sequence[Cue], authored_adlibs: Sequence[str] = (), *,
    secondary: Sequence[Cue] = (),
) -> list[Cue]:
    """Return an independent cue track without assigning unheard words a timestamp."""
    streams = [_observations(detected, official)]
    if secondary:
        streams.append(_observations(secondary, official, independent=True))
    cues, used = _authored_cues(streams, authored_adlibs)
    if any(not word.estimated for cue in official for word in cue.words):
        first_source = 0 if any(cue.reference_text for cue in official) else 1
        cues.extend(_automatic_cues(streams, used, first_source))
    return sorted(cues, key=lambda cue: (cue.start_ms, cue.end_ms))
