"""Align exact reference wording within observed audio timing spans."""

from __future__ import annotations

import re
import unicodedata
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from collections.abc import Sequence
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


@dataclass(frozen=True)
class InferredSpan:
    first: int
    last: int
    confidence: float
    words: tuple[WordTiming, ...] = ()


@dataclass(frozen=True)
class UnplacedSpan:
    start_line: int
    end_line: int
    lines: tuple[ReferenceLine, ...]
    start_ms: int
    end_ms: int
    context_before: tuple[str, ...] = ()
    context_after: tuple[str, ...] = ()


_APOSTROPHES = "'’ʼ"
_CYRILLIC_LOOKALIKES = str.maketrans("аеорсхіу", "aeopcxiy")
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
_SECTION_HEADING = re.compile(
    r"(?:intro|outro|pre[- ]?chorus|chorus|verse|hook|bridge|interlude|instrumental|refrain|breakdown)"
    r"(?:[ -]+(?:\d+|[ivx]+|one|two|three|four|five|six|seven|eight|nine|ten))?", re.IGNORECASE,
)


def _is_cjk(character: str) -> bool:
    code = ord(character)
    return 0x3040 <= code <= 0x30FF or 0x3400 <= code <= 0x9FFF or 0x20000 <= code <= 0x323AF


def _key(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text).casefold()
    folded = "".join(character for character in folded if character not in _APOSTROPHES)
    if any("LATIN" in unicodedata.name(character, "") for character in folded):
        folded = folded.translate(_CYRILLIC_LOOKALIKES)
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
        elif (line.isupper() or line.endswith(':')) and _SECTION_HEADING.fullmatch(line.rstrip(':').strip()):
            section = line.rstrip(':').strip()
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
    """Globally match a bounded window, allowing audio/reference gaps and 2-to-1/1-to-2 splits."""
    if not heard or not reference:
        return []
    gap = 65
    columns = len(reference) + 1
    previous = [-gap * index for index in range(columns)]
    prev2: list[int] | None = None
    trace = [bytearray(columns) for _ in range(len(heard) + 1)]
    compound_scores: dict[tuple[int, int], int] = {}
    for row, heard_key in enumerate(heard, start=1):
        current = [-gap * row]
        moves = trace[row]
        prev_heard = heard[row - 2] if row >= 2 else ""
        joined_heard = prev_heard + heard_key if row >= 2 and prev_heard and heard_key else ""
        for column, reference_key in enumerate(reference, start=1):
            score = _similarity(heard_key, reference_key)
            drop_heard = previous[column] - gap
            drop_reference = current[column - 1] - gap
            best = drop_heard if drop_heard >= drop_reference else drop_reference
            best_move = 2 if drop_heard >= drop_reference else 0

            if score and (diagonal := previous[column - 1] + 2 * score - 90) >= best:
                best = diagonal
                best_move = 1

            # Two heard tokens merging into one reference token (e.g. "natete" + "mesha" -> "natetetemesha").
            # Require the join to meaningfully outperform matching either piece on its own so a long exact
            # match never absorbs an unrelated adjacent short word.
            if row >= 2 and prev2 is not None and len(reference_key) >= 5 and joined_heard:
                cscore = _similarity(joined_heard, reference_key)
                if (
                    cscore >= 75
                    and cscore > max(_similarity(prev_heard, reference_key), score) + 10
                    and (merge_score := prev2[column - 1] + 2 * cscore - 110) > best
                ):
                    best = merge_score
                    best_move = 3
                    compound_scores[(row, column)] = cscore

            # One heard token spanning two reference tokens (e.g. "kamakawa" -> "kama" + "kawa").
            if column >= 2 and len(heard_key) >= 5:
                prev_ref = reference[column - 2]
                if prev_ref and reference_key:
                    cscore = _similarity(heard_key, prev_ref + reference_key)
                    if (
                        cscore >= 75
                        and cscore > max(_similarity(heard_key, prev_ref), score) + 10
                        and (split_score := previous[column - 2] + 2 * cscore - 110) > best
                    ):
                        best = split_score
                        best_move = 4
                        compound_scores[(row, column)] = cscore

            moves[column] = best_move
            current.append(best)
        prev2 = previous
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
        elif move == 3:
            cscore = compound_scores[(row, column)]
            matches.append((row - 1, column - 1, cscore))
            matches.append((row - 2, column - 1, cscore))
            row -= 2
            column -= 1
        elif move == 4:
            cscore = compound_scores[(row, column)]
            matches.append((row - 1, column - 1, cscore))
            matches.append((row - 1, column - 2, cscore))
            row -= 1
            column -= 2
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


def _opening_repeat_needs_review(cue: Cue, keys: Sequence[str], word: WordTiming, index: int) -> bool:
    return (
        cue.start_ms <= 1000 and cue.alignment_status == "review" and bool(cue.reference_text)
        and 0 < index < len(keys)
        and word.start_ms - cue.start_ms < index * 60
        and (word.estimated or word.confidence is None or word.confidence < 0.60)
        and all(key == keys[index] for key in keys[:index])
    )


def _has_line_anchor(line: ReferenceLine, matches: dict[int, list[tuple[int, int]]]) -> bool:
    positions = {position for pairs in matches.values() for position, _ in pairs}
    return len(positions) >= 2 or any(
        score >= 85 and (len(line.tokens) <= 2 or len(line.tokens[position].key) >= 4)
        for pairs in matches.values() for position, score in pairs
    )


def _move_separated_repeat(words: list[HeardWord], matches: dict[int, list[tuple[int, int]]],
                           ordered: list[int], leading: bool) -> bool:
    if len(ordered) < 3 or len(matches[ordered[0]]) != 1:
        return False
    first = ordered[0]
    key = [token.key for token in _tokens(words[first].timing.text)]
    if len(key) != 1:
        return False
    step = 1 if leading else -1
    run = [first]
    for index in ordered[1:]:
        previous = run[-1]
        if (len(matches[index]) != 1 or matches[index][0][0] - matches[previous][0][0] != step
                or [token.key for token in _tokens(words[index].timing.text)] != key):
            break
        run.append(index)
    if not 2 <= len(run) < len(ordered):
        return False
    chronological = sorted(run)
    if not any(words[right].timing.start_ms - words[left].timing.end_ms > 1400
               for left, right in zip(chronological, chronological[1:])):
        return False
    inside = ordered[len(run)]
    missing = abs(matches[inside][0][0] - matches[run[-1]][0][0]) - 1

    def pause(outer: int, inner: int) -> int:
        left, right = sorted((outer, inner))
        return words[right].timing.start_ms - words[left].timing.end_ms

    nearby: list[int] = []
    for index in range(inside - step, first - step, -step):
        if pause(index, inside) > 850 + 600 * missing + 800 * len(run):
            break
        if [token.key for token in _tokens(words[index].timing.text)] != key:
            nearby.clear()
            continue
        if nearby and pause(index, nearby[-1]) > 700:
            nearby.clear()
        nearby.append(index)
        if len(nearby) == len(run) and abs(inside - nearby[0]) > missing:
            values = [matches.pop(position) for position in run]
            matches.update(zip(reversed(nearby), values))
            return True
    return False


def _tighten_repeated_edges(words: list[HeardWord], matches: dict[int, list[tuple[int, int]]]) -> bool:
    """Prefer an audible repeat next to the rest of its line over an isolated one."""
    changed = False
    for leading in (True, False):
        ordered = sorted(matches, reverse=not leading)
        if _move_separated_repeat(words, matches, ordered, leading):
            changed = True
            continue
        if len(ordered) < 2:
            break
        edge, inside = ordered[:2]
        positions = [position for position, _ in matches[edge]]
        inner_positions = [position for position, _ in matches[inside]]
        old, inner = words[edge].timing, words[inside].timing
        skipped = min(inner_positions) - max(positions) if leading else min(positions) - max(inner_positions)
        delay = inner.start_ms - old.end_ms if leading else old.start_ms - inner.end_ms
        if not 1 <= skipped <= 5 or delay < 1400 + 550 * (skipped - 1):
            continue
        edge_keys = [token.key for token in _tokens(old.text)]
        step = -1 if leading else 1
        for index in range(inside + step, edge, step):
            candidate = words[index].timing
            gap = inner.start_ms - candidate.end_ms if leading else candidate.start_ms - inner.end_ms
            if gap > 700 + 600 * (skipped - 1):
                break
            between = words[min(index, inside) + 1:max(index, inside)]
            if (gap >= 70 * (skipped - 1) and len(between) >= skipped - 1
                    and [token.key for token in _tokens(candidate.text)] == edge_keys):
                matches[index] = matches.pop(edge)
                changed = True
                break
    return changed


def _partition_reference_gap(lines: list[ReferenceLine], words: list[HeardWord]) -> list[tuple[int, int, float]]:
    """Split a bracketed run at real observed word edges, using text to guide the split."""
    targets = [''.join(token.key for token in line.tokens) for line in lines]
    source = [''.join(token.key for token in _tokens(word.timing.text)) for word in words]
    raw_chars, lyric_chars = ''.join(source), ''.join(targets)
    required_words = sum(len(line.tokens) for line in lines)
    if not raw_chars or not lyric_chars or len(words) < len(lines):
        return []

    start, end = words[0].timing.start_ms, words[-1].timing.end_ms
    ratio = sum(bool(value) for value in source) / required_words
    if end - start < 85 * required_words or ratio < 0.45:
        return []
    if any(right.timing.start_ms - left.timing.end_ms > 1600 for left, right in zip(words, words[1:])):
        return []

    blocks = [block for block in SequenceMatcher(None, lyric_chars, raw_chars, autojunk=False).get_matching_blocks()
              if block.size >= 2]
    support = sum(block.size for block in blocks) / len(lyric_chars)
    # A tight, continuous run between two spoken neighbors can be tentatively
    # placed even when recognition spells the lyric differently. Long runs or
    # spans with extra speech need matching text to constrain their edges.
    if support < 0.50 and (not 0.70 <= ratio <= 1.8 or end - start > 950 * required_words):
        return []

    offsets = [0]
    for word_text in source:
        offsets.append(offsets[-1] + len(word_text))
    left, right = 0, len(words)
    if ratio > 1.8 and blocks:
        first, last = blocks[0], blocks[-1]
        # Leave room for weak syllables at the edges without spreading the
        # lyrics across unrelated detected words before or after this run.
        left = max(0, bisect_right(offsets, first.b) - 1 - min(first.a // 3, 3))
        tail = len(lyric_chars) - last.a - last.size
        right = min(len(words), bisect_left(offsets, last.b + last.size) + min((tail + 2) // 3, 3))
        if right - left < len(lines):
            return []
    if words[right - 1].timing.end_ms - words[left].timing.start_ms > 1250 * required_words + 1000:
        return []

    points = [(0, offsets[left])]
    for block in blocks:
        for lyric, audio in ((block.a, block.b), (block.a + block.size, block.b + block.size)):
            if points[-1][0] < lyric < len(lyric_chars) and offsets[left] <= audio <= offsets[right]:
                points.append((lyric, audio))
    points.append((len(lyric_chars), offsets[right]))
    positions = [position for position, _ in points]
    boundaries = [left]
    lyric = 0
    for index, target in enumerate(targets[:-1]):
        lyric += len(target)
        upper = bisect_right(positions, lyric)
        p0, a0 = points[upper - 1]
        p1, a1 = points[upper]
        audio = a0 + (a1 - a0) * (lyric - p0) / (p1 - p0)
        limit = right - (len(lines) - index - 1)
        edge = max(boundaries[-1] + 1, min(bisect_left(offsets, audio), limit))
        minimum_end = words[boundaries[-1]].timing.start_ms + 130 * len(lines[index].tokens)
        while edge < limit and words[edge - 1].timing.end_ms < minimum_end:
            edge += 1
        boundaries.append(edge)
    boundaries.append(right)
    confidence = round(min(0.65, support), 3)
    return [(first, last - 1, confidence) for first, last in zip(boundaries, boundaries[1:])]


def _repeated_word_spans(lines: list[ReferenceLine], words: list[HeardWord]) -> list[InferredSpan]:
    keys = {token.key for line in lines for token in line.tokens}
    if len(keys) != 1 or len(words) < 2:
        return []
    key = next(iter(keys))
    needed = sum(len(line.tokens) for line in lines)
    if needed < 2 or len(key) < 3:
        return []
    # Singing can split a single repeated lyric into multiple recognized words.
    # Follow a nearby series of plausible pronunciations rather than using the
    # whole surrounding gap or inventing extra repeats.
    spans: list[tuple[int, int, int]] = []
    best: list[tuple[int, int, int]] = []
    index = 0
    while index < len(words):
        start = words[index].timing.start_ms
        if spans and start - words[spans[-1][1]].timing.end_ms > 1200:
            spans = []
        found = None
        joined = ''
        for end in range(index, min(index + 3, len(words))):
            if words[end].timing.end_ms - start > 1900:
                break
            if end > index and words[end].timing.start_ms - words[end - 1].timing.end_ms > 220:
                break
            joined += ''.join(token.key for token in _tokens(words[end].timing.text))
            if not joined.startswith(key[:2]) and not key[:2].startswith(joined):
                break
            score = _similarity(joined, key)
            if not score and end > index and joined[-1:] in ('a', 'e', 'i', 'o', 'u') and joined[-1:] != key[-1:]:
                score = _similarity(joined[:-1], key)
            if score:
                found = index, end, score
                break
        if found is None:
            index += 1
            continue
        spans.append(found)
        if len(spans) > len(best):
            best = spans[:needed]
        if len(best) >= needed:
            break
        index = found[1] + 1

    result = []
    offset = 0
    for line in lines:
        matches = best[offset:offset + len(line.tokens)]
        if len(matches) != len(line.tokens) or len(best) < 2:
            break
        timing = tuple(
            WordTiming(words[first].timing.start_ms, words[last].timing.end_ms,
                       _display_span(line, position, position), min(0.65, score / _SCORE_SCALE),
                       reference_index=position, estimated=True)
            for position, (first, last, score) in enumerate(matches)
        )
        result.append(InferredSpan(matches[0][0], matches[-1][1], 0.60, timing))
        offset += len(line.tokens)
    return result


def _infer_regions(
    lines: list[ReferenceLine], words: list[HeardWord], anchored: dict[int, tuple[int, int]],
) -> dict[int, InferredSpan]:
    """Place missing lyrics against extra observed speech between or adjacent to reliable anchors."""
    inferred: dict[int, InferredSpan] = {}
    ordered = sorted(anchored)
    if not ordered:
        return inferred
    for previous, following in zip(ordered, ordered[1:]):
        if not 1 <= following - previous - 1 <= 24:
            continue
        first, stop = anchored[previous][1] + 1, anchored[following][0]
        missing, observed = lines[previous + 1:following], words[first:stop]
        spans = _repeated_word_spans(missing, observed)
        if not spans:
            spans = [InferredSpan(*span) for span in _partition_reference_gap(missing, observed)]
        for index, span in enumerate(spans, previous + 1):
            inferred[index] = replace(span, first=first + span.first, last=first + span.last)

    # Leading edge: observed speech directly preceding the first anchor with strong textual support.
    first_anchor = ordered[0]
    first_word = anchored[first_anchor][0]
    if 0 < first_anchor <= 12 and first_word > 0:
        observed = words[:first_word]
        if words[first_word].timing.start_ms - observed[-1].timing.end_ms <= 1600:
            missing = lines[:first_anchor]
            spans = [InferredSpan(*span) for span in _partition_reference_gap(missing, observed)]
            if spans and all(span.confidence >= 0.45 for span in spans):
                for index, span in enumerate(spans):
                    inferred[index] = span

    # Trailing edge: observed speech directly following the last anchor with strong textual support.
    last_anchor = ordered[-1]
    after_word = anchored[last_anchor][1] + 1
    if 0 < len(lines) - last_anchor - 1 <= 12 and after_word < len(words):
        observed = words[after_word:]
        if observed[0].timing.start_ms - words[anchored[last_anchor][1]].timing.end_ms <= 1600:
            missing = lines[last_anchor + 1:]
            spans = [InferredSpan(*span) for span in _partition_reference_gap(missing, observed)]
            if spans and all(span.confidence >= 0.45 for span in spans):
                for index, span in enumerate(spans, last_anchor + 1):
                    inferred[index] = replace(span, first=after_word + span.first, last=after_word + span.last)
    return inferred


def _extend_edge(
    words: list[HeardWord], anchor: int, stop: int, step: int, missing: int, neighbor_time: int,
) -> int:
    """Use nearby detected words to cover missing edge wording without crossing real pauses."""
    original = words[anchor]
    edge = anchor
    for index in range(anchor + step, stop, step):
        if not missing:
            break
        observed = words[index]
        timing = observed.timing
        token_count = len(_tokens(timing.text))
        if not 0 < token_count <= missing:
            break
        if step < 0:
            gap = words[edge].timing.start_ms - timing.end_ms
            expansion = original.timing.start_ms - timing.start_ms
            overlaps = timing.start_ms < neighbor_time
        else:
            gap = timing.start_ms - words[edge].timing.end_ms
            expansion = timing.end_ms - original.timing.end_ms
            overlaps = timing.end_ms > neighbor_time
        max_gap = 500 if observed.segment_index == original.segment_index else 320
        if gap > max_gap or expansion > 1500 or overlaps:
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
        if duration < len(tokens):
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
            positions = sorted({position for position, _ in pairs})
            already_placed = any(position in placed for position in positions)
            placed.update(positions)
            complete_word = len(positions) == len(_tokens(timing.text))
            weak_match = weak_match or not complete_word or already_placed or score < 0.90 or (
                timing.confidence is not None and timing.confidence < 0.60
            )
            confidence = min(timing.confidence, score) if timing.confidence is not None else score
            consecutive = positions[-1] - positions[0] + 1 == len(positions)
            timing = replace(
                timing, text=_display_selection(line, positions), confidence=confidence,
                reference_index=positions[0] if consecutive else None,
                estimated=heard_word.timing_estimated or not heard_word.has_word_timing or score < 0.90 or already_placed,
            )
            if (
                (heard_word.has_word_timing or heard_word.timing_estimated) and complete_word and consecutive
            ):
                if highlighted and highlighted[-1].reference_index == timing.reference_index and timing.reference_index is not None:
                    prev_word = highlighted[-1]
                    highlighted[-1] = replace(
                        prev_word,
                        end_ms=max(prev_word.end_ms, timing.end_ms),
                        confidence=min(prev_word.confidence, timing.confidence)
                        if prev_word.confidence is not None and timing.confidence is not None
                        else prev_word.confidence,
                        estimated=True,
                    )
                elif not already_placed:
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
    edge_reviews = {index for index, anchors in line_matches.items()
                    if _has_line_anchor(lines[index], anchors) and _tighten_repeated_edges(heard_words, anchors)}
    anchored = {
        index: (min(anchors), max(anchors)) for index, anchors in line_matches.items()
        if _has_line_anchor(lines[index], anchors)
    }
    matches_for_anchored = {index: line_matches[index] for index in anchored}
    anchored = _extend_regions(lines, heard_words, anchored, matches_for_anchored)
    inferred = _infer_regions(lines, heard_words, anchored)
    regions = _extend_regions(lines, heard_words, anchored | {
        index: (span.first, span.last) for index, span in inferred.items()
    }, matches_for_anchored)
    ambiguous = _ambiguous_lines(lines, heard_keys) | edge_reviews
    placed: dict[int, Cue] = {}
    for index, (first, last) in regions.items():
        span = inferred.get(index)
        cue = _line_cue(
            lines[index], heard_words[first:last + 1], matches_for_anchored.get(index, {}), first, index in ambiguous,
            span.confidence if span is not None else None,
        )
        placed[index] = replace(cue, words=list(span.words)) if span is not None and span.words else cue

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


def unplaced_reference_spans(
    cues: Sequence[Cue], reference: str, audio_duration_ms: int,
) -> list[UnplacedSpan]:
    """Identify contiguous blocks of reference lines missing from cues and their audio bounds."""
    lines = _reference_lines(reference)
    if not lines or audio_duration_ms <= 0:
        return []
    placed: dict[int, Cue] = {}
    cursor = 0
    for cue in sorted(cues, key=lambda item: (item.start_ms, item.end_ms)):
        target = cue.reference_text or cue.text
        for index in range(cursor, len(lines)):
            line = lines[index]
            if line.text == target and (cue.section is None or line.section is None or cue.section == line.section):
                placed[index] = cue
                cursor = index + 1
                break
    if len(placed) == len(lines):
        return []

    # Drop isolated review-only edge anchors that pinch a multi-line gap into
    # an impossibly short sliver while leaving a large unaligned audio region
    # right beside them (e.g., an intro line falsely matched near verse 1).
    ordered_placed = sorted(placed)
    if len(ordered_placed) >= 2:
        first_idx, second_idx = ordered_placed[0], ordered_placed[1]
        missing_after_first = second_idx - first_idx - 1
        first_cue, second_cue = placed[first_idx], placed[second_idx]
        if (
            missing_after_first >= 2
            and first_cue.alignment_status == "review"
            and second_cue.start_ms - first_cue.end_ms < 250 * missing_after_first
            and first_cue.start_ms >= 3_000
        ):
            placed.pop(first_idx)
            ordered_placed.pop(0)
    if len(ordered_placed) >= 2:
        prev_idx, last_idx = ordered_placed[-2], ordered_placed[-1]
        missing_before_last = last_idx - prev_idx - 1
        prev_cue, last_cue = placed[prev_idx], placed[last_idx]
        if (
            missing_before_last >= 2
            and last_cue.alignment_status == "review"
            and last_cue.start_ms - prev_cue.end_ms < 250 * missing_before_last
            and audio_duration_ms - last_cue.end_ms >= 3_000
        ):
            placed.pop(last_idx)

    spans: list[UnplacedSpan] = []
    index = 0
    while index < len(lines):
        if index in placed:
            index += 1
            continue
        start_line = index
        while index < len(lines) and index not in placed:
            index += 1
        end_line = index - 1
        prev_cue = placed.get(start_line - 1)
        next_cue = placed.get(end_line + 1)
        start_ms = prev_cue.end_ms if prev_cue is not None else 0
        end_ms = next_cue.start_ms if next_cue is not None else audio_duration_ms
        if end_ms > start_ms:
            spans.append(UnplacedSpan(
                start_line=start_line,
                end_line=end_line,
                lines=tuple(lines[start_line:end_line + 1]),
                start_ms=start_ms,
                end_ms=end_ms,
                context_before=tuple(line.text for line in lines[max(0, start_line - 2):start_line]),
                context_after=tuple(line.text for line in lines[end_line + 1:min(len(lines), end_line + 3)]),
            ))
    return spans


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
