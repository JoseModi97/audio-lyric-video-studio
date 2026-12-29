"""Keep checked reference-word times bounded by the original audio evidence."""

from pathlib import Path
from types import SimpleNamespace

from lyric_studio import transcription
from lyric_studio.acoustic_alignment import _merge_timings, _recover_opening_repeat, _timings, needs_acoustic_refinement
from lyric_studio.alignment import _tokens
from lyric_studio.project import Cue, WordTiming


def timing_result(words):
    return [dict(word=word, start=start, end=end, probability=probability) for word, start, end, probability in words]


def test_acoustic_time_recovers_missing_word_without_moving_observed_anchors():
    first = WordTiming(1_000, 1_280, "We", 0.95, reference_index=0)
    third = WordTiming(1_570, 1_770, "rise", 0.93, reference_index=2)
    fourth = WordTiming(1_900, 2_100, "again", 0.92, reference_index=3)
    text = "We STILL rise again!"
    cue = Cue(1_000, 2_200, text, words=[first, third, fourth], reference_text=text,
              detected_text="We rise again", alignment_status="review", unmatched_reference=["STILL"])
    result = timing_result([
        ("we", 0.0, 0.24, 0.8), ("still", 0.24, 0.60, 0.08),
        ("rise", 0.60, 0.87, 0.85), ("again", 0.87, 1.10, 0.91),
    ])
    indexed = {0: (first, 1), 2: (third, 3), 3: (fourth, 4)}
    assert needs_acoustic_refinement([cue])
    refined = _merge_timings(cue, indexed, _timings(result, cue, _tokens(text), 2_200))

    assert refined.words == [first, WordTiming(1_280, 1_570, "STILL", 0.08, reference_index=1, estimated=True), third, fourth]
    assert refined.text == cue.text and refined.detected_text == cue.detected_text
    assert refined.alignment_status == "review"


def test_acoustic_alignment_rejects_collapsed_unrelated_and_edge_pinned_data():
    text = "Bright lanterns glow"
    cue = Cue(0, 1_200, text, reference_text=text, alignment_status="review")
    tokens = _tokens(text)
    low = timing_result([("bright", 0.0, 0.3, 0.02), ("lanterns", 0.3, 0.3, 0.9), ("glow", 0.3, 1.2, 0.01)])
    assert _merge_timings(cue, {}, _timings(low, cue, tokens, 1_200)) == cue

    strong = timing_result([("bright", 0.0, 0.3, 0.9), ("lanterns", 0.3, 0.65, 0.8), ("glow", 0.65, 1.2, 0.9)])
    aligned = _merge_timings(cue, {}, _timings(strong, cue, tokens, 1_200))
    assert [(word.reference_index, word.start_ms) for word in aligned.words] == [(1, 300), (2, 650)]
    unrelated = timing_result([("other", 0.0, 0.3, 0.9), ("words", 0.3, 0.65, 0.9), ("entirely", 0.65, 1.2, 0.9)])
    assert _timings(unrelated, cue, tokens, 1_200) == []


def test_short_decode_recovers_distinct_opening_repeats_without_moving_later_words():
    import numpy as np

    text = "Hey! HEY friend?"
    collapsed = WordTiming(0, 520, "HEY", 0.26, reference_index=1)
    following = WordTiming(1_700, 2_200, "friend", 0.93, reference_index=2)
    cue = Cue(0, 2_300, text, words=[collapsed, following], reference_text=text, alignment_status="review")
    indexed = {1: (collapsed, 2), 2: (following, 3)}
    rate = 16_000
    samples = np.ones(rate * 23 // 10, dtype=np.float32) * 0.25
    samples[:3_200] = 0
    first = SimpleNamespace(word=" Hey!", start=0.0, end=0.36, probability=0.27)
    second = SimpleNamespace(word=" Hey!", start=0.54, end=0.85, probability=0.08)

    def transcribe(clip, **options):
        assert len(clip) == len(samples) - 1_600
        assert options["word_timestamps"] and not options["condition_on_previous_text"]
        return [SimpleNamespace(words=[first]), SimpleNamespace(words=[second])], None

    engine = SimpleNamespace(transcribe=transcribe)
    tokens = _tokens(text)
    checked = _recover_opening_repeat(cue, tokens, indexed, samples, rate, engine, "en", None)
    assert checked == {
        0: (WordTiming(100, 460, "Hey", 0.27, reference_index=0), 1),
        1: (WordTiming(640, 950, "HEY", 0.08, reference_index=1), 2),
        2: (following, 3),
    }

    second.start = 0.1
    assert _recover_opening_repeat(cue, tokens, indexed, samples, rate, engine, "en", None) is indexed


def test_cached_refinement_decodes_audio_once_and_retries_with_cpu(tmp_path: Path, monkeypatch):
    source = tmp_path / "example.wav"
    source.write_bytes(b"Acoustic refinement test input")
    model = tmp_path / "base"
    model.mkdir()
    for name in ("config.json", "model.bin", "tokenizer.json", "vocabulary.txt"):
        (model / name).touch()
    text = "Our bright music"
    cue = Cue(200, 1_600, text, reference_text=text, alignment_status="review")
    decode_calls = []
    devices = []
    method_calls = []
    decoded = object()

    def decode(path, _cancelled):
        decode_calls.append(path)
        return decoded

    def open_whisper(path, device):
        assert path == model
        devices.append(device)
        return SimpleNamespace(device=device, find_alignment=object())

    def refine(cues, audio, engine, **options):
        assert cues == [cue] and audio is decoded and options["language"] == "en"
        method_calls.append(engine.device)
        if engine.device == "cuda":
            raise RuntimeError("No CUDA alignment")
        return [cue]

    monkeypatch.setattr(transcription, "_decode_audio", decode)
    monkeypatch.setattr(transcription, "_open_whisper", open_whisper)
    monkeypatch.setattr(transcription, "_read_cache", lambda _path: ([], True))
    monkeypatch.setattr(transcription, "_transcription_devices", lambda *_args: ("cuda", "cpu"))
    monkeypatch.setattr(transcription, "align_reference", lambda _cues, _text: [cue])
    monkeypatch.setattr(transcription, "refine_reference_cues", refine)

    assert transcription.transcribe(source, model_dir=model, language="en", reference=text,
                                    cache_dir=tmp_path / "cache") == [cue]
    assert decode_calls == [source]
    assert devices == method_calls == ["cuda", "cpu"]


def test_vocal_onset_trimming_snaps_stretched_dtw_start_past_silence():
    import numpy as np
    from lyric_studio.acoustic_alignment import _trim_stretched_start, _vocal_rms_profile

    rate = 16_000
    # 10 seconds of silence followed by 1 second of audible alternating signal (high-frequency content).
    silence = np.zeros(10 * rate, dtype=np.float32)
    t = np.arange(rate, dtype=np.float32)
    vocal = (0.15 * np.sin(2.0 * np.pi * 800.0 * t / rate)).astype(np.float32)
    samples = np.concatenate([silence, vocal])
    profile = _vocal_rms_profile(samples, rate, bin_ms=50)

    # DTW stretched start across the 10s silence from 0ms to 10_600ms.
    trimmed = _trim_stretched_start(0, 10_600, "Stunna", 0, profile, bin_ms=50)
    assert 9_950 <= trimmed <= 10_150
