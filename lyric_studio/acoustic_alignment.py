"""Refine uncertain reference-word times against short local audio windows."""

from collections.abc import Callable, Sequence
from dataclasses import replace
import math
from typing import Any

from .alignment import ReferenceLine, Token, UnplacedSpan, _opening_repeat_needs_review, _tokens, unplaced_reference_spans
from .project import Cue, WordTiming


_MIN_WINDOW_MS = 240
_MAX_WINDOW_MS = 30_000
_MAX_RECOVERY_WINDOW_MS = 28_000
_STRONG_PROBABILITY = 0.30
_MIN_RECOVERED_MEAN_PROB = 0.28
_MIN_RECOVERED_PEAK_PROB = 0.40
_MIN_RECOVERED_SINGLE_PROB = 0.35
_MIN_RECOVERED_RMS = 0.012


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


def _opening_sample_offset(samples: Any, rate: int) -> int:
    """Keep a little context when the recording begins with near silence."""
    block = max(1, rate // 50)
    threshold = max(0.0001, float(abs(samples[:rate // 2]).max()) * 0.025)
    for offset in range(0, min(len(samples), rate * 3 // 10), block):
        if float(abs(samples[offset:offset + block]).max()) >= threshold:
            return max(0, offset - 5 * block)
    return 0


def _recover_opening_repeat(
    cue: Cue, tokens: list[Token], indexed: dict[int, tuple[WordTiming, int]],
    samples: Any, rate: int, engine: Any, language: str | None,
    check_cancelled: Callable[[], None] | None,
) -> dict[int, tuple[WordTiming, int]]:
    if not indexed or not hasattr(engine, "transcribe"):
        return indexed
    index = min(indexed)
    disputed, end = indexed[index]
    keys = [token.key for token in tokens]
    if end != index + 1 or not _opening_repeat_needs_review(cue, keys, disputed, index):
        return indexed

    # A separate short decode can distinguish words that the full-track
    # transcript merged. Use ordinary recognition rather than prompting repeats.
    samples = samples[:6 * rate]
    clip_end = cue.start_ms + len(samples) * 1000 // rate
    following = min((word.start_ms for position, (word, _) in indexed.items() if position > index),
                    default=cue.end_ms)
    following = min(following, clip_end)
    if following - cue.start_ms < (index + 1) * 100:
        return indexed
    offset = _opening_sample_offset(samples, rate)
    if check_cancelled is not None:
        check_cancelled()
    try:
        segments, _ = engine.transcribe(
            samples[offset:], language=language, task="transcribe", word_timestamps=True,
            beam_size=5, best_of=5, vad_filter=False, condition_on_previous_text=False,
        )
        heard = [word for segment in segments for word in (segment.words or [])][:index + 1]
    except (OSError, RuntimeError, ValueError):
        heard = []
    if check_cancelled is not None:
        check_cancelled()
    if len(heard) != index + 1:
        return indexed

    origin = cue.start_ms + offset * 1000 // rate
    proposals = []
    for position, word in enumerate(heard):
        parts = _tokens(word.word)
        if len(parts) != 1 or parts[0].key != keys[position]:
            return indexed
        if not all(math.isfinite(value) for value in (word.start, word.end, word.probability)):
            return indexed
        start = origin + round(word.start * 1000)
        end = origin + round(word.end * 1000)
        if not cue.start_ms <= start < end <= following or end - start < 60 or not 0.05 <= word.probability <= 1:
            return indexed
        if proposals and (start - proposals[-1].start_ms < 100 or start < proposals[-1].end_ms):
            return indexed
        token = tokens[position]
        proposals.append(WordTiming(
            start, end, cue.text[token.start:token.end], float(word.probability),
            reference_index=position,
        ))

    if abs(proposals[0].start_ms - disputed.start_ms) > 300 or max(word.confidence for word in proposals) < 0.20:
        return indexed
    return indexed | {position: (word, position + 1) for position, word in enumerate(proposals)}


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
    for cue_index, cue in enumerate(cues):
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
        if cue_index == 0:
            recovered = _recover_opening_repeat(cue, tokens, indexed, samples, rate, engine, language, check_cancelled)
            if recovered is not indexed:
                indexed = recovered
                cue = replace(cue, words=[word for _, (word, _) in sorted(indexed.items())])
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


def _vocal_rms_profile(samples: Any, rate: int, bin_ms: int = 50) -> list[float]:
    """Compute a lightweight vocal-band RMS profile (via first-order high-pass) in bin_ms steps."""
    import numpy as np

    step = max(1, rate * bin_ms // 1000)
    if len(samples) < step:
        return [float(np.sqrt(np.mean(np.square(samples))))] if len(samples) else []
    # Simple pre-emphasis attenuates low-frequency sub-bass/kick while preserving vocals.
    emphasized = np.empty_like(samples, dtype=np.float32)
    emphasized[0] = samples[0]
    emphasized[1:] = samples[1:] - 0.92 * samples[:-1]
    count = len(emphasized) // step
    frames = emphasized[:count * step].reshape(count, step)
    return [float(value) for value in np.sqrt(np.mean(frames * frames, axis=1))]


def _trim_stretched_start(
    start_ms: int, end_ms: int, word_text: str, win_start_ms: int, profile: list[float], bin_ms: int = 50,
) -> int:
    """Snap an over-stretched leading word start forward across silence/instrumental gaps."""
    max_natural_ms = max(850, 145 * max(1, len(word_text)))
    if end_ms - start_ms <= max_natural_ms or not profile:
        return start_ms
    end_bin = min(len(profile) - 1, max(0, (end_ms - win_start_ms) // bin_ms))
    start_bin = min(end_bin, max(0, (start_ms - win_start_ms) // bin_ms))
    # Reference vocal peak near the word's ending where DTW anchored the sound.
    peak_lo = max(start_bin, end_bin - max(4, 300 // bin_ms))
    local_peak = max(profile[peak_lo:end_bin + 1], default=0.0)
    if local_peak < _MIN_RECOVERED_RMS:
        return max(start_ms, end_ms - max_natural_ms)
    threshold = local_peak * 0.25
    min_bin = max(start_bin, end_bin - max_natural_ms // bin_ms)
    # Walk backwards from the peak until we hit a quiet dip or the natural word duration cap.
    onset_bin = end_bin
    for idx in range(end_bin, min_bin - 1, -1):
        if profile[idx] < threshold:
            onset_bin = min(end_bin, idx + 1)
            break
        onset_bin = idx
    return max(start_ms, min(end_ms - 60, win_start_ms + onset_bin * bin_ms))


def _align_span_lines(
    span: UnplacedSpan,
    audio: Any,
    engine: Any,
    tokenizer: Any,
    rate: int,
    *,
    win_start_ms: int,
    win_end_ms: int,
) -> list[Cue]:
    """Run Whisper DTW forced alignment for span.lines inside [win_start_ms, win_end_ms]."""
    from faster_whisper.audio import pad_or_trim

    first_sample = max(0, win_start_ms * rate // 1000)
    last_sample = min(len(audio), win_end_ms * rate // 1000)
    samples = audio[first_sample:last_sample]
    if len(samples) < rate * _MIN_WINDOW_MS // 1000 or float(abs(samples).max()) < 0.0001:
        return []

    extractor = engine.feature_extractor
    mel = extractor(samples, padding=0)
    frames = mel.shape[-1]
    if frames < 24 or frames > extractor.nb_max_frames:
        return []

    line_tokens: list[tuple[ReferenceLine, list[Token]]] = [(line, _tokens(line.text)) for line in span.lines]
    prompt_text = " ".join(
        line.text if line.text.endswith((".", "!", "?")) else line.text + "."
        for line in span.lines
    )
    text_tokens = tokenizer.encode(" " + prompt_text)
    if not text_tokens or len(text_tokens) + len(tokenizer.sot_sequence) + 2 > engine.max_length:
        return []

    features = engine.encode(pad_or_trim(mel, extractor.nb_max_frames))
    alignments = engine.find_alignment(tokenizer, [text_tokens], features, frames)
    if not alignments or not alignments[0]:
        return []

    # Flatten returned aligned words into token-level timing tuples.
    aligned_tokens: list[tuple[str, int, int, float]] = []
    audio_end_ms = min(win_end_ms, last_sample * 1000 // rate)
    for entry in alignments[0]:
        parts = _tokens(entry["word"])
        if not parts:
            continue
        rel_start = float(entry["start"])
        rel_end = float(entry["end"])
        prob = float(entry["probability"])
        if not all(math.isfinite(val) for val in (rel_start, rel_end, prob)):
            return []
        w_start = max(win_start_ms, win_start_ms + round(rel_start * 1000))
        w_end = min(audio_end_ms, win_start_ms + round(rel_end * 1000))
        if w_end < w_start:
            return []
        prob = min(1.0, max(0.0, prob))
        for offset, part in enumerate(parts):
            p_start = w_start + (w_end - w_start) * offset // len(parts)
            p_end = w_start + (w_end - w_start) * (offset + 1) // len(parts)
            aligned_tokens.append((part.key, p_start, p_end, prob))

    expected_keys = [token.key for _, toks in line_tokens for token in toks]
    if [item[0] for item in aligned_tokens] != expected_keys:
        return []

    profile = _vocal_rms_profile(samples, rate, bin_ms=50)
    recovered: list[Cue] = []
    cursor = 0
    prev_end_ms = win_start_ms
    for line, toks in line_tokens:
        chunk = aligned_tokens[cursor:cursor + len(toks)]
        cursor += len(toks)
        if not chunk:
            continue
        probs = [item[3] for item in chunk]
        mean_prob = sum(probs) / len(probs)
        peak_prob = max(probs)
        # Multi-subword vocalizations/ad-libs (e.g. "Aiyaiyaiya") naturally carry lower
        # BPE token probabilities than dictionary words; accept them when strongly audible.
        if len(chunk) == 1:
            single_start = max(prev_end_ms, _trim_stretched_start(chunk[0][1], chunk[0][2], line.text[toks[0].start:toks[0].end], win_start_ms, profile))
            single_end = max(single_start + 40, min(audio_end_ms, chunk[0][2]))
            sb0 = max(0, (single_start - win_start_ms) // 50)
            sb1 = min(len(profile), max(sb0 + 1, (single_end - win_start_ms + 49) // 50))
            single_rms = max(profile[sb0:sb1], default=0.0) if profile else 0.0
            min_single = 0.16 if (single_rms >= 0.035 and single_end - single_start >= 140) else _MIN_RECOVERED_SINGLE_PROB
            if peak_prob < min_single:
                continue
        elif mean_prob < _MIN_RECOVERED_MEAN_PROB or peak_prob < _MIN_RECOVERED_PEAK_PROB:
            continue

        word_timings: list[WordTiming] = []
        collapsed = False
        for idx, ((key, w_start, w_end, prob), tok) in enumerate(zip(chunk, toks)):
            raw_dur = w_end - w_start
            # Long words collapsed onto a tiny DTW edge (e.g. 40ms for a 13-char word)
            # are classic signs of forced alignment over an instrumental tail.
            if len(key) >= 6 and raw_dur < 100:
                collapsed = True
                break
            word_str = line.text[tok.start:tok.end]
            if idx == 0:
                w_start = max(prev_end_ms, _trim_stretched_start(w_start, w_end, word_str, win_start_ms, profile))
            else:
                w_start = max(word_timings[-1].end_ms, w_start)
            w_end = max(w_start + 40, min(audio_end_ms, w_end))
            word_timings.append(WordTiming(
                start_ms=w_start,
                end_ms=w_end,
                text=word_str,
                confidence=round(prob, 3),
                reference_index=idx,
                estimated=True,
            ))
        if collapsed or not word_timings:
            continue

        line_start = word_timings[0].start_ms
        line_end = max(line_start + 80, word_timings[-1].end_ms)
        if line_end > audio_end_ms:
            line_end = audio_end_ms
        if line_end <= line_start:
            continue
        # Require real acoustic energy inside the recovered line span.
        b0 = max(0, (line_start - win_start_ms) // 50)
        b1 = min(len(profile), max(b0 + 1, (line_end - win_start_ms + 49) // 50))
        if profile and max(profile[b0:b1], default=0.0) < _MIN_RECOVERED_RMS:
            continue

        prev_end_ms = line_end
        recovered.append(Cue(
            start_ms=line_start,
            end_ms=line_end,
            text=line.text,
            words=word_timings,
            confidence=round(mean_prob, 3),
            detected_text="",
            reference_text=line.text,
            alignment_status="review",
            section=line.section,
        ))
    return recovered


def recover_unplaced_reference_lines(
    cues: Sequence[Cue],
    reference: str,
    audio: Any,
    engine: Any,
    *,
    language: str | None = None,
    check_cancelled: Callable[[], None] | None = None,
) -> list[Cue]:
    """Recover unplaced leading, internal, or trailing reference lines via Whisper forced alignment."""
    if not reference.strip() or not hasattr(engine, "find_alignment") or not hasattr(audio, "__len__"):
        return list(cues)
    from faster_whisper.tokenizer import Tokenizer

    extractor = engine.feature_extractor
    rate = extractor.sampling_rate
    audio_duration_ms = len(audio) * 1000 // rate
    spans = unplaced_reference_spans(cues, reference, audio_duration_ms)
    if not spans:
        return list(cues)

    multilingual = engine.model.is_multilingual
    if multilingual and language is None:
        sample_end = min(len(audio), 30 * rate)
        language = engine.detect_language(audio=audio[:sample_end])[0]
    tokenizer = Tokenizer(engine.hf_tokenizer, multilingual, task="transcribe", language=language)

    recovered_all: list[Cue] = []
    recovered_texts: set[str] = set()
    sorted_cues = sorted(cues, key=lambda item: (item.start_ms, item.end_ms))
    for span in spans:
        if check_cancelled is not None:
            check_cancelled()
        effective_end_ms = span.end_ms
        # If the cue immediately after an unplaced span starts with low-confidence
        # leading words (e.g. an ad-lib absorbed into the start of the next line),
        # allow DTW to inspect up to that cue's first confident word.
        next_cue = next((item for item in sorted_cues if item.start_ms == span.end_ms), None)
        if next_cue is not None and next_cue.alignment_status == "review" and next_cue.words:
            first_confident = next(
                (word.start_ms for word in next_cue.words if word.confidence is not None and word.confidence >= 0.45),
                None,
            )
            if first_confident is not None and first_confident > effective_end_ms:
                effective_end_ms = min(next_cue.end_ms - 120, first_confident)
        duration = effective_end_ms - span.start_ms
        if duration < _MIN_WINDOW_MS:
            continue
        # Bound each forced-alignment window to <= 28s so it fits inside Whisper's 30s frame limit.
        if duration <= _MAX_RECOVERY_WINDOW_MS:
            win_start, win_end = span.start_ms, effective_end_ms
        elif span.start_line == 0:
            # Leading lines precede the first anchor; align the window right before the anchor.
            win_start, win_end = max(0, effective_end_ms - _MAX_RECOVERY_WINDOW_MS), effective_end_ms
        else:
            # Internal or trailing lines follow the previous anchor; align the window right after it.
            win_start, win_end = span.start_ms, min(effective_end_ms, span.start_ms + _MAX_RECOVERY_WINDOW_MS)

        found = _align_span_lines(
            span, audio, engine, tokenizer, rate, win_start_ms=win_start, win_end_ms=win_end,
        )
        if found:
            recovered_all.extend(found)
            recovered_texts.update(item.text for item in found)

    if not recovered_all:
        return list(cues)

    # Clear recovered line texts from unmatched_reference on existing cues.
    cleaned: list[Cue] = []
    for cue in cues:
        if cue.unmatched_reference:
            remaining = [entry for entry in cue.unmatched_reference if entry not in recovered_texts]
            if len(remaining) != len(cue.unmatched_reference):
                cue = replace(cue, unmatched_reference=remaining)
        cleaned.append(cue)

    merged = sorted([*cleaned, *recovered_all], key=lambda item: (item.start_ms, item.end_ms))
    # Guarantee strictly non-overlapping cue intervals (trimming shifted leading words if needed).
    fixed: list[Cue] = []
    for cue in merged:
        if fixed and cue.start_ms < fixed[-1].end_ms:
            clamped_start = fixed[-1].end_ms
            if cue.end_ms > clamped_start:
                trimmed_words = [
                    replace(word, start_ms=max(clamped_start, word.start_ms))
                    for word in cue.words
                    if word.end_ms > clamped_start
                ]
                cue = replace(cue, start_ms=clamped_start, words=trimmed_words)
            else:
                continue
        fixed.append(cue)
    return fixed
