"""Read audio metadata and calculate waveform data with local FFmpeg."""

from __future__ import annotations

from array import array
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from .project import local_path, write_json
from .runtime import child_process_options, media_tool


# Exclude playlist, concat and image-sequence demuxers from user media ingestion.
INPUT_FORMATS = 'aac,ac3,aiff,ape,asf,avi,flac,matroska,webm,mov,mp4,m4a,3gp,3g2,mj2,mp3,mpeg,mpegts,ogg,wav,w64,wv'


def input_options(path: Path) -> list[str]:
    return ['-protocol_whitelist', 'file,pipe', '-format_whitelist', INPUT_FORMATS, '-i', str(local_path(path).resolve())]


def duration_ms(path: Path) -> int:
    path = local_path(path)
    if not path.is_file():
        raise FileNotFoundError('The original media is missing. Use Relink Media to locate it.')
    command = [media_tool('ffprobe'), '-v', 'error', *input_options(path), '-select_streams', 'a:0',
               '-show_entries', 'format=duration:stream=index,duration', '-of', 'json']
    result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, encoding='utf-8', errors='replace',
                            timeout=30, **child_process_options())
    if result.returncode:
        raise ValueError('FFmpeg could not read this media file. ' + result.stderr.strip())
    data = json.loads(result.stdout)
    if not data.get('streams'):
        raise ValueError('The selected file has no audio track.')
    for value in (data['streams'][0].get('duration'), data.get('format', {}).get('duration')):
        if value and value != 'N/A':
            measured = round(float(value) * 1000)
            if measured > 0:
                return measured
    raise ValueError('The audio duration could not be determined.')


def playback_proxy(path: Path, output: Path, cancelled=lambda: False) -> Path:
    """Convert local media to a codec-independent audio source for the timeline."""
    path, output = local_path(path), local_path(output)
    if output.exists() and output.is_file() and output.stat().st_size > 44:
        return output
    with tempfile.NamedTemporaryFile(dir=output.parent, suffix='.wav', delete=False) as stream:
        temporary = Path(stream.name)
    try:
        command = [media_tool('ffmpeg'), '-nostdin', '-hide_banner', '-v', 'error', '-y', *input_options(path),
                   '-map', '0:a:0', '-ac', '2', '-ar', '48000', '-c:a', 'pcm_s16le', '-rf64', 'auto', str(temporary)]
        with tempfile.TemporaryFile() as diagnostics, subprocess.Popen(
            command, stdin=subprocess.DEVNULL, stderr=diagnostics, **child_process_options(),
        ) as process:
            while process.poll() is None:
                if cancelled():
                    process.kill()
                    raise RuntimeError('Playback preparation cancelled.')
                try:
                    process.wait(timeout=0.25)
                except subprocess.TimeoutExpired:
                    continue
            if process.returncode:
                diagnostics.seek(0)
                raise RuntimeError('The playback proxy could not be created. ' + diagnostics.read(4000).decode('utf-8', 'replace').strip())
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)
    return output


def waveform(path: Path, cache_dir: Path | None = None, progress=None, bins: int = 12000) -> dict:
    path = local_path(path).resolve()
    if not 1 <= bins <= 500_000:
        raise ValueError('The waveform needs between 1 and 500,000 bins.')
    length = duration_ms(path)
    stat = path.stat()
    key = hashlib.sha256(f'{path}|{stat.st_size}|{stat.st_mtime_ns}|{bins}|1'.encode()).hexdigest()
    cached = Path(cache_dir) / f'waveform-{key}.json' if cache_dir else None
    if cached and cached.is_file():
        try:
            return json.loads(cached.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            pass
    rate = 8000
    total = max(1, round(length * rate / 1000))
    samples_per_bin = max(1, -(total // -bins))
    peaks = []
    count = 0
    command = [media_tool('ffmpeg'), '-nostdin', '-hide_banner', '-v', 'error', *input_options(path),
               '-map', '0:a:0', '-ac', '1', '-ar', str(rate), '-f', 'f32le', 'pipe:1']
    with tempfile.TemporaryFile() as diagnostics, subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=diagnostics, **child_process_options(),
    ) as process:
        block_size = samples_per_bin * 4
        try:
            while raw := process.stdout.read(block_size):
                values = array('f')
                values.frombytes(raw)
                if sys.byteorder != 'little':
                    values.byteswap()
                peaks.append(round(min(1.0, max(abs(value) for value in values)), 5))
                count += len(values)
                if progress and len(peaks) % 200 == 0:
                    progress(min(0.99, count / total), 'Extracting waveform')
        finally:
            if sys.exc_info()[0] is not None and process.poll() is None:
                process.kill()
        if process.wait():
            diagnostics.seek(0)
            raise RuntimeError('Waveform extraction failed. ' + diagnostics.read(4000).decode('utf-8', 'replace'))
    if not peaks:
        raise ValueError('The media contains no decodable audio.')
    result = {'duration_ms': length, 'peaks': peaks, 'sample_rate': rate, 'samples_per_bin': samples_per_bin}
    if cached:
        cached.parent.mkdir(parents=True, exist_ok=True)
        write_json(cached, result)
    return result
