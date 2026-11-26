"""Refine uncertain reference-word times against short local audio windows."""

from collections.abc import Callable, Sequence
from dataclasses import replace
import math
from typing import Any

from .alignment import Token, _tokens
from .project import Cue, WordTiming


_MIN_WINDOW_MS = 240
_MAX_WINDOW_MS = 30_000
_STRONG_PROBABILITY = 0.30


def _indexed_words(cue: Cue, tokens: list[Token]) -> dict[int, tuple[WordTiming, int]] | None:
    indexed = {}
    covered = set()
    keys = [token.key for token in tokens]
    for word in cue.words:
        index = word.reference_index
        word_keys = [token.key for token in _tokens(word.text)]
        if type(index) is not int or index < 0 or not word_keys:
            return None
        end = index + len(word_keys)
        positions = set(range(index, end))
        if keys[index:end] != word_keys or positions & covered:
            return None
        indexed[index] = (word, end)
        covered.update(positions)
    return indexed


def _candidate(cue: Cue) -> tuple[list[Token], dict[int, tuple[WordTiming, int]]] | None:
    if (
        cue.alignment_status != "review" or not cue.reference_text or cue.text != cue.reference_text
        or cue.start_ms < 0
        or not _MIN_WINDOW_MS <= cue.end_ms - cue.start_ms <= _MAX_WINDOW_MS
    ):
        return None
    tokens = _tokens(cue.reference_text)
    if not tokens or (indexed := _indexed_words(cue, tokens)) is None:
        return None
    reliable_count = sum(end - index for index, (word, end) in indexed.items() if not word.estimated)
    return (tokens, indexed) if reliable_count < len(tokens) else None


def needs_acoustic_refinement(cues: Sequence[Cue]) -> bool:
    """Check eligibility before opening the model or decoding cached audio again."""
    return any(_candidate(cue) is not None for cue in cues)


def _timings(
    result: list[dict], cue: Cue, tokens: list[Token], audio_end_ms: int,
) -> list[WordTiming]:
    aligned = []
    keys = []
    for entry in result:
        parts = _tokens(entry["word"])
        if not parts:
            continue
        relative_start = float(entry["start"])
        relative_end = float(entry["end"])
        probability = float(entry["probability"])
        if not all(math.isfinite(value) for value in (relative_start, relative_end, probability)):
            return []
        start = cue.start_ms + round(relative_start * 1000)
        end = min(audio_end_ms, cue.start_ms + round(relative_end * 1000))
        if not cue.start_ms <= start <= end <= cue.end_ms:
            return []
        for offset, part in enumerate(parts):
            keys.append(part.key)
            index = len(aligned)
            if index >= len(tokens):
                return []
            token = tokens[index]
            aligned.append(WordTiming(
                start + (end - start) * offset // len(parts),
                start + (end - start) * (offset + 1) // len(parts),
                cue.text[token.start:token.end],
                min(1.0, max(0.0, probability)),
                reference_index=index,
                estimated=len(parts) > 1,
            ))
    return aligned if keys == [token.key for token in tokens] else []


def _merge_timings(cue: Cue, indexed: dict[int, tuple[WordTiming, int]], proposals: list[WordTiming]) -> Cue:
    if not proposals:
        return cue
    positive = [word.end_ms - word.start_ms >= 20 for word in proposals]
    strong = {
        index for index, word in enumerate(proposals)
        if positive[index] and word.confidence >= _STRONG_PROBABILITY
    }
    # The Whisper alignment path consumes any prompt, even unrelated text.
    # Require evidence distributed across the line before adopting its times.
    if (
        sum(positive) < math.ceil(0.8 * len(proposals))
        or len(strong) < min(len(proposals), max(2, math.ceil(len(proposals) / 3)))
        or (len(proposals) == 1 and proposals[0].confidence < 0.65)
    ):
        return cue

    occupied = set()
    for index, (word, end) in indexed.items():
        if not word.estimated or end > index + 1:
            occupied.update(range(index, end))
    fixed = [
        (index, word, end) for index, (word, end) in sorted(indexed.items())
        if index in occupied
    ]
    previous_end = cue.start_ms
    cursor = 0
    updated = indexed.copy()
    for index, word in enumerate(proposals):
        if index in occupied:
            if index in indexed:
                previous_end = max(previous_end, indexed[index][0].end_ms)
                cursor += 1
            continue
        if not positive[index] or word.start_ms < cue.start_ms + 20:
            continue
        # Support a doubtful word between better-scoring neighbours. Keep the
        # timing marked estimated if the word itself fits the audio poorly.
        if index not in strong and not (
            any(index - offset in strong for offset in (1, 2))
            and any(index + offset in strong for offset in (1, 2))
        ):
            continue
        limit = fixed[cursor][1].start_ms if cursor < len(fixed) else cue.end_ms
        start = max(previous_end, word.start_ms)
        end = min(limit, word.end_ms)
        if start - word.start_ms > 80 or end - start < 20:
            continue
        estimated = word.estimated or index not in strong or start != word.start_ms
        updated[index] = (replace(word, start_ms=start, end_ms=end, estimated=estimated), index + 1)
        previous_end = end
    if updated == indexed:
        return cue
    words = [updated[index][0] for index in sorted(updated)]
    if any(left.start_ms >= right.start_ms for left, right in zip(words, words[1:])):
        return cue
    return replace(cue, words=words)


def refine_reference_cues(
    cues: Sequence[Cue],
    audio: Any,
    engine: Any,
    *,
    language: str | None = None,
    check_cancelled: Callable[[], None] | None = None,
) -> list[Cue]:
    """Recover acoustically supported word times while keeping observed anchors."""
    if not hasattr(engine, "find_alignment"):
        return list(cues)
    from faster_whisper.audio import pad_or_trim
    from faster_whisper.tokenizer import Tokenizer

    extractor = engine.feature_extractor
    rate = extractor.sampling_rate
    tokenizer = None
    output = []
    for cue in cues:
        if check_cancelled is not None:
            check_cancelled()
        candidate = _candidate(cue)
        if candidate is None:
            output.append(cue)
            continue
        tokens, indexed = candidate
        first = cue.start_ms * rate // 1000
        last = min(cue.end_ms * rate // 1000, len(audio))
        samples = audio[first:last]
        if len(samples) < rate * _MIN_WINDOW_MS // 1000 or float(abs(samples).max()) < 0.0001:
            output.append(cue)
            continue
        if tokenizer is None:
            multilingual = engine.model.is_multilingual
            if multilingual and language is None:
                language = engine.detect_language(audio=samples)[0]
            tokenizer = Tokenizer(engine.hf_tokenizer, multilingual, task="transcribe", language=language)
        # Case in the authored reference is kept in the marker text. Lowercase
        # in the decoder avoids making it guess phrase emphasis as part of sound.
        text_tokens = tokenizer.encode(" " + cue.reference_text.lower())
        if not text_tokens or len(text_tokens) + len(tokenizer.sot_sequence) + 2 > engine.max_length:
            output.append(cue)
            continue
        mel = extractor(samples, padding=0)
        frames = mel.shape[-1]
        if frames < 24 or frames > extractor.nb_max_frames:
            output.append(cue)
            continue
        features = engine.encode(pad_or_trim(mel, extractor.nb_max_frames))
        alignments = engine.find_alignment(tokenizer, [text_tokens], features, frames)
        audio_end_ms = min(cue.end_ms, last * 1000 // rate)
        estimates = _timings(alignments[0], cue, tokens, audio_end_ms) if alignments else []
        output.append(_merge_timings(cue, indexed, estimates))
    return output
