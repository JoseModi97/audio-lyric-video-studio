"""Run Whisper on this computer and cache the audio-derived segment evidence."""

from __future__ import annotations

import ctypes
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import replace
from functools import lru_cache
from pathlib import Path
from typing import Any, BinaryIO

from .acoustic_alignment import needs_acoustic_refinement, recover_unplaced_reference_lines, refine_reference_cues
from .adlibs import detect_adlibs, split_adlib_reference
from .alignment import _join_words, align_reference, unplaced_reference_spans
from .media import input_options
from .project import Cue, WordTiming
from .runtime import child_process_options, media_tool, resources_dir


_MODEL_NAMES = ("tiny", "base", "small", "medium", "large-v3", "large-v3-turbo")
_PROFILE_OPTIONS = {"fast": (1, 1), "balanced": (3, 3), "accurate": (5, 5), "gpu": (5, 5), "custom": (3, 3)}
_CACHE_VERSION = 3
_MODEL_FILES = ("config.json", "model.bin", "tokenizer.json")
_SAMPLE_RATE = 16000
_SIDE_CHUNK_SAMPLES = 28 * _SAMPLE_RATE
_SIDE_CONTEXT_SAMPLES = _SAMPLE_RATE
_SIDE_MIN_RMS = 0.0025
_Progress = Callable[[dict[str, Any]], None]


class ModelUnavailableError(RuntimeError):
    pass


class TranscriptionCancelled(RuntimeError):
    pass


def _model_roots(model_dir: Path | None) -> list[Path]:
    if model_dir is not None:
        return [Path(model_dir).expanduser()]
    roots: list[Path] = []
    if configured := os.environ.get("LYRIC_STUDIO_MODEL_DIR"):
        roots.append(Path(configured).expanduser())
    roots.append(resources_dir() / "models")
    if getattr(sys, "frozen", False):
        roots.append(Path(sys.executable).parent / "models")
    roots.append(Path(__file__).resolve().parent.parent / "models")
    user_data = os.environ.get("LOCALAPPDATA")
    if user_data:
        roots.append(Path(user_data) / "AudioLyricVideoStudio" / "models")
    return roots


def _is_model_directory(path: Path) -> bool:
    vocabulary = (path / "vocabulary.txt").is_file() or (path / "vocabulary.json").is_file()
    return vocabulary and all((path / name).is_file() for name in _MODEL_FILES)


def _hf_cache() -> Path:
    if configured := os.environ.get("HF_HUB_CACHE"):
        return Path(configured).expanduser()
    if configured := os.environ.get("HF_HOME"):
        return Path(configured).expanduser() / "hub"
    return Path.home() / ".cache" / "huggingface" / "hub"


def _resolve_model(model: str, model_dir: Path | None) -> Path | None:
    candidates = (model, "large") if model == "large-v3" else (model,)
    for root in _model_roots(model_dir):
        if model_dir is not None and _is_model_directory(root):
            return root.resolve()
        for candidate in candidates:
            path = root / candidate
            if _is_model_directory(path):
                return path.resolve()
    # A bundled installation is self-contained. Development may reuse local snapshots.
    if model_dir is not None or getattr(sys, "frozen", False):
        return None
    snapshots = _hf_cache() / f"models--Systran--faster-whisper-{model}" / "snapshots"
    if snapshots.is_dir():
        complete = [path for path in snapshots.iterdir() if _is_model_directory(path)]
        if complete:
            return max(complete, key=lambda path: path.stat().st_mtime_ns).resolve()
    return None


def available_models(model_dir: Path | None = None) -> list[str]:
    if model_dir is not None and _is_model_directory(Path(model_dir)):
        name = Path(model_dir).name
        return [name if name in _MODEL_NAMES else "base"]
    return [model for model in _MODEL_NAMES if _resolve_model(model, model_dir) is not None]


@lru_cache(maxsize=1)
def _cuda_device_count() -> int:
    try:
        import ctranslate2

        return ctranslate2.get_cuda_device_count()
    except (ImportError, OSError, RuntimeError):
        return 0


def _memory_gib() -> float | None:
    if sys.platform == "win32":
        class MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("length", ctypes.c_ulong),
                ("memory_load", ctypes.c_ulong),
                ("total_phys", ctypes.c_ulonglong),
                ("avail_phys", ctypes.c_ulonglong),
                ("total_page", ctypes.c_ulonglong),
                ("avail_page", ctypes.c_ulonglong),
                ("total_virtual", ctypes.c_ulonglong),
                ("avail_virtual", ctypes.c_ulonglong),
                ("avail_extended", ctypes.c_ulonglong),
            ]

        status = MemoryStatus()
        status.length = ctypes.sizeof(status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return round(status.avail_phys / (1024 ** 3), 1)
    elif hasattr(os, "sysconf"):
        try:
            return round(os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / (1024 ** 3), 1)
        except (OSError, ValueError):
            pass
    return None


def runtime_capabilities(model_dir: Path | None = None) -> dict[str, Any]:
    models = available_models(model_dir)
    cuda_devices = _cuda_device_count()
    memory = _memory_gib()
    cores = os.cpu_count() or 1
    if cuda_devices and (memory is None or memory >= 6):
        preference = ("small", "base", "tiny", "medium", "large-v3-turbo", "large-v3")
        profile = "gpu"
    elif cores < 4 or (memory is not None and memory < 4):
        preference = _MODEL_NAMES
        profile = "fast"
    else:
        preference = ("base", "tiny", "small", "medium", "large-v3-turbo", "large-v3")
        profile = "balanced"
    free_disk = round(shutil.disk_usage(Path.cwd()).free / (1024 ** 3), 1)
    return {
        "available_models": models,
        "recommended_model": next((model for model in preference if model in models), None),
        "available_ram_gib": memory,
        "ram_gib": memory,
        "logical_cores": cores,
        "cuda_devices": cuda_devices,
        "recommended_profile": profile,
        "free_disk_gib": free_disk,
    }


def _emit(progress: _Progress | None, phase: str, fraction: float, message: str, **details: Any) -> None:
    if progress is not None:
        progress({"phase": phase, "fraction": fraction, "message": message, **details})


def _check_cancelled(cancelled: Callable[[], bool] | None) -> None:
    if cancelled is not None and cancelled():
        raise TranscriptionCancelled("Transcription stopped. Start again to resume from the local checkpoint.")


def _cache_path(
    cache_dir: Path, media: Path, model_path: Path, language: str | None, beam_size: int, best_of: int
) -> Path:
    with media.open("rb") as stream:
        audio_hash = hashlib.file_digest(stream, "sha256").hexdigest()
    model_id = [
        (name, (model_path / name).stat().st_size, (model_path / name).stat().st_mtime_ns)
        for name in _MODEL_FILES
    ]
    parameters = [_CACHE_VERSION, audio_hash, str(model_path), model_id, language, beam_size, best_of]
    digest = hashlib.sha256(json.dumps(parameters).encode("utf-8")).hexdigest()
    return cache_dir / f"whisper-{digest}.json"


def _read_cache(path: Path) -> tuple[list[Cue], bool]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload["version"] != _CACHE_VERSION or type(payload["complete"]) is not bool:
            return [], False
        return [Cue.from_dict(raw) for raw in payload["cues"]], payload["complete"]
    except (OSError, ValueError, TypeError, KeyError):
        return [], False


def _write_cache(path: Path, cues: list[Cue], complete: bool) -> None:
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent, prefix=path.stem, suffix=".tmp", delete=False, mode="w", encoding="utf-8"
        ) as stream:
            temporary = Path(stream.name)
            json.dump(
                {"version": _CACHE_VERSION, "complete": complete, "cues": [cue.to_dict() for cue in cues]},
                stream,
                ensure_ascii=False,
                separators=(",", ":"),
            )
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _seconds_to_ms(seconds: float) -> int:
    return max(0, round(seconds * 1000))


def _probability(probability: float) -> float:
    return max(0.0, min(1.0, float(probability)))


def _build_cue(segment: Any, resume_at_ms: int, *, offset_ms: int = 0) -> Cue | None:
    start_ms = max(resume_at_ms, offset_ms + _seconds_to_ms(segment.start))
    end_ms = offset_ms + _seconds_to_ms(segment.end)
    if end_ms <= start_ms or not (text := segment.text.strip()):
        return None
    words = []
    for item in segment.words or ():
        word_start = max(resume_at_ms, offset_ms + _seconds_to_ms(item.start))
        word_end = offset_ms + _seconds_to_ms(item.end)
        if word_end > word_start and item.word.strip():
            words.append(
                WordTiming(start_ms=word_start, end_ms=word_end, text=item.word, confidence=_probability(item.probability))
            )
    confidence = (
        sum(word.confidence for word in words) / len(words)
        if words
        else _probability(math.exp(min(0.0, segment.avg_logprob)))
    )
    needs_review = confidence < 0.60 or any(word.confidence < 0.60 for word in words)
    return Cue(
        start_ms=start_ms,
        end_ms=max(end_ms, max((word.end_ms for word in words), default=end_ms)),
        text=text,
        words=words,
        confidence=round(confidence, 3),
        detected_text=text,
        alignment_status="review" if needs_review else "detected",
    )


def _transcription_devices(device: str, profile: str) -> tuple[str, ...]:
    if device not in {"auto", "cpu", "cuda", "gpu"}:
        raise ValueError("Choose auto, CPU, or GPU for transcription.")
    if device == "cpu" or (device == "auto" and profile == "fast"):
        return ("cpu",)
    if _cuda_device_count():
        return ("cuda", "cpu")
    return ("cpu",)


def _open_whisper(model_path: Path, device: str) -> Any:
    from faster_whisper import WhisperModel

    return WhisperModel(
        str(model_path),
        device=device,
        compute_type="float16" if device == "cuda" else "int8",
        cpu_threads=min(os.cpu_count() or 1, 8),
        local_files_only=True,
    )


def _decode_pcm(
    media: Path, cancelled: Callable[[], bool] | None, *, output: BinaryIO | int = subprocess.PIPE,
    stereo_side: bool = False,
) -> bytes | None:
    _check_cancelled(cancelled)
    side_options = ["-af", "pan=mono|c0=0.5*c0-0.5*c1"] if stereo_side else []
    command = [
        media_tool("ffmpeg"), "-nostdin", "-hide_banner", "-v", "error", *input_options(media),
        "-map", "0:a:0", *side_options, "-ac", "1", "-ar", str(_SAMPLE_RATE), "-f", "f32le", "pipe:1",
    ]
    with tempfile.TemporaryFile() as diagnostics, subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=output, stderr=diagnostics, **child_process_options()
    ) as process:
        try:
            while True:
                _check_cancelled(cancelled)
                try:
                    audio, _ = process.communicate(timeout=0.25 if cancelled is not None else None)
                    break
                except subprocess.TimeoutExpired:
                    continue
        except BaseException:
            if process.poll() is None:
                process.kill()
            process.communicate()
            raise
        if process.returncode:
            end = diagnostics.seek(0, os.SEEK_END)
            diagnostics.seek(max(0, end - 4000))
            message = diagnostics.read().decode("utf-8", "replace").strip()
            raise ValueError(f"The audio could not be decoded. {message}")
    return audio


def _decode_audio(media: Path, cancelled: Callable[[], bool] | None) -> Any:
    import numpy as np

    if not (audio := _decode_pcm(media, cancelled)):
        raise ValueError("The media contains no decodable audio.")
    return np.frombuffer(audio, dtype="<f4")


def _decode_stereo_side(media: Path, pcm: BinaryIO, cancelled: Callable[[], bool] | None) -> None:
    """Decode the difference of an actual two-channel recording into temporary storage."""
    _check_cancelled(cancelled)
    command = [media_tool("ffprobe"), "-v", "error", *input_options(media), "-select_streams", "a:0",
               "-show_entries", "stream=channels", "-of", "json"]
    result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=10,
                            **child_process_options())
    _check_cancelled(cancelled)
    if result.returncode:
        raise ValueError("The audio channel layout could not be read.")
    streams = json.loads(result.stdout).get("streams", [])
    if streams and streams[0].get("channels") == 2:
        _decode_pcm(media, cancelled, output=pcm, stereo_side=True)


def _audible_side_window(pcm: BinaryIO, first: int, last: int) -> tuple[int, Any] | None:
    import numpy as np

    pcm.seek(first * 4)
    side = np.frombuffer(pcm.read((last - first) * 4), dtype="<f4")
    if not len(side):
        return None
    frame_size = min(len(side), _SAMPLE_RATE // 50)
    frames = side[:len(side) // frame_size * frame_size].reshape(-1, frame_size)
    mean_squares = np.einsum("ij,ij->i", frames, frames) / frame_size
    audible = np.flatnonzero(mean_squares >= _SIDE_MIN_RMS ** 2)
    if not audible.size:
        return None
    # The decoder may time the first word at the start of its input even when
    # the channel difference begins in silence. Keep a short acoustic lead-in.
    silence = max(0, int(audible[0]) - 3) * frame_size
    return first + silence, side[silence:]


def _side_window_cue(segment: Any, offset_ms: int, first_ms: int, last_ms: int) -> Cue | None:
    cue = _build_cue(segment, 0, offset_ms=offset_ms)
    if cue is None:
        return None
    if not cue.words:
        return cue if first_ms <= (cue.start_ms + cue.end_ms) // 2 < last_ms else None

    # The neighboring window receives its own context. Assign each word to the
    # window containing its center so the shared audio stays context-only.
    words = [word for word in cue.words if first_ms <= (word.start_ms + word.end_ms) // 2 < last_ms]
    if len(words) == len(cue.words):
        return cue
    if not words:
        return None
    text = _join_words([word.text for word in words])
    return replace(cue, start_ms=words[0].start_ms, end_ms=max(word.end_ms for word in words),
                   text=text, words=words, detected_text=text)


def _recognize_side_windows(
    pcm: BinaryIO, load_engine: Callable[[], Any], language: str | None,
    progress: _Progress | None, cancelled: Callable[[], bool] | None,
) -> list[Cue]:
    total_samples = pcm.seek(0, os.SEEK_END) // 4
    samples_per_ms = _SAMPLE_RATE // 1000
    evidence = []
    engine = None
    for start in range(0, total_samples, _SIDE_CHUNK_SAMPLES):
        _check_cancelled(cancelled)
        end = min(total_samples, start + _SIDE_CHUNK_SAMPLES)
        context_start = max(0, start - _SIDE_CONTEXT_SAMPLES)
        context_end = min(total_samples, end + _SIDE_CONTEXT_SAMPLES)
        window = _audible_side_window(pcm, context_start, context_end)
        if window is None:
            continue
        audio_start, audio = window
        if engine is None:
            engine = load_engine()
        segments, _ = engine.transcribe(
            audio, language=language, task="transcribe", beam_size=1, best_of=1,
            temperature=0.0, word_timestamps=True, multilingual=language is None,
            vad_filter=False, condition_on_previous_text=False,
        )
        for segment in segments:
            _check_cancelled(cancelled)
            cue = _side_window_cue(segment, audio_start // samples_per_ms,
                                   start // samples_per_ms, end // samples_per_ms)
            if cue is not None:
                evidence.append(cue)
        _emit(progress, "aligning", 0.96 + 0.03 * end / total_samples,
              "Listening for overlapping vocals in the stereo mix.")
    return evidence


def _stereo_side_cues(
    media: Path, model_path: Path, cache: Path | None, *, language: str | None,
    engine: Any, engine_device: str | None, source_status: os.stat_result, progress: _Progress | None,
    cancelled: Callable[[], bool] | None,
) -> list[Cue]:
    """Transcribe a channel-difference signal using the installed model and independent cache."""
    side_cache = cache.with_name(f"adlib-side-v2-{cache.name.removeprefix('whisper-')}") if cache else None
    if side_cache is not None:
        cached, complete = _read_cache(side_cache)
        if complete:
            return cached

    try:
        _emit(progress, "aligning", 0.96, "Checking the recording for overlapping vocals.")
        with tempfile.TemporaryFile() as pcm:
            _decode_stereo_side(media, pcm, cancelled)
            devices = ("cuda", "cpu") if engine_device == "cuda" else ("cpu",)
            for current_device in devices:
                def load_engine() -> Any:
                    return engine if engine_device == current_device else _open_whisper(model_path, current_device)

                try:
                    evidence = _recognize_side_windows(pcm, load_engine, language, progress, cancelled)
                    break
                except TranscriptionCancelled:
                    raise
                except (OSError, RuntimeError):
                    if current_device == "cpu":
                        raise
    except TranscriptionCancelled:
        raise
    except (ImportError, OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
        _emit(progress, "aligning", 0.99, "Continuing the ad-lib search using the original mix.")
        return []

    _check_cancelled(cancelled)
    if side_cache is not None:
        updated = media.stat()
        if (source_status.st_size, source_status.st_mtime_ns) != (updated.st_size, updated.st_mtime_ns):
            raise RuntimeError("The source file changed while checking for ad-libs. Run the job again on the updated audio.")
        try:
            _write_cache(side_cache, evidence, complete=True)
        except OSError:
            pass
    return evidence


def transcribe(
    media: Path,
    model: str = "base",
    device: str = "auto",
    language: str | None = None,
    reference: str = "",
    model_dir: Path | None = None,
    progress: _Progress | None = None,
    cache_dir: Path | None = None,
    *,
    profile: str = "balanced",
    beam_size: int | None = None,
    cancelled: Callable[[], bool] | None = None,
    adlibs_out: list[Cue] | None = None,
) -> list[Cue]:
    """Return the main lyrics and optionally collect independent ad-lib cues in adlibs_out."""
    media = Path(media).resolve(strict=True)
    if not media.is_file():
        raise ValueError("Choose a local audio or video file.")
    model = model.strip().lower()
    if model == "large":
        model = "large-v3"
    elif model == "auto":
        model = runtime_capabilities(model_dir)["recommended_model"] or "base"
    if model not in _MODEL_NAMES:
        raise ValueError(f"Unknown Whisper model '{model}'.")
    model_path = _resolve_model(model, model_dir)
    if model_path is None:
        raise ModelUnavailableError(
            f"The local Whisper {model} model is unavailable. Choose an installed model or reinstall the model files."
        )
    profile = profile.strip().lower()
    if profile not in _PROFILE_OPTIONS:
        raise ValueError(f"Unknown processing profile '{profile}'.")
    default_beam, best_of = _PROFILE_OPTIONS[profile]
    beam = default_beam if beam_size is None else beam_size
    if not 1 <= beam <= 10:
        raise ValueError("Beam size must be between 1 and 10.")
    language = (language or "").strip().lower()
    language = None if language in {"", "auto"} else language
    device = device.strip().lower()
    _check_cancelled(cancelled)

    original = media.stat()
    cache = None
    partial = None
    cues: list[Cue] = []
    complete = False
    audio = engine = engine_device = None
    detected_language = language
    if cache_dir is not None:
        _emit(progress, "loading", 0.0, "Checking the local transcription cache.")
        try:
            cache_dir = Path(cache_dir)
            cache_dir.mkdir(parents=True, exist_ok=True)
            cache = _cache_path(cache_dir, media, model_path, language, beam, best_of)
            partial = cache.with_suffix(".partial.json")
            cues, complete = _read_cache(cache)
            if not complete:
                cues, _ = _read_cache(partial)
        except OSError:
            cache = partial = None
            _emit(progress, "loading", 0.0, "The cache is unavailable. Transcription will continue without a checkpoint.")

    if complete:
        _emit(progress, "transcribing", 0.92, "Using the locally cached transcription.", cached=True)
    else:
        devices = _transcription_devices(device, profile)
        if device in {"cuda", "gpu"} and devices == ("cpu",):
            _emit(progress, "loading", 0.0, "GPU transcription is unavailable. Using the CPU.", device="cpu")
        started = time.monotonic()
        _emit(progress, "loading", 0.02, "Decoding the local audio.")
        audio = _decode_audio(media, cancelled)
        for current_device in devices:
            _check_cancelled(cancelled)
            resume_at_ms = max((cue.end_ms for cue in cues), default=0)
            message = "Resuming the local transcription." if resume_at_ms else f"Loading the local Whisper {model} model."
            _emit(progress, "loading", 0.0, message, device=current_device, completed_ms=resume_at_ms)
            try:
                engine = _open_whisper(model_path, current_device)
                segments, info = engine.transcribe(
                    audio,
                    language=language,
                    task="transcribe",
                    beam_size=beam,
                    best_of=best_of,
                    word_timestamps=True,
                    multilingual=language is None,
                    vad_filter=False,
                    condition_on_previous_text=False,
                    clip_timestamps=[resume_at_ms / 1000] if resume_at_ms else "0",
                )
                for segment in segments:
                    _check_cancelled(cancelled)
                    if (cue := _build_cue(segment, resume_at_ms)) is None:
                        continue
                    cues.append(cue)
                    if partial is not None:
                        try:
                            _write_cache(partial, cues, complete=False)
                        except OSError:
                            partial = None
                            _emit(progress, "transcribing", 0.0, "The local checkpoint could not be updated.")
                    fraction = min(1.0, cue.end_ms / max(1, info.duration * 1000))
                    elapsed = time.monotonic() - started
                    new_fraction = (cue.end_ms - resume_at_ms) / max(1, info.duration * 1000 - resume_at_ms)
                    eta = elapsed * (1 - new_fraction) / new_fraction if 0 < new_fraction < 1 else None
                    _emit(
                        progress,
                        "transcribing",
                        0.10 + 0.82 * fraction,
                        f"Transcribing locally on {current_device.upper()}.",
                        device=current_device,
                        elapsed_seconds=round(elapsed, 1),
                        eta_seconds=round(eta, 1) if eta is not None else None,
                        completed_ms=cue.end_ms,
                        language=info.language,
                    )
                engine_device = current_device
                detected_language = info.language
                break
            except TranscriptionCancelled:
                raise
            except (RuntimeError, OSError):
                if current_device == "cpu":
                    raise
                _emit(progress, "loading", 0.0, "GPU transcription could not continue. Using the CPU.", device="cpu")

        updated = media.stat()
        if (original.st_size, original.st_mtime_ns) != (updated.st_size, updated.st_mtime_ns):
            raise RuntimeError("The source file changed during transcription. Run the job again on the updated audio.")
        if cache is not None:
            try:
                _write_cache(cache, cues, complete=True)
                if partial is not None:
                    partial.unlink(missing_ok=True)
            except OSError:
                _emit(progress, "transcribing", 0.92, "The completed transcription could not be saved to the cache.")

    _check_cancelled(cancelled)
    raw_cues = cues
    authored_adlibs: list[str] = []
    if reference.strip():
        _emit(progress, "aligning", 0.94, "Placing the supplied lyrics using audio-derived timestamps.")
        official_reference, authored_adlibs = split_adlib_reference(reference)
        cues = align_reference(raw_cues, official_reference) if official_reference.strip() else []

        # If any supplied reference lines were missed by unprompted transcription
        # (common on code-switched verses, music intros, or fast choruses), run
        # targeted reference-prompted recovery + forced alignment on those gaps.
        if official_reference.strip():
            probe_duration_ms = (
                len(audio) * 1000 // _SAMPLE_RATE
                if hasattr(audio, "__len__")
                else max((cue.end_ms for cue in raw_cues), default=0) + 10_000
            )
            missing_spans = unplaced_reference_spans(cues, official_reference, probe_duration_ms)
            if missing_spans:
                devices = _transcription_devices(device, profile)
                if engine_device == "cpu":
                    devices = ("cpu",)
                for current_device in devices:
                    _check_cancelled(cancelled)
                    try:
                        if audio is None:
                            audio = _decode_audio(media, cancelled)
                        if not hasattr(audio, "__len__"):
                            break
                        audio_duration_ms = len(audio) * 1000 // _SAMPLE_RATE
                        missing_spans = unplaced_reference_spans(cues, official_reference, audio_duration_ms)
                        if not missing_spans:
                            break
                        aligner = engine if engine_device == current_device else _open_whisper(model_path, current_device)
                        if hasattr(aligner, "transcribe"):
                            _emit(progress, "aligning", 0.945, "Re-checking missed lyric sections against the audio.")
                            for span in missing_spans:
                                _check_cancelled(cancelled)
                                if span.end_ms - span.start_ms < 600:
                                    continue
                                pad_ms = 500
                                slice_start_ms = max(0, span.start_ms - pad_ms)
                                slice_end_ms = min(audio_duration_ms, span.end_ms + pad_ms)
                                s0 = slice_start_ms * _SAMPLE_RATE // 1000
                                s1 = min(len(audio), slice_end_ms * _SAMPLE_RATE // 1000)
                                if s1 - s0 < _SAMPLE_RATE // 2:
                                    continue
                                prompt_lines = [*span.context_before, *(line.text for line in span.lines), *span.context_after]
                                prompt_words = " ".join(prompt_lines).split()[:160]
                                prompt_text = " ".join(prompt_words)
                                segs, _ = aligner.transcribe(
                                    audio[s0:s1],
                                    language=language,
                                    task="transcribe",
                                    beam_size=beam,
                                    best_of=1,
                                    temperature=0.0,
                                    word_timestamps=True,
                                    vad_filter=False,
                                    condition_on_previous_text=False,
                                    initial_prompt=prompt_text,
                                )
                                window_cues: list[Cue] = []
                                for seg in segs:
                                    _check_cancelled(cancelled)
                                    built = _build_cue(seg, 0, offset_ms=slice_start_ms)
                                    if built is None:
                                        continue
                                    mid = (built.start_ms + built.end_ms) // 2
                                    if span.start_ms - 250 <= mid <= span.end_ms + 250:
                                        window_cues.append(built)
                                if not window_cues:
                                    continue
                                kept_raw = [
                                    item for item in raw_cues
                                    if not (span.start_ms <= (item.start_ms + item.end_ms) // 2 <= span.end_ms)
                                ]
                                merged_raw = sorted([*kept_raw, *window_cues], key=lambda item: (item.start_ms, item.end_ms))
                                retried = align_reference(merged_raw, official_reference)
                                if len(retried) > len(cues):
                                    raw_cues = merged_raw
                                    cues = retried
                        if hasattr(aligner, "find_alignment") and unplaced_reference_spans(
                            cues, official_reference, audio_duration_ms
                        ):
                            _emit(progress, "aligning", 0.948, "Aligning remaining reference lines directly to the audio.")
                            cues = recover_unplaced_reference_lines(
                                cues, official_reference, audio, aligner,
                                language=detected_language,
                                check_cancelled=lambda: _check_cancelled(cancelled),
                            )
                        engine, engine_device = aligner, current_device
                        break
                    except TranscriptionCancelled:
                        raise
                    except (ImportError, IndexError, OSError, RuntimeError, ValueError):
                        if current_device == "cpu":
                            break
                        continue

        if needs_acoustic_refinement(cues):
            devices = _transcription_devices(device, profile)
            if engine_device == "cpu":
                devices = ("cpu",)
            for current_device in devices:
                _check_cancelled(cancelled)
                try:
                    aligner = engine if engine_device == current_device else _open_whisper(model_path, current_device)
                    if not hasattr(aligner, "find_alignment"):
                        break
                    _emit(progress, "aligning", 0.95, "Checking uncertain word times against the local audio.")
                    if audio is None:
                        audio = _decode_audio(media, cancelled)
                    refined = refine_reference_cues(
                        cues, audio, aligner, language=detected_language,
                        check_cancelled=lambda: _check_cancelled(cancelled),
                    )
                except TranscriptionCancelled:
                    raise
                except (ImportError, IndexError, OSError, RuntimeError, ValueError):
                    if current_device == "cuda":
                        _emit(progress, "aligning", 0.95, "Using the CPU to check uncertain word times.")
                    else:
                        _emit(progress, "aligning", 0.95, "Retaining the estimated times for review.")
                    continue
                updated = media.stat()
                if (original.st_size, original.st_mtime_ns) != (updated.st_size, updated.st_mtime_ns):
                    raise RuntimeError("The source file changed during alignment. Run the job again on the updated audio.")
                cues = refined
                engine, engine_device = aligner, current_device
                break
    adlibs: list[Cue] = []
    if adlibs_out is not None and (cues or authored_adlibs):
        side_cues = _stereo_side_cues(
            media, model_path, cache, language=language, engine=engine, engine_device=engine_device,
            source_status=original, progress=progress, cancelled=cancelled,
        )
        updated = media.stat()
        if (original.st_size, original.st_mtime_ns) != (updated.st_size, updated.st_mtime_ns):
            raise RuntimeError("The source file changed while checking for ad-libs. Run the job again on the updated audio.")
        adlibs = detect_adlibs(raw_cues if reference.strip() else [], cues, authored_adlibs, secondary=side_cues)
    _check_cancelled(cancelled)
    if adlibs_out is not None:
        adlibs_out[:] = adlibs
    if not cues and reference.strip():
        message = "No reference lines could be placed using the detected speech."
    else:
        message = "Local transcription complete."
    _emit(progress, "complete", 1.0, message, cues=len(cues))
    return cues
