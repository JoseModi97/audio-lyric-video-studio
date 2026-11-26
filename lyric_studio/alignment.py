"""Align exact reference wording within observed audio timing spans."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from functools import lru_cache

from .project import Cue, WordTiming


@dataclass(frozen=True)
class Token:
    key: str
    start: int
    end: int


@dataclass(frozen=True)
class ReferenceLine:
    text: str
    section: str | None
    tokens: list[Token]


@dataclass(frozen=True)
class HeardWord:
    timing: WordTiming
    segment_index: int
    has_word_timing: bool
    timing_estimated: bool = False


_APOSTROPHES = "'’ʼ"
_SCORE_SCALE = 100
_MAX_ALIGNMENT_CELLS = 650_000
_PHONETIC_REWRITES = (
    ("ough", "o"),
    ("ght", "t"),
    ("ph", "f"),
    ("ck", "k"),
    ("qu", "kw"),
)
_CONTRACTIONS = {"cannot": "cant", "gonna": "goingto", "wanna": "wantto", "gotta": "gotto"}


def _is_cjk(character: str) -> bool:
    code = ord(character)
    return 0x3040 <= code <= 0x30FF or 0x3400 <= code <= 0x9FFF or 0x20000 <= code <= 0x323AF


def _key(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text).casefold()
    folded = "".join(character for character in folded if character not in _APOSTROPHES)
    if any("LATIN" in unicodedata.name(character, "") for character in folded):
        folded = "".join(
            character
            for character in unicodedata.normalize("NFKD", folded)
            if not unicodedata.combining(character)
        )
    return _CONTRACTIONS.get(folded, folded)


def _tokens(text: str) -> list[Token]:
    tokens: list[Token] = []
    index = 0
    while index < len(text):
        character = text[index]
        if unicodedata.category(character)[0] not in "LN":
            index += 1
            continue
        start = index
        index += 1
        while index < len(text):
            character = text[index]
            category = unicodedata.category(character)[0]
            if category == "M":
                index += 1
                continue
            if _is_cjk(text[start]) or _is_cjk(character):
                break
            if category in "LN":
                index += 1
                continue
            if (
                character in _APOSTROPHES
                and index + 1 < len(text)
                and text[index + 1].isalpha()
            ):
                index += 1
                continue
            break
        tokens.append(Token(_key(text[start:index]), start, index))
    return tokens


def _reference_lines(reference: str) -> list[ReferenceLine]:
    lines: list[ReferenceLine] = []
    section = None
    for raw_line in reference.splitlines():
        line = raw_line.strip()
        label = re.fullmatch(r"\[([^\[\]]+)\]", line)
        if label:
            section = label.group(1).strip()
        elif tokens := _tokens(line):
            lines.append(ReferenceLine(line, section, tokens))
    return lines


@lru_cache(maxsize=8192)
def _sound_key(key: str) -> str:
    for old, new in _PHONETIC_REWRITES:
        key = key.replace(old, new)
    if key.endswith("e") and len(key) > 3:
        key = key[:-1]
    key = re.sub(r"([a-z])\1+", r"\1", key)
    return key[:1] + re.sub("[aeiouy]", "", key[1:])


@lru_cache(maxsize=16384)
def _similarity(heard: str, reference: str) -> int:
    if heard == reference:
        return _SCORE_SCALE
    if min(len(heard), len(reference)) < 3 or abs(len(heard) - len(reference)) > 4:
        return 0
    ratio = round(100 * SequenceMatcher(None, heard, reference, autojunk=False).ratio())
    if (
        len(heard) >= 4
        and len(reference) >= 4
        and heard.isascii()
        and reference.isascii()
        and len(_sound_key(heard)) >= 2
        and _sound_key(heard) == _sound_key(reference)
    ):
        ratio = max(ratio, 80)
    return ratio if ratio >= 67 else 0


def _match_window(heard: list[str], reference: list[str]) -> list[tuple[int, int, int]]:
    """Globally match a bounded window, allowing both audio and reference gaps."""
    if not heard or not reference:
        return []
    gap = 65
    previous = [-gap * index for index in range(len(reference) + 1)]
    trace = [bytearray(len(reference) + 1) for _ in range(len(heard) + 1)]
    for row, heard_key in enumerate(heard, start=1):
        current = [-gap * row]
        moves = trace[row]
        for column, reference_key in enumerate(reference, start=1):
            score = _similarity(heard_key, reference_key)
            drop_heard = previous[column] - gap
            drop_reference = current[column - 1] - gap
            if score and (diagonal := previous[column - 1] + 2 * score - 90) >= max(
                drop_heard, drop_reference
            ):
                moves[column] = 1
                current.append(diagonal)
            elif drop_heard >= drop_reference:
                moves[column] = 2
                current.append(drop_heard)
            else:
                current.append(drop_reference)
        previous = current

    matches = []
    row = len(heard)
    column = len(reference)
    while row and column:
        move = trace[row][column]
        if move == 1:
            row -= 1
            column -= 1
            matches.append((row, column, _similarity(heard[row], reference[column])))
        elif move == 2:
            row -= 1
        else:
            column -= 1
    return matches[::-1]


def _sequence_matches(heard: list[str], reference: list[str]) -> list[tuple[int, int, int]]:
    if len(heard) * len(reference) <= _MAX_ALIGNMENT_CELLS:
        return _match_window(heard, reference)
    # Exact anchors bound both memory and expensive fuzzy comparisons on long tracks.
    # A large gap without anchors is intentionally left for review.
    matches = []
    last_heard = last_reference = 0
    for heard_at, reference_at, size in SequenceMatcher(
        None, heard, reference, autojunk=max(len(heard), len(reference)) > 2500
    ).get_matching_blocks():
        if (heard_at - last_heard) * (reference_at - last_reference) <= _MAX_ALIGNMENT_CELLS:
            matches.extend(
                (last_heard + row, last_reference + column, score)
                for row, column, score in _match_window(
                    heard[last_heard:heard_at], reference[last_reference:reference_at]
                )
            )
        matches.extend(
            (heard_at + offset, reference_at + offset, _SCORE_SCALE) for offset in range(size)
        )
        last_heard = heard_at + size
        last_reference = reference_at + size
    return matches


def _ambiguous_lines(lines: list[ReferenceLine], heard: list[str]) -> set[int]:
    keys = [tuple(token.key for token in line.tokens) for line in lines]
    expected = Counter(keys)
    by_length: dict[int, set[tuple[str, ...]]] = defaultdict(set)
    for key in expected:
        if len(key) <= 16:
            by_length[len(key)].add(key)
    observed: Counter[tuple[str, ...]] = Counter()
    for length, candidates in by_length.items():
        for start in range(len(heard) - length + 1):
            key = tuple(heard[start : start + length])
            if key in candidates:
                observed[key] += 1
    return {index for index, key in enumerate(keys) if observed[key] > expected[key]}


def _display_span(line: ReferenceLine, first: int, last: int) -> str:
    start = 0 if first == 0 else line.tokens[first].start
    end = line.tokens[last + 1].start if last + 1 < len(line.tokens) else len(line.text)
    return line.text[start:end].strip()


def _display_selection(line: ReferenceLine, indices: list[int]) -> str:
    spans: list[str] = []
    first = last = indices[0]
    for position in indices[1:]:
        if position != last + 1:
            spans.append(_display_span(line, first, last))
            first = position
        last = position
    spans.append(_display_span(line, first, last))
    return " ".join(spans)


def _confidence(words: list[WordTiming]) -> float | None:
    values = [word.confidence for word in words if word.confidence is not None]
    return round(sum(values) / len(values), 3) if values else None


def _has_line_anchor(line: ReferenceLine, matches: dict[int, list[tuple[int, int]]]) -> bool:
    positions = {position for pairs in matches.values() for position, _ in pairs}
    return len(positions) >= 2 or any(
        score >= 85 and (len(line.tokens) <= 2 or len(line.tokens[position].key) >= 4)
        for pairs in matches.values() for position, score in pairs
    )


def _infer_regions(
    lines: list[ReferenceLine], words: list[HeardWord], anchored: dict[int, tuple[int, int]],
) -> dict[int, tuple[int, int, float]]:
    """Place a single missing line on an observed segment between reliable anchors."""
    inferred = {}
    ordered = sorted(anchored)
    for previous, following in zip(ordered, ordered[1:]):
        if following != previous + 2:
            continue
        first, last = anchored[previous][1] + 1, anchored[following][0] - 1
        if last < first:
            continue
        region = words[first:last + 1]
        segment = region[0].segment_index
        if segment in {words[first - 1].segment_index, words[last + 1].segment_index} or any(
            word.segment_index != segment for word in region
        ):
            continue
        source = [token.key for word in region for token in _tokens(word.timing.text)]
        target = [token.key for token in lines[previous + 1].tokens]
        if abs(len(source) - len(target)) > max(1, len(target) // 3):
            continue
        similarity = SequenceMatcher(None, " ".join(source), " ".join(target), autojunk=False).ratio()
        if similarity >= 0.50:
            inferred[previous + 1] = (first, last, round(similarity, 3))
    return inferred


def _extend_edge(
    words: list[HeardWord], anchor: int, stop: int, step: int, missing: int, neighbor_time: int,
) -> int:
    """Use nearby detected words in the anchor's segment to cover missing edge wording."""
    original = words[anchor]
    edge = anchor
    for index in range(anchor + step, stop, step):
        if not missing:
            break
        observed = words[index]
        timing = observed.timing
        token_count = len(_tokens(timing.text))
        if observed.segment_index != original.segment_index or not 0 < token_count <= missing:
            break
        if step < 0:
            gap = words[edge].timing.start_ms - timing.end_ms
            expansion = original.timing.start_ms - timing.start_ms
            overlaps = timing.start_ms < neighbor_time
        else:
            gap = timing.start_ms - words[edge].timing.end_ms
            expansion = timing.end_ms - original.timing.end_ms
            overlaps = timing.end_ms > neighbor_time
        if gap > 500 or expansion > 1500 or overlaps:
            break
        edge = index
        missing -= token_count
    return edge


def _extend_regions(
    lines: list[ReferenceLine], words: list[HeardWord], regions: dict[int, tuple[int, int]],
    matches: dict[int, dict[int, list[tuple[int, int]]]],
) -> dict[int, tuple[int, int]]:
    expanded = regions.copy()
    ordered = sorted(regions)
    for offset, line_index in enumerate(ordered):
        line_matches = matches.get(line_index)
        if not line_matches:
            continue
        first, last = regions[line_index]
        previous = expanded[ordered[offset - 1]] if offset else None
        following = regions[ordered[offset + 1]] if offset + 1 < len(ordered) else None
        positions = [position for pairs in line_matches.values() for position, _ in pairs]
        earliest = max(word.timing.end_ms for word in words[previous[0]:previous[1] + 1]) if previous else 0
        latest = words[following[0]].timing.start_ms if following else words[-1].timing.end_ms
        first = _extend_edge(words, first, previous[1] if previous else -1, -1, min(positions), earliest)
        last = _extend_edge(words, last, following[0] if following else len(words), 1,
                            len(lines[line_index].tokens) - max(positions) - 1, latest)
        expanded[line_index] = first, last
    return expanded


def _place_word_matches(
    words: list[HeardWord], by_word: dict[int, list[tuple[int, int, int, int]]],
) -> tuple[list[HeardWord], dict[int, dict[int, list[tuple[int, int]]]]]:
    aligned_words: list[HeardWord] = []
    line_matches: dict[int, dict[int, list[tuple[int, int]]]] = defaultdict(dict)
    for index, word in enumerate(words):
        pairs = by_word.get(index, [])
        lines = {line for _, line, _, _ in pairs}
        if len(lines) <= 1:
            if pairs:
                line_matches[pairs[0][1]][len(aligned_words)] = [(position, score) for _, _, position, score in pairs]
            aligned_words.append(word)
            continue

        # Whisper can put several tokens inside one timed word. A supplied line
        # break within that span should not discard the recognized lyric words.
        timing = word.timing
        tokens = _tokens(timing.text)
        duration = timing.end_ms - timing.start_ms
        if not word.has_word_timing or duration < len(tokens):
            aligned_words.append(word)
            continue
        matched_tokens = {token: (line, position, score) for token, line, position, score in pairs}
        token_starts = [0, *(token.start for token in tokens[1:]), len(timing.text)]
        for offset in range(len(tokens)):
            if offset in matched_tokens:
                line, position, score = matched_tokens[offset]
                line_matches[line][len(aligned_words)] = [(position, score)]
            subword = replace(
                timing,
                start_ms=timing.start_ms + duration * offset // len(tokens),
                end_ms=timing.start_ms + duration * (offset + 1) // len(tokens),
                text=timing.text[token_starts[offset]:token_starts[offset + 1]].strip(),
            )
            aligned_words.append(replace(word, timing=subword, timing_estimated=True))
    return aligned_words, line_matches


def _line_cue(
    line: ReferenceLine, region: list[HeardWord], matches: dict[int, list[tuple[int, int]]],
    first: int, ambiguous: bool, inferred_confidence: float | None,
) -> Cue:
    highlighted = []
    checked = []
    placed = set()
    weak_match = False
    for index, heard_word in enumerate(region, start=first):
        timing = heard_word.timing
        if pairs := matches.get(index):
            score = min(score for _, score in pairs) / _SCORE_SCALE
            positions = sorted(position for position, _ in pairs)
            placed.update(positions)
            complete_word = len(positions) == len(_tokens(timing.text))
            weak_match = weak_match or not complete_word or score < 0.90 or (
                timing.confidence is not None and timing.confidence < 0.60
            )
            confidence = min(timing.confidence, score) if timing.confidence is not None else score
            timing = replace(timing, text=_display_selection(line, positions), confidence=confidence)
            if (
                heard_word.has_word_timing and score >= 0.77 and complete_word
                and positions[-1] - positions[0] + 1 == len(positions)
            ):
                highlighted.append(timing)
            checked.append(timing)

    missing = [position for position in range(len(line.tokens)) if position not in placed]
    confidence = inferred_confidence if inferred_confidence is not None else _confidence(checked)
    if confidence is not None and placed:
        confidence = round(confidence * len(placed) / len(line.tokens), 3)
    extra_audio = any(_tokens(word.timing.text) for index, word in enumerate(region, start=first) if index not in matches)
    pause = any(
        following.timing.start_ms - previous.timing.end_ms > 1200 for previous, following in zip(region, region[1:])
    )
    review = bool(missing) or ambiguous or extra_audio or pause or weak_match or any(
        word.timing_estimated for word in region
    )
    start_ms = region[0].timing.start_ms
    return Cue(
        start_ms=start_ms,
        end_ms=max(start_ms + 1, max(word.timing.end_ms for word in region)),
        text=line.text,
        words=highlighted,
        confidence=confidence,
        detected_text=_join_words([word.timing.text for word in region]),
        reference_text=line.text,
        alignment_status="review" if review else "matched",
        section=line.section,
        unmatched_reference=[_display_selection(line, missing)] if missing else [],
    )


def align_reference(detected: list[Cue], reference: str) -> list[Cue]:
    """Time exact reference lines from observed audio and retain disagreements for review."""
    if not reference.strip():
        return detected
    lines = _reference_lines(reference)
    if not detected or not lines:
        return []

    reference_keys = []
    reference_indices = []
    for line_index, line in enumerate(lines):
        reference_keys.extend(token.key for token in line.tokens)
        reference_indices.extend((line_index, position) for position in range(len(line.tokens)))

    heard_keys: list[str] = []
    token_owners: list[tuple[int, int]] = []
    heard_words: list[HeardWord] = []
    for cue_index, cue in enumerate(detected):
        words = cue.words or [WordTiming(cue.start_ms, cue.end_ms, cue.detected_text or cue.text, cue.confidence)]
        for word in words:
            keys = [token.key for token in _tokens(word.text)]
            heard_keys.extend(keys)
            token_owners.extend((len(heard_words), offset) for offset in range(len(keys)))
            heard_words.append(HeardWord(word, cue_index, bool(cue.words)))
    matches = _sequence_matches(heard_keys, reference_keys)
    by_word: dict[int, list[tuple[int, int, int, int]]] = defaultdict(list)
    for heard_index, reference_index, score in matches:
        line_index, position = reference_indices[reference_index]
        word_index, offset = token_owners[heard_index]
        by_word[word_index].append((offset, line_index, position, score))

    heard_words, line_matches = _place_word_matches(heard_words, by_word)
    anchored = {
        index: (min(anchors), max(anchors)) for index, anchors in line_matches.items()
        if _has_line_anchor(lines[index], anchors)
    }
    inferred = _infer_regions(lines, heard_words, anchored)
    matches_for_anchored = {index: line_matches[index] for index in anchored}
    regions = _extend_regions(lines, heard_words, anchored | {
        index: (first, last) for index, (first, last, _) in inferred.items()
    }, matches_for_anchored)
    ambiguous = _ambiguous_lines(lines, heard_keys)
    placed: dict[int, Cue] = {}
    for index, (first, last) in regions.items():
        placed[index] = _line_cue(
            lines[index], heard_words[first:last + 1], matches_for_anchored.get(index, {}), first, index in ambiguous,
            inferred[index][2] if index in inferred else None,
        )

    if not placed:
        return []
    for line_index, line in enumerate(lines):
        if line_index in placed:
            continue
        nearest = min(placed, key=lambda index: (abs(index - line_index), index))
        cue = placed[nearest]
        placed[nearest] = replace(
            cue,
            alignment_status="review",
            unmatched_reference=[*cue.unmatched_reference, line.text],
        )
    return sorted(placed.values(), key=lambda cue: (cue.start_ms, cue.end_ms))


def _join_words(words: list[str]) -> str:
    value = ""
    for word in words:
        if word.strip():
            if (
                value
                and not value[-1].isspace()
                and not word[0].isspace()
                and word[0] not in ".,!?;:。，！？…)]}、"
                and not (_is_cjk(value[-1]) and _is_cjk(word[0]))
            ):
                value += " "
            value += word
    return value.strip()
