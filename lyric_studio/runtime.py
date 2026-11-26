"""Locate bundled components and build commands for isolated workers."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys


def resources_dir() -> Path:
    frozen_root = getattr(sys, '_MEIPASS', None)
    if frozen_root:
        return Path(frozen_root) / 'runtime'
    if getattr(sys, 'frozen', False):
        return Path(sys.executable).parent / 'runtime'
    return Path(__file__).resolve().parent.parent / 'runtime'


def media_tool(name: str) -> str:
    executable = name + ('.exe' if os.name == 'nt' else '')
    bundled = resources_dir() / executable
    if bundled.is_file():
        return str(bundled)
    if not getattr(sys, 'frozen', False) and (found := shutil.which(name)):
        return found
    raise FileNotFoundError(f'{name} is missing. Reinstall Audio & Lyric Video Studio or repair its media tools.')


def worker_command(*args: str) -> list[str]:
    if getattr(sys, 'frozen', False):
        worker = Path(sys.executable).with_name('AudioLyricVideoStudioWorker.exe')
        prefix = [str(worker) if worker.is_file() else sys.executable]
    else:
        prefix = [sys.executable, '-m', 'lyric_studio']
    return [*prefix, '--worker', *map(str, args)]


def child_process_options() -> dict:
    return {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}
