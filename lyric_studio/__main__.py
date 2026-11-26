"""Desktop entry point and isolated processing worker."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

from .runtime import media_tool, resources_dir


def _emit(payload: dict) -> None:
    # JSON stays ASCII on any Windows pipe code page. Consumers decode the values as Unicode.
    print(json.dumps(payload, ensure_ascii=True), flush=True)


def _progress(value: float, message: str) -> None:
    _emit({'progress': value, 'message': message})


class WorkerCancelled(Exception):
    pass


def _cancelled(args) -> bool:
    return bool(args.cancel_file and args.cancel_file.is_file())


def _job_progress(args):
    def report(value: float, message: str) -> None:
        if _cancelled(args):
            raise WorkerCancelled('Processing cancelled.')
        _progress(value, message)
    return report


def _transcribe(args) -> None:
    from .media import duration_ms
    from .project import local_path, validate_cues, verify_media, write_json
    from .transcription import transcribe

    media_path = verify_media(args.media, args.expected_hash).resolve()
    reference_path = local_path(args.reference).resolve() if args.reference else None
    caption_path = local_path(args.output).resolve()
    adlib_path = local_path(args.adlibs_output).resolve() if args.adlibs_output else None
    for output_path, protected in (
        (caption_path, (media_path, reference_path)),
        (adlib_path, (media_path, reference_path, caption_path)),
    ):
        if output_path is None:
            continue
        for other_path in protected:
            if other_path and (output_path == other_path or (
                output_path.exists() and other_path.exists() and output_path.samefile(other_path)
            )):
                raise ValueError('Choose separate files for the audio, reference lyrics and transcription results.')
    duration_ms(media_path)
    reference = reference_path.read_text(encoding='utf-8-sig') if reference_path else ''

    def report(event: dict) -> None:
        _emit({**event, 'progress': event.get('fraction', event.get('progress', 0))})

    adlibs = [] if adlib_path else None
    cues = transcribe(media_path, model=args.model, device=args.device, language=args.language,
                      reference=reference, model_dir=args.model_dir, cache_dir=args.cache,
                      progress=report, profile=args.profile, cancelled=lambda: _cancelled(args),
                      adlibs_out=adlibs)
    captions = [cue.to_dict() for cue in validate_cues(cues)]
    if _cancelled(args):
        raise WorkerCancelled('Processing cancelled.')
    if adlib_path is not None:
        write_json(adlib_path, [cue.to_dict() for cue in validate_cues(adlibs)])
    write_json(caption_path, captions)
    _progress(1.0, 'Transcription ready')


def _waveform(args) -> None:
    from .media import playback_proxy, waveform
    from .project import local_path, verify_media, write_json

    report = _job_progress(args)
    report(0, 'Checking audio')
    verify_media(args.media, args.expected_hash)
    if args.proxy:
        proxy = local_path(args.proxy)
        if proxy.resolve() in (args.media.resolve(), args.output.resolve()) or (
            proxy.exists() and proxy.samefile(args.media)
        ):
            raise ValueError('Choose a playback proxy path separate from the original media and waveform.')
    result = waveform(args.media, args.cache, report, bins=args.bins, cancelled=lambda: _cancelled(args))
    report(0.99, 'Preparing the playback audio' if args.proxy else 'Saving waveform')
    write_json(args.output, result)
    if args.proxy:
        playback_proxy(args.media, proxy, lambda: _cancelled(args))
    report(1.0, 'Waveform ready')


def _export(args) -> None:
    from .exports import SUBTITLES, export_project
    from .project import load_project

    application = None
    if args.format not in SUBTITLES | {'black', 'typemonkey'}:
        if os.name != 'nt':
            os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        elif os.environ.get('QT_QPA_PLATFORM') == 'offscreen' and (windows := os.environ.get('SystemRoot')):
            os.environ.setdefault('QT_QPA_FONTDIR', str(Path(windows) / 'Fonts'))
        from PySide6.QtGui import QGuiApplication
        application = QGuiApplication(['Lyric Studio Render Worker'])
    project = load_project(args.project)
    report = _job_progress(args)
    report(0, 'Preparing export')
    export_project(project, args.output, args.format, args.width, args.height, args.fps, report,
                   include_alpha=args.include_alpha, include_metadata=args.metadata)
    if application:
        application.quit()


def _health(_args) -> None:
    from .transcription import runtime_capabilities

    _emit({'resources': str(resources_dir()), 'ffmpeg': media_tool('ffmpeg'), 'ffprobe': media_tool('ffprobe'),
           'capabilities': runtime_capabilities()})


def _worker_arguments(argv: list[str]) -> argparse.Namespace:
    from .exports import FORMATS

    parser = argparse.ArgumentParser(prog='lyric-studio worker')
    commands = parser.add_subparsers(required=True)
    transcription = commands.add_parser('transcribe')
    transcription.add_argument('--media', type=Path, required=True)
    transcription.add_argument('--output', type=Path, required=True)
    transcription.add_argument('--adlibs-output', type=Path)
    transcription.add_argument('--reference', type=Path)
    transcription.add_argument('--cache', type=Path)
    transcription.add_argument('--model-dir', type=Path)
    transcription.add_argument('--model', default='base')
    transcription.add_argument('--device', choices=['auto', 'cpu', 'cuda'], default='auto')
    transcription.add_argument('--language')
    transcription.add_argument('--profile', default='balanced')
    transcription.add_argument('--cancel-file', type=Path)
    transcription.add_argument('--expected-hash', default='')
    transcription.set_defaults(handler=_transcribe)

    audio_waveform = commands.add_parser('waveform')
    audio_waveform.add_argument('--media', type=Path, required=True)
    audio_waveform.add_argument('--output', type=Path, required=True)
    audio_waveform.add_argument('--cache', type=Path)
    audio_waveform.add_argument('--proxy', type=Path)
    audio_waveform.add_argument('--bins', type=int, default=12000)
    audio_waveform.add_argument('--cancel-file', type=Path)
    audio_waveform.add_argument('--expected-hash', default='')
    audio_waveform.set_defaults(handler=_waveform)

    export = commands.add_parser('export')
    export.add_argument('--project', type=Path, required=True)
    export.add_argument('--output', type=Path, required=True)
    export.add_argument('--format', choices=FORMATS, required=True)
    export.add_argument('--width', type=int, default=1920)
    export.add_argument('--height', type=int, default=1080)
    export.add_argument('--fps', type=float, default=30)
    export.add_argument('--include-alpha', action='store_true')
    export.add_argument('--metadata', action='store_true')
    export.add_argument('--cancel-file', type=Path)
    export.set_defaults(handler=_export)
    commands.add_parser('health').set_defaults(handler=_health)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ['--worker']:
        args = _worker_arguments(argv[1:])
        try:
            from .project import local_path

            for field in ('media', 'output', 'project', 'reference', 'cache', 'proxy', 'model_dir', 'cancel_file'):
                if path := getattr(args, field, None):
                    setattr(args, field, local_path(path))
            if getattr(args, 'output', None) and getattr(args, 'media', None):
                output, media = args.output, args.media
                if output.resolve() == media.resolve() or (output.exists() and media.exists() and output.samefile(media)):
                    raise ValueError('Choose an output path separate from the source audio.')
            args.handler(args)
        except (Exception, KeyboardInterrupt) as error:
            _emit({'error': str(error) or 'Processing cancelled.', 'message': str(error) or 'Processing cancelled.'})
            return 1
        return 0
    from .desktop import main as desktop_main

    return desktop_main(argv)


if __name__ == '__main__':
    raise SystemExit(main())
