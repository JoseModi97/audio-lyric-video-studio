"""Offline subtitle, video and After Effects asset exports."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable
from dataclasses import replace
from fractions import Fraction
from itertools import chain
from math import ceil
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from .media import duration_ms, input_options
from .project import Project, export_subtitles, local_path, subtitle_metadata_path, verify_media, write_json
from .runtime import child_process_options, media_tool
from .wav_markers import write_wav_markers
from .word_markers import project_word_captions


Progress = Callable[[float, str], None]
CODECS = {
    'h264': ('.mp4', ['-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-preset', 'veryfast', '-crf', '18', '-movflags', '+faststart']),
    'black': ('.mp4', ['-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-preset', 'veryfast', '-crf', '20', '-movflags', '+faststart']),
    'h265': ('.mp4', ['-c:v', 'libx265', '-pix_fmt', 'yuv420p', '-preset', 'fast', '-crf', '22', '-tag:v', 'hvc1']),
    'prores': ('.mov', ['-c:v', 'prores_ks', '-profile:v', '3', '-pix_fmt', 'yuv422p10le']),
    'mov-alpha': ('.mov', ['-c:v', 'prores_ks', '-profile:v', '4', '-pix_fmt', 'yuva444p10le']),
    'webm-alpha': ('.webm', ['-c:v', 'libvpx-vp9', '-pix_fmt', 'yuva420p', '-b:v', '0', '-crf', '23', '-auto-alt-ref', '0']),
}
SUBTITLES = {'srt', 'vtt', 'txt', 'csv'}
DIRECTORY_FORMATS = {'ae', 'png-sequence', 'typemonkey'}
FORMATS = sorted(set(CODECS) | SUBTITLES | DIRECTORY_FORMATS)


def _protect_source(project: Project, target: Path) -> None:
    protected = [project.media_path, project.file]
    if artwork := project.style.get('artwork'):
        protected.append(Path(artwork))
    for path in protected:
        if target.resolve() == path.resolve() or (target.exists() and path.exists() and target.samefile(path)):
            raise ValueError('Choose an export path separate from the project and its source files.')


def _temporary(parent: Path, suffix: str) -> Path:
    with tempfile.NamedTemporaryFile(dir=parent, suffix=suffix, delete=False) as stream:
        return Path(stream.name)


def _run_ffmpeg(command: list[str], length: int, progress: Progress, offset: float, staging: Path,
                *, media: str = 'video') -> None:
    with tempfile.TemporaryFile() as diagnostics, subprocess.Popen(
        [media_tool('ffmpeg'), '-nostdin', '-hide_banner', '-v', 'warning', '-nostats',
         '-progress', 'pipe:1', '-y', *command], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=diagnostics,
        cwd=staging, text=True, encoding='utf-8', errors='replace', **child_process_options(),
    ) as process:
        try:
            for line in process.stdout:
                if line.startswith('out_time_us=') and line.strip().split('=', 1)[-1].lstrip('-').isdigit():
                    value = int(line.strip().split('=', 1)[-1])
                    progress(offset + (1 - offset) * max(0, min(0.99, value / 1000 / length)), f'Encoding {media} locally')
        except BaseException:
            process.kill()
            raise
        if process.wait():
            diagnostics.seek(0)
            message = diagnostics.read(8000).decode('utf-8', 'replace').strip()
            raise RuntimeError(f'{media.capitalize()} encoding failed. ' + message[-3000:])


def _frame_schedule(project: Project, count: int, rate: Fraction) -> list[int]:
    start_frames = {0, count}

    def index(timestamp: int) -> int:
        return min(count, max(0, ceil(timestamp * rate / 1000)))

    fade = int(max(0, min(float(project.style.get('fade_ms', 0)), 5000)))
    adlibs = project.adlibs if project.style.get('show_adlibs', False) else ()
    for cue in chain(project.cues, adlibs):
        start, end = index(cue.start_ms), index(cue.end_ms)
        start_frames.update((start, end))
        if fade:
            start_frames.update(range(start, min(end, index(cue.start_ms + fade) + 1)))
            start_frames.update(range(max(start, index(cue.end_ms - fade)), end))
    return sorted(start_frames)


def _render_scenes(project: Project, staging: Path, count: int, width: int, height: int, rate: Fraction,
                   progress: Progress, *, transparent: bool, overlay_only: bool) -> list[tuple[int, Path]]:
    from .visuals import load_artwork, render_frame

    artwork = load_artwork(project.style.get('artwork', ''))
    if project.style.get('artwork') and artwork.isNull() and not (transparent or overlay_only):
        raise ValueError('The project artwork is missing or cannot be decoded. Choose new artwork or clear the artwork setting.')
    schedule = _frame_schedule(project, count, rate)
    adlibs = project.adlibs if project.style.get('show_adlibs', False) else ()
    scenes = []
    for ordinal, start in enumerate(schedule[:-1]):
        image = render_frame(project.cues, int(1000 * start / rate), width, height, project.style,
                             transparent=transparent, artwork=artwork, overlay_only=overlay_only,
                             adlibs=adlibs)
        path = staging / f'scene-{ordinal:06d}.png'
        if not image.save(str(path), 'PNG', 35):
            raise OSError('Could not write preview frames. Check the available disk space.')
        scenes.append((start, path))
        progress(0.58 * (ordinal + 1) / (len(schedule) - 1), 'Rendering lyric frames')
    return scenes


def _write_concat(staging: Path, scenes: list[tuple[int, Path]], count: int, rate: Fraction) -> Path:
    path = staging / 'frames.ffconcat'
    lines = ['ffconcat version 1.0']
    end_frames = [start for start, _ in scenes[1:]] + [count]
    for (start, image), end in zip(scenes, end_frames):
        duration = float((end - start) / rate)
        lines.extend([f"file '{image.name}'", 'option framerate 100000', f'duration {duration:.8f}'])
    lines.extend([f"file '{scenes[-1][1].name}'", 'option framerate 100000'])
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return path


def _audio_options(project: Project, kind: str) -> list[str]:
    default = 'pcm_s16le' if kind == 'prores' else 'aac'
    choice = project.export.get('audio_codec', default)
    allowed = ('aac', 'pcm_s16le') if kind == 'prores' else ('aac', 'alac', 'mp3')
    if choice not in allowed:
        choice = default
    bitrate = max(32, min(512, int(project.export.get('audio_bitrate', 192))))
    return ['-c:a', choice, *(['-b:a', f'{bitrate}k'] if choice in ('aac', 'mp3') else [])]


def _encoders(kind: str, codec: list[str], preference: str) -> list[list[str]]:
    if os.name != 'nt' or preference == 'cpu' or kind not in ('h264', 'h265', 'black'):
        return [codec]
    name = 'hevc' if kind == 'h265' else 'h264'
    container = ['-tag:v', 'hvc1'] if kind == 'h265' else ['-movflags', '+faststart']
    return [
        ['-c:v', f'{name}_qsv', '-pix_fmt', 'nv12', '-global_quality', '22', *container],
        ['-c:v', f'{name}_nvenc', '-pix_fmt', 'yuv420p', '-cq', '21', *container],
        ['-c:v', f'{name}_amf', '-pix_fmt', 'nv12', '-quality', 'quality', *container],
        codec,
    ]


def _video(project: Project, target: Path, kind: str, width: int, height: int, rate: Fraction,
           length: int, progress: Progress, *, overlay_only: bool = False) -> None:
    extension, codec = CODECS[kind]
    if target.suffix.lower() != extension:
        raise ValueError(f'Choose a {extension} output for this export format.')
    temporary = _temporary(target.parent, extension)
    transparent = kind.endswith('-alpha')
    rate_string = f'{rate.numerator}/{rate.denominator}'
    count = ceil(length * rate / 1000)
    try:
        with tempfile.TemporaryDirectory(prefix='lyric-render-', dir=project.cache_dir) as folder:
            staging = Path(folder)
            if kind == 'black':
                video = ['-f', 'lavfi', '-i', f'color=c=black:s={width}x{height}:r={rate_string}']
                filter_options = []
                offset = 0
            else:
                scenes = _render_scenes(project, staging, count, width, height, rate, progress,
                                        transparent=transparent, overlay_only=overlay_only)
                concat = _write_concat(staging, scenes, count, rate)
                # FFmpeg's concat URL resolver can interpret parts of an absolute directory as URL syntax.
                # Read the generated manifest and its frame paths relative to their staging directory.
                video = ['-f', 'concat', '-safe', '0', '-protocol_whitelist', 'file,pipe', '-i', concat.name]
                filter_options = ['-vf', f'fps={rate_string}:round=near']
                offset = 0.58
            audio = []
            mapping = ['-map', '0:v:0']
            if not (overlay_only or transparent):
                audio = input_options(project.media_path)
                mapping += ['-map', '1:a:0', *_audio_options(project, kind)]
            for encoder in _encoders(kind, codec, project.export.get('encoder', 'auto')):
                command = [*video, *audio, *mapping, *filter_options, *encoder, '-frames:v', str(count),
                           '-t', f'{length / 1000:.3f}', '-map_metadata', '-1', '-map_chapters', '-1', str(temporary)]
                if encoder is not codec:
                    progress(offset, f'Trying {encoder[1]} hardware encoding')
                try:
                    _run_ffmpeg(command, length, progress, offset, staging)
                except RuntimeError:
                    if encoder is codec:
                        raise
                else:
                    break
            progress(0.999, 'Finalizing video')
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def _package(project: Project, target: Path, width: int, height: int, rate: Fraction, length: int,
             progress: Progress, include_alpha: bool) -> None:
    from .visuals import DEFAULT_STYLE, font_report, load_artwork

    if target.exists():
        raise FileExistsError('Choose a new folder for the After Effects package.')
    with tempfile.TemporaryDirectory(prefix='lyric-package-', dir=target.parent) as folder:
        staging = Path(folder) / 'package'
        staging.mkdir()
        export_subtitles(project.cues, staging / 'lyrics.srt')
        export_subtitles(project.cues, staging / 'timing.csv')
        scale = 0.5 if include_alpha else 0.96
        _video(project, staging / 'lyrics.mp4', 'h264', width, height, rate, length,
               lambda value, message: progress(value * scale, message), overlay_only=True)
        if include_alpha:
            _video(project, staging / 'lyrics-alpha.mov', 'mov-alpha', width, height, rate, length,
                   lambda value, message: progress(0.5 + value * 0.46, message), overlay_only=True)
        palette = DEFAULT_STYLE | project.style
        write_json(staging / 'palette.json', {key: palette[key] for key in ('background', 'foreground', 'active_color', 'context_color')})
        write_json(staging / 'fonts.json', font_report(project.style))
        write_json(staging / 'audio-reference.json', {'path': str(project.media_path), 'sha256': project.media_hash})
        if artwork := project.style.get('artwork'):
            image = load_artwork(artwork)
            if image.isNull():
                raise ValueError('The project artwork is missing or cannot be decoded. Choose new artwork or clear the artwork setting.')
            if not image.save(str(staging / 'artwork.png'), 'PNG'):
                raise OSError('Could not save the package artwork.')
        (staging / 'README.txt').write_text(
            f'Create a {width} x {height} composition at {float(rate):g} frames per second.\n'
            'Use File > Import > File to import lyrics.mp4 and the original media listed in audio-reference.json.\n'
            'Put both at the start of the composition. If supplied, use lyrics-alpha.mov as a transparent overlay.\n'
            'Use timing.csv or lyrics.srt as a reference for editable text layers. See fonts.json for font families.\n',
            encoding='utf-8',
        )
        staging.rename(target)


def _sequence(project: Project, target: Path, width: int, height: int, rate: Fraction, length: int,
              progress: Progress) -> None:
    if target.exists():
        raise FileExistsError('Choose a new folder for the image sequence.')
    count = ceil(length * rate / 1000)
    with tempfile.TemporaryDirectory(prefix='lyric-sequence-', dir=target.parent) as folder:
        staging = Path(folder)
        frames = staging / 'frames'
        frames.mkdir()
        scenes = _render_scenes(project, staging, count, width, height, rate, progress,
                                transparent=project.style.get('preset') == 'transparent', overlay_only=False)
        boundaries = [start for start, _ in scenes]
        for frame in range(count):
            image = scenes[bisect_right(boundaries, frame) - 1][1]
            shutil.copyfile(image, frames / f'lyric-{frame + 1:08d}.png')
            if frame % 25 == 0:
                progress(0.58 + 0.41 * frame / count, 'Writing the PNG sequence')
        frames.rename(target)


def _word_marker_package(project: Project, target: Path, progress: Progress) -> None:
    if target.exists():
        raise FileExistsError('Choose a new folder for the word marker export.')
    if not target.parent.is_dir():
        raise ValueError('Choose an output whose parent folder exists.')
    words = project_word_captions(project)
    if not words:
        raise ValueError('Add word markers or generate them from captions before exporting.')
    media = verify_media(project.media_path, project.media_hash)
    length = duration_ms(media)
    with tempfile.TemporaryDirectory(prefix='lyric-word-markers-', dir=target.parent) as folder:
        staging = Path(folder) / 'package'
        staging.mkdir()
        audio = staging / 'audio.wav'
        command = [*input_options(media), '-map', '0:a:0', '-map_metadata', '-1', '-map_chapters', '-1',
                   '-c:a', 'pcm_s24le', '-rf64', 'auto', str(audio)]
        _run_ffmpeg(command, length, progress, 0, staging, media='audio')
        progress(0.99, 'Writing After Effects word markers')
        if words[-1].start_ms >= duration_ms(audio):
            raise ValueError('Some word markers start after the exported audio ends. Adjust their timing and export again.')
        write_wav_markers(audio, words)
        (staging / 'lyrics.txt').write_text(' '.join(word.text for word in words) + '\n', encoding='utf-8')
        progress(0.999, 'Finalizing marked audio and lyrics')
        staging.rename(target)


def export_project(project: Project, target: Path, kind: str, width: int, height: int, fps: float,
                   progress: Progress, *, include_alpha: bool = False, include_metadata: bool = False) -> None:
    target = local_path(target).resolve()
    _protect_source(project, target)
    if kind not in FORMATS:
        raise ValueError('Unknown export format.')
    if kind == 'typemonkey':
        _word_marker_package(project, target, progress)
        progress(1.0, 'Export complete')
        return
    if project.style.get('caption_mode') == 'word':
        project = replace(project, cues=project_word_captions(project))
    if kind in SUBTITLES:
        if target.suffix.lower() != '.' + kind:
            raise ValueError(f'Choose a .{kind} output for this export format.')
        if kind == 'srt' and include_metadata:
            _protect_source(project, subtitle_metadata_path(target))
        export_subtitles(project.cues, target, include_metadata=include_metadata)
    else:
        if not (16 <= width <= 7680 and 16 <= height <= 7680 and width * height <= 33_177_600 and 1 <= fps <= 120):
            raise ValueError('Choose a canvas from 16 pixels up to 8K and a frame rate from 1 to 120.')
        if (width % 2 or height % 2) and kind not in ('png-sequence', 'mov-alpha'):
            raise ValueError('Choose even dimensions for this codec.')
        if not target.parent.is_dir():
            raise ValueError('Choose an output whose parent folder exists.')
        if shutil.disk_usage(target.parent).free < 16 * 1024 * 1024:
            raise OSError('There is too little free disk space for video export.')
        length = duration_ms(verify_media(project.media_path, project.media_hash))
        rate = Fraction(str(fps)).limit_denominator(10_001)
        project.cache_dir.mkdir(exist_ok=True)
        if kind == 'ae':
            _package(project, target, width, height, rate, length, progress, include_alpha)
        elif kind == 'png-sequence':
            _sequence(project, target, width, height, rate, length, progress)
        else:
            _video(project, target, kind, width, height, rate, length, progress)
    progress(1.0, 'Export complete')
