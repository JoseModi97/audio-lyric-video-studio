"""Verify that the frozen executables contain the current application code."""

import marshal
from pathlib import Path
import sys

from PyInstaller.archive.readers import CArchiveReader


def verify(bundle: Path) -> None:
    root = Path(__file__).resolve().parent.parent
    stale = []
    for executable in ("AudioLyricVideoStudio.exe", "AudioLyricVideoStudioWorker.exe"):
        archive = CArchiveReader(str(bundle / executable))
        compressed = next(name for name in archive.toc if name.lower().endswith(".pyz"))
        python_archive = archive.open_embedded_archive(compressed)
        launcher = marshal.loads(archive.extract("launcher"))
        if launcher != compile((root / "launcher.py").read_bytes(), launcher.co_filename, "exec"):
            stale.append(f"{executable} launcher")
        for source in (root / "lyric_studio").rglob("*.py"):
            parts = source.relative_to(root).with_suffix("").parts
            module = ".".join(parts[:-1] if parts[-1] == "__init__" else parts)
            if module not in python_archive.toc:
                stale.append(f"{executable} missing {module}")
                continue
            frozen = python_archive.extract(module)
            current = compile(source.read_bytes(), frozen.co_filename, "exec")
            if frozen != current:
                stale.append(f"{executable} stale {module}")
    if stale:
        raise RuntimeError("Frozen code differs from the source tree. Rebuild with stable source. " + ", ".join(stale))


if __name__ == "__main__":
    verify(Path(sys.argv[1]))
