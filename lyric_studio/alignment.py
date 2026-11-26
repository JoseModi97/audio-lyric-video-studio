"""Align reference wording to the detected word timings without synthesizing timing."""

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
    cue_index: int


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


def align_reference(detected: list[Cue], reference: str) -> list[Cue]:
    """Return edited suggestions, preserving all detected timestamps and unmatched wording."""
    lines = _reference_lines(reference)
    if not detected or not lines:
        return detected

    reference_keys = []
    reference_indices = []
    for line_index, line in enumerate(lines):
        reference_keys.extend(token.key for token in line.tokens)
        reference_indices.extend((line_index, position) for position in range(len(line.tokens)))

    heard_keys: list[str] = []
    token_owners: list[int] = []
    heard_words: list[HeardWord] = []
    untimed: list[Cue] = []
    for cue_index, cue in enumerate(detected):
        if not cue.words:
            untimed.append(cue)
            continue
        for word in cue.words:
            keys = [token.key for token in _tokens(word.text)]
            heard_keys.extend(keys)
            token_owners.extend([len(heard_words)] * len(keys))
            heard_words.append(HeardWord(word, cue_index))
    matches = _sequence_matches(heard_keys, reference_keys)
    by_word: dict[int, list[tuple[int, int, int]]] = defaultdict(list)
    line_support: Counter[int] = Counter()
    for heard_index, reference_index, score in matches:
        line_index, position = reference_indices[reference_index]
        by_word[token_owners[heard_index]].append((line_index, position, score))
        if score >= 85:
            line_support[line_index] += 1

    ambiguous = _ambiguous_lines(lines, heard_keys)
    line_positions: dict[int, set[int]] = defaultdict(set)
    grouped: list[tuple[int | None, list[tuple[HeardWord, list[int], int]]]] = []
    for index, word in enumerate(heard_words):
        hits = by_word[index]
        lines_hit = {line for line, _, _ in hits}
        line_index = next(iter(lines_hit)) if len(lines_hit) == 1 else None
        positions = [position for _, position, _ in hits] if line_index is not None else []
        score = min((score for _, _, score in hits), default=0)
        previous = grouped[-1][1][-1][0] if grouped else None
        new_group = (
            previous is None
            or grouped[-1][0] != line_index
            or word.timing.start_ms - previous.timing.end_ms > 1200
            or (line_index is None and previous.cue_index != word.cue_index)
        )
        if new_group:
            grouped.append((line_index, []))
        grouped[-1][1].append((word, positions, score))

    result: list[Cue] = []
    cue_indices_by_line: dict[int, list[int]] = defaultdict(list)
    for line_index, group in grouped:
        first_word = group[0][0]
        detected_text = _join_words([word.timing.text for word, _, _ in group])
        if not detected_text:
            continue
        line = lines[line_index] if line_index is not None else None
        paired_positions = sorted({position for _, positions, _ in group for position in positions})
        reference_text = _display_selection(line, paired_positions) if line is not None else ""
        confirmed_words = []
        accepted_positions = []
        rejected = False
        for heard_word, positions, score in group:
            timing = heard_word.timing
            if line is not None and positions:
                required = 77 if line_support[line_index] >= 2 else 90
                if score >= required and len(positions) == len(_tokens(timing.text)):
                    replacement = _display_selection(line, positions)
                    match_confidence = score / _SCORE_SCALE
                    timing = replace(
                        timing,
                        text=replacement,
                        confidence=min(timing.confidence, match_confidence)
                        if timing.confidence is not None
                        else match_confidence,
                    )
                    accepted_positions.extend(positions)
                else:
                    rejected = True
            confirmed_words.append(timing)

        if line is not None and len(accepted_positions) == len(line.tokens):
            final_text = line.text
        elif line is not None and len(accepted_positions) == sum(len(positions) for _, positions, _ in group):
            final_text = _display_selection(line, accepted_positions)
        else:
            final_text = _join_words([word.text for word in confirmed_words])
        confidence = _confidence(confirmed_words)
        review = rejected or line_index in ambiguous or any(
            word.confidence is not None and word.confidence < 0.60 for word in confirmed_words
        )
        if line_index is not None:
            line_positions[line_index].update(accepted_positions)
            cue_indices_by_line[line_index].append(len(result))
        start_ms = first_word.timing.start_ms
        end_ms = max(word.timing.end_ms for word, _, _ in group)
        result.append(
            Cue(
                start_ms=start_ms,
                end_ms=max(start_ms + 1, end_ms),
                text=final_text,
                words=confirmed_words,
                confidence=confidence,
                detected_text=detected_text,
                reference_text=reference_text,
                alignment_status="review" if review else ("matched" if line is not None else "detected"),
                section=line.section if line is not None else detected[first_word.cue_index].section,
            )
        )

    if not result:
        result = untimed
        untimed = []
    if not result:
        return detected
    for line_index, line in enumerate(lines):
        matching_positions = line_positions[line_index]
        missing = [position for position in range(len(line.tokens)) if position not in matching_positions]
        if not missing:
            continue
        if cue_indices_by_line:
            nearest = min(cue_indices_by_line, key=lambda index: (abs(index - line_index), index))
            cue_index = cue_indices_by_line[nearest][0]
        else:
            cue_index = 0
        cue = result[cue_index]
        result[cue_index] = replace(
            cue,
            alignment_status="review",
            unmatched_reference=[*cue.unmatched_reference, _display_selection(line, missing)],
        )
    return sorted([*result, *untimed], key=lambda cue: (cue.start_ms, cue.end_ms))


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
