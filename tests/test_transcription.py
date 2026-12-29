import struct
import subprocess
import sys
import tempfile
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest

from lyric_studio.alignment import HeardWord, _tighten_repeated_edges, align_reference
from lyric_studio.project import Cue, WordTiming
from lyric_studio import transcription
from lyric_studio.transcription import ModelUnavailableError, TranscriptionCancelled, transcribe


def heard(start: int, *words: str) -> Cue:
    timings = [
        WordTiming(start + index * 350, start + index * 350 + 250, word, 0.97)
        for index, word in enumerate(words)
    ]
    text = " ".join(words)
    return Cue(start, timings[-1].end_ms, text, words=timings, detected_text=text)


def test_reference_correction_uses_only_supplied_lyrics_at_audio_timings():
    opening = heard(800, "Meet", "me", "at", "nite")
    adlib = heard(4400, "Hey!")
    result = align_reference([opening, adlib], "[Verse]\nMeet me at night!\nAn absent stanza remains untimed")

    assert [cue.text for cue in result] == ["Meet me at night!"]
    assert [(cue.start_ms, cue.end_ms) for cue in result] == [(opening.start_ms, opening.end_ms)]
    assert result[0].section == "Verse"
    assert result[0].detected_text == "Meet me at nite"
    assert result[0].reference_text == "Meet me at night!"
    assert result[0].unmatched_reference == ["An absent stanza remains untimed"]
    assert result[0].alignment_status == "review"
    assert result[0].words[-1].confidence == pytest.approx(0.8)


def test_repeated_hooks_align_to_separate_audio_occurrences():
    first = heard(2300, "Sing", "my", "song")
    second = heard(8720, "Sing", "my", "song")
    result = align_reference([first, second], "[Chorus 1]\nSing my song\n[Chorus 2]\nSing my song")

    assert [(cue.section, cue.start_ms, cue.alignment_status) for cue in result] == [
        ("Chorus 1", 2300, "matched"),
        ("Chorus 2", 8720, "matched"),
    ]
    extra_hook = align_reference([first, second], "Sing my song")
    assert len(extra_hook) == 1
    assert any(cue.alignment_status == "review" for cue in extra_hook)


def test_mixed_script_reference_preserves_original_spelling():
    result = align_reference(
        [heard(250, "你好", "cafe"), heard(2800, "नमस्ते")],
        "你好，café!\nनमस्ते",
    )

    assert [cue.text for cue in result] == ["你好，café!", "नमस्ते"]
    assert [cue.start_ms for cue in result] == [250, 2800]
    assert all(cue.alignment_status == "matched" for cue in result)
    assert align_reference([], "Never invent timings") == []


def test_a_single_timed_word_can_span_two_supplied_lyric_lines():
    source = heard(500, "Ni moto, SANA!")
    first, second = align_reference([source], "[Hook]\nNi moto!\nSána.")

    assert [(cue.text, cue.section, cue.alignment_status) for cue in (first, second)] == [
        ("Ni moto!", "Hook", "review"), ("Sána.", "Hook", "review"),
    ]
    assert [(cue.start_ms, cue.end_ms) for cue in (first, second)] == [(500, 666), (666, 750)]
    assert [cue.detected_text for cue in (first, second)] == ["Ni moto,", "SANA!"]
    assert not first.unmatched_reference and not second.unmatched_reference


def test_line_wrapping_in_an_unspaced_timing_entry_keeps_each_reference_word():
    source = heard(100, "你好世界")
    result = align_reference([source], "你好，\n世界！")

    assert [(cue.text, cue.start_ms, cue.end_ms) for cue in result] == [
        ("你好，", 100, 225), ("世界！", 225, 350),
    ]
    assert all(cue.alignment_status == "review" for cue in result)


def test_detected_adlib_does_not_split_or_change_the_reference_line():
    result = align_reference([heard(100, "Look", "up", "yeah", "at", "stars")], "Look up at stars")

    assert [cue.text for cue in result] == ["Look up at stars"]
    assert result[0].reference_text == "Look up at stars"
    assert result[0].detected_text == "Look up yeah at stars"
    assert result[0].alignment_status == "review"


def test_anchored_line_uses_unmatched_authored_word_and_exact_punctuation():
    source = heard(1200, "meet", "me", "after", "the", "cafe")
    official = "“Meet me by the Café!”"

    cue, = align_reference([source], official)

    assert cue.text == cue.reference_text == official
    assert cue.detected_text == "meet me after the cafe"
    assert cue.unmatched_reference == ["by"]
    assert cue.alignment_status == "review"
    assert [(word.start_ms, word.end_ms) for word in cue.words] == [
        (word.start_ms, word.end_ms) for index, word in enumerate(source.words) if index != 2
    ]


def test_misheard_edge_words_extend_to_neighboring_detected_times_for_review():
    source = heard(500, "Early", "quiet", "voices", "hold", "late")
    next_line = heard(4300, "First", "light")
    result = align_reference([source, next_line], "Soft quiet voices hold deep.\nFirst light.")

    assert [cue.text for cue in result] == ["Soft quiet voices hold deep.", "First light."]
    first = result[0]
    assert (first.start_ms, first.end_ms) == (source.start_ms, source.end_ms)
    assert first.detected_text == source.detected_text
    assert [word.text for word in first.words] == ["quiet", "voices", "hold"]
    assert first.alignment_status == "review"
    assert first.end_ms < result[1].start_ms


def test_bracketed_reference_line_uses_a_distinct_detected_segment_for_review():
    source = [heard(800, "Morning", "comes"), heard(3300, "wake", "it", "fire"), heard(6500, "Final", "refrain")]
    result = align_reference(source, "Morning comes!\nTake this higher.\nFinal refrain.")

    assert [cue.text for cue in result] == ["Morning comes!", "Take this higher.", "Final refrain."]
    assert [(cue.start_ms, cue.end_ms) for cue in result] == [(cue.start_ms, cue.end_ms) for cue in source]
    assert result[1].alignment_status == "review"
    assert result[1].words == []


def test_unrelated_detected_text_does_not_become_final_in_reference_mode():
    source = [heard(800, "Hello", "world")]
    assert align_reference(source, "Bright sunshine") == []
    assert align_reference(source, "[Verse]") == []
    assert align_reference(source, " \t ") == source


def test_segment_timestamps_are_used_when_word_timestamps_are_unavailable():
    source = Cue(1800, 4000, "Hello world", confidence=0.99, detected_text="Hello world")
    cue, = align_reference([source], "Hello, WORLD!")

    assert (cue.start_ms, cue.end_ms, cue.text) == (1800, 4000, "Hello, WORLD!")
    assert cue.detected_text == source.detected_text
    assert cue.words == []


def test_segment_only_evidence_keeps_reference_lines_in_order():
    source = Cue(800, 2200, "After rain light rises")
    result = align_reference([source], "INTRO\nAfter rain.\nLight rises!")
    assert [(cue.text, cue.section, cue.start_ms, cue.end_ms) for cue in result] == [
        ("After rain.", "INTRO", 800, 1500), ("Light rises!", "INTRO", 1500, 2200),
    ]
    assert all(word.estimated for cue in result for word in cue.words)
    assert [[word.reference_index for word in cue.words] for cue in result] == [[0, 1], [0, 1]]


def test_repeated_edge_uses_same_word_next_to_rest_of_lyric():
    observed = [HeardWord(WordTiming(start, start + 180, text), 0, True) for start, text in (
        (100, "sing"), (3500, "sing"), (3720, "my"), (3950, "song"),
    )]
    matches = {0: [(0, 100)], 2: [(1, 100)], 3: [(2, 100)]}
    assert _tighten_repeated_edges(observed, matches)
    assert matches == {1: [(0, 100)], 2: [(1, 100)], 3: [(2, 100)]}


def test_split_repetitions_recover_only_observed_lyric_lines():
    raw = [heard(900, "Morning", "comes", "nai", "ro", "nai", "roi",
                 "nai", "ro", "nai", "roi", "Final", "refrain")]
    lyrics = "Morning comes\nNayo nayo\nNayo nayo\nNayo nayo\nFinal refrain"
    result = align_reference(raw, lyrics)
    assert [cue.text for cue in result] == ["Morning comes", "Nayo nayo", "Nayo nayo", "Final refrain"]
    assert [word.start_ms for cue in result[1:3] for word in cue.words] == [1600, 2300, 3000, 3700]
    assert all(word.estimated for cue in result[1:3] for word in cue.words)
    assert any("Nayo nayo" in cue.unmatched_reference for cue in result)


def test_checkpoint_resumes_and_complete_cache_reuses_audio_evidence(tmp_path, monkeypatch):
    source = tmp_path / "example.wav"
    source.write_bytes(b"Transcription test input")
    model = tmp_path / "models" / "base"
    model.mkdir(parents=True)
    for name in ("config.json", "model.bin", "tokenizer.json", "vocabulary.txt"):
        (model / name).touch()
    cache = tmp_path / "cache"
    config = {
        "media": source,
        "model_dir": model.parent,
        "device": "cpu",
        "language": "en",
        "cache_dir": cache,
    }
    clips = []
    stopping = False
    decoded = object()

    def decode(path, _cancelled):
        assert path == source
        return decoded

    monkeypatch.setattr(transcription, "_decode_audio", decode)

    def segment(start, word):
        return SimpleNamespace(
            start=start,
            end=start + 0.5,
            text=word,
            words=[SimpleNamespace(start=start, end=start + 0.5, word=word, probability=0.99)],
            avg_logprob=-0.1,
        )

    class FakeWhisper:
        def __init__(self, path: str, **options):
            assert Path(path) == model
            assert options["local_files_only"] is True

        def transcribe(self, audio, **options):
            assert audio is decoded
            clip = options["clip_timestamps"]
            clips.append(clip)
            segments = [segment(0.2, "Hello"), segment(1.5, "world")]
            if clip != "0":
                segments = segments[1:]
            return iter(segments), SimpleNamespace(language="en", duration=2)

    def stop_on_first_segment(progress):
        nonlocal stopping
        if progress["phase"] == "transcribing":
            stopping = True

    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=FakeWhisper))
    with pytest.raises(TranscriptionCancelled):
        transcribe(**config, progress=stop_on_first_segment, cancelled=lambda: stopping)
    assert list(cache.glob("*.partial.json"))

    resumed = transcribe(**config)
    assert clips == ["0", [0.7]]
    assert [cue.text for cue in resumed] == ["Hello", "world"]
    assert not list(cache.glob("*.partial.json"))
    assert transcribe(**config, reference="Hello world!")[0].text == "Hello world!"
    assert len(clips) == 2


def test_missing_model_requires_local_files(tmp_path):
    source = tmp_path / "empty.wav"
    source.touch()

    with pytest.raises(ModelUnavailableError, match="local Whisper"):
        transcribe(source, model_dir=tmp_path)


def test_cancellation_stops_local_decoder(tmp_path, monkeypatch):
    class Decoder:
        waiting = False
        stopped = False

        def __enter__(self):
            return self

        def __exit__(self, *_):
            assert self.stopped

        def communicate(self, timeout=None):
            if self.stopped:
                return b"", None
            self.waiting = True
            raise subprocess.TimeoutExpired("ffmpeg", timeout)

        def poll(self):
            return None

        def kill(self):
            self.stopped = True

    decoder = Decoder()
    monkeypatch.setattr(transcription, "media_tool", lambda _: "ffmpeg")
    monkeypatch.setattr(subprocess, "Popen", lambda *_args, **_kwargs: decoder)
    with pytest.raises(TranscriptionCancelled):
        transcription._decode_audio(tmp_path / "long.wav", lambda: decoder.waiting)
    assert decoder.stopped


@pytest.mark.parametrize("reference, official, adlib", [
    ("", "Go now", "Yeah"),
    ("GO NOW! [Ad-lib: YEAH!]", "GO NOW!", "YEAH!"),
])
def test_transcription_returns_official_and_optional_adlibs_separately(tmp_path, monkeypatch, reference, official, adlib):
    source = tmp_path / "song.wav"
    source.touch()
    mixed = SimpleNamespace(
        start=1.0, end=1.8, text="Go now", avg_logprob=-0.1,
        words=[SimpleNamespace(start=1.0, end=1.35, word="Go", probability=0.99),
               SimpleNamespace(start=1.4, end=1.8, word=" now", probability=0.99)],
    )
    main_engine = SimpleNamespace(transcribe=lambda *_args, **_options: (
        iter([mixed]), SimpleNamespace(language="en", duration=2),
    ))
    secondary = [heard(1020, "Yeah")]
    side_checks = []

    def stereo_side(*_args, **options):
        assert options["engine"] is main_engine
        side_checks.append(True)
        return secondary

    monkeypatch.setattr(transcription, "_resolve_model", lambda *_args: tmp_path)
    monkeypatch.setattr(transcription, "_decode_audio", lambda *_args: object())
    monkeypatch.setattr(transcription, "_open_whisper", lambda *_args: main_engine)
    monkeypatch.setattr(transcription, "_stereo_side_cues", stereo_side)
    cues = transcribe(source, device="cpu", reference=reference)
    assert not side_checks

    adlibs = [heard(10, "Previous ad-lib")]
    result = transcribe(source, device="cpu", reference=reference, adlibs_out=adlibs)
    assert side_checks == [True]
    assert [(cue.start_ms, cue.end_ms, cue.text) for cue in result] == [(1000, 1800, official)]
    assert [(cue.start_ms, cue.end_ms, cue.text) for cue in adlibs] == [(1020, 1270, adlib)]
    assert [(cue.start_ms, cue.end_ms, cue.text) for cue in cues] == [(1000, 1800, official)]


@pytest.mark.parametrize("samples, expected_side", [((1000,), None), ((1000, 1000), None), ((6000, 2000), 2000 / 32768)])
def test_side_decode_requires_audible_channel_difference(tmp_path, samples, expected_side):
    pytest.importorskip("numpy")
    try:
        transcription.media_tool("ffmpeg")
        transcription.media_tool("ffprobe")
    except FileNotFoundError:
        pytest.skip("FFmpeg and FFprobe are required for the stereo side decode")

    source = tmp_path / "stereo candidate.wav"
    with wave.open(str(source), "wb") as destination:
        destination.setparams((len(samples), 2, 16000, 0, "NONE", "not compressed"))
        silence = bytes(1600 * 2 * len(samples))
        destination.writeframes(silence + struct.pack("<" + "h" * len(samples), *samples) * 4000)
    with tempfile.TemporaryFile() as pcm:
        transcription._decode_stereo_side(source, pcm, None)
        count = pcm.seek(0, 2) // 4
        window = transcription._audible_side_window(pcm, 0, count)
    if expected_side is None:
        assert window is None
    else:
        start, audio = window
        assert start == 640
        assert len(audio) == 4960
        assert audio[960] == pytest.approx(expected_side)


def test_stereo_recognition_uses_one_copy_of_words_across_windows_and_its_own_cache(tmp_path, monkeypatch):
    pytest.importorskip("numpy")
    monkeypatch.setattr(transcription, "_SIDE_CHUNK_SAMPLES", 32000)
    monkeypatch.setattr(transcription, "_SIDE_CONTEXT_SAMPLES", 3200)
    calls = []

    def decode(_media, pcm, _cancelled):
        calls.append("decode")
        pcm.write(struct.pack("<f", 0.02) * 64000)

    def recognize(audio, **options):
        assert options["condition_on_previous_text"] is False
        calls.append(len(audio))
        base = 0 if len(calls) == 2 else 1.8
        words = [SimpleNamespace(start=start - base, end=end - base, word=word, probability=0.95)
                 for start, end, word in [(1.88, 1.97, "Yeah"), (1.98, 2.18, " oh")]]
        return iter([SimpleNamespace(start=words[0].start, end=words[-1].end, text="Yeah oh", words=words)]), None

    monkeypatch.setattr(transcription, "_decode_stereo_side", decode)
    engine = SimpleNamespace(transcribe=recognize)
    primary_cache = tmp_path / "whisper-test.json"
    source = tmp_path / "sample.wav"
    source.touch()
    for _ in range(2):
        cues = transcription._stereo_side_cues(source, tmp_path, primary_cache, language="en", engine=engine,
                                                engine_device="cpu", source_status=source.stat(), progress=None,
                                                cancelled=None)
        assert [(cue.start_ms, cue.end_ms, cue.text) for cue in cues] == [(1880, 1970, "Yeah"), (1980, 2180, "oh")]
    assert calls == ["decode", 35200, 35200]
    assert list(tmp_path.glob("adlib-side-*.json"))
    assert not primary_cache.exists()


def test_compound_splits_and_homoglyphs_align_without_swallowing_extra_words():
    from lyric_studio.alignment import unplaced_reference_spans

    # Whisper splits "natetetemesha" into two tokens and merges "kama kawa" into one,
    # followed by an unrelated trailing word ("I'm") from an outro.
    raw = [
        heard(1000, "Na", "niko", "on", "kamaka", "kamakawa"),
        heard(4000, "Na", "ninatetetemesha", "natete", "mesha"),
        heard(7000, "Natetetemesha", "natetetemesha", "I'm"),
    ]
    # Note: Cyrillic 'е' (U+0435) mixed inside the first "natetetemеsha".
    lyrics = (
        "Na niko on kama ka kama kawa\n"
        "Na ninatetetem\u0435sha natetetem\u0435sha\n"
        "Natetetemesha, natetetemesha"
    )
    result = align_reference(raw, lyrics)
    assert [cue.text for cue in result] == [
        "Na niko on kama ka kama kawa",
        "Na ninatetetem\u0435sha natetetem\u0435sha",
        "Natetetemesha, natetetemesha",
    ]
    # The unrelated trailing "I'm" must not be swallowed into the final cue.
    assert "I'm" not in result[-1].detected_text
    assert result[-1].end_ms == raw[-1].words[1].end_ms
    assert unplaced_reference_spans(result, lyrics, 10_000) == []


def test_pinched_leading_edge_anchor_is_expanded_for_recovery():
    from lyric_studio.alignment import unplaced_reference_spans

    lyrics = "Intro one\nIntro two\nIntro three\nVerse starts here"
    # False-positive intro anchor at 28.5s pinches 2 missing lines into 20ms right before verse at 30.0s.
    cues = [
        Cue(28_500, 29_980, "Intro one", reference_text="Intro one", alignment_status="review"),
        Cue(30_000, 32_000, "Verse starts here", reference_text="Verse starts here", alignment_status="matched"),
    ]
    spans = unplaced_reference_spans(cues, lyrics, 40_000)
    assert len(spans) == 1
    assert [line.text for line in spans[0].lines] == ["Intro one", "Intro two", "Intro three"]
    assert (spans[0].start_ms, spans[0].end_ms) == (0, 30_000)
