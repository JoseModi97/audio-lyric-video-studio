"""Versioned projects and subtitle interchange."""

from __future__ import annotations

import csv
from collections import defaultdict, deque
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import uuid


PROJECT_NAME = 'project.lyric.json'
PROJECT_VERSION = 1
MARKER_PROJECT_VERSION = 2
ADLIB_PROJECT_VERSION = 3
HISTORY_LIMIT = 30
TIMING_LINE = re.compile(r'^\s*(\S+)\s*-->\s*(\S+)(?:\s+.*)?$')
CLOCK = re.compile(r'(?:(\d+):)?([0-5]?\d):([0-5]\d)[,.](\d{3})')


@dataclass(frozen=True)
class WordTiming:
    start_ms: int
    end_ms: int
    text: str
    confidence: float | None = None
    reference_index: int | None = None
    estimated: bool = False


@dataclass(frozen=True)
class Cue:
    start_ms: int
    end_ms: int
    text: str
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    words: list[WordTiming] = field(default_factory=list)
    confidence: float | None = None
    detected_text: str = ''
    reference_text: str = ''
    alignment_status: str = ''
    section: str | None = None
    unmatched_reference: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        data = asdict(self)
        for word in data['words']:
            if word['reference_index'] is None:
                word.pop('reference_index')
            if not word['estimated']:
                word.pop('estimated')
        return data

    @classmethod
    def from_dict(cls, value: dict) -> Cue:
        data = dict(value)
        data['words'] = [WordTiming(**word) for word in data.get('words', [])]
        return cls(**data)


def validate_cues(cues: list[Cue]) -> list[Cue]:
    ids = set()
    for cue in cues:
        if type(cue.start_ms) is not int or type(cue.end_ms) is not int or cue.start_ms < 0 or cue.end_ms <= cue.start_ms:
            raise ValueError('Each cue needs a nonnegative start and an end after its start.')
        if not isinstance(cue.text, str) or not cue.id or cue.id in ids:
            raise ValueError('Each cue needs text and a unique identifier.')
        ids.add(cue.id)
    return sorted(cues, key=lambda cue: (cue.start_ms, cue.end_ms))


def _atomic_write(path: Path, contents: str) -> None:
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', newline='', dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(contents)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def write_json(path: Path, data: object) -> None:
    _atomic_write(Path(path), json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + '\n')


def read_cues(path: Path) -> list[Cue]:
    return validate_cues([Cue.from_dict(item) for item in json.loads(Path(path).read_text(encoding='utf-8'))])


def media_digest(path: Path) -> str:
    with path.open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def local_path(path: Path) -> Path:
    path = Path(path).absolute()
    if os.name == 'nt':
        import ctypes

        if path.drive.startswith('\\\\') or ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(path.anchor)) == 4:
            raise ValueError('Choose a file on this PC. Network shares and mapped network drives are unavailable in offline projects.')
    return path


def verify_media(path: Path, expected_hash: str = '') -> Path:
    path = local_path(path)
    if not path.is_file():
        raise FileNotFoundError('The original media is missing. Use Relink Media to locate it.')
    if expected_hash and media_digest(path) != expected_hash:
        raise ValueError('The original media has changed. Use Relink Media to locate the original file.')
    return path


@contextmanager
def _save_lock(root: Path):
    with (root / '.project.lock').open('a+b') as guard:
        try:
            if os.name == 'nt':
                import msvcrt

                guard.seek(0)
                msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(guard.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise OSError('Another Studio window is saving this project. Try again in a moment.') from error
        yield


@dataclass(frozen=True)
class _CaptionState:
    cues: list[Cue]
    adlibs: list[Cue]

    def to_json(self, include_adlibs: bool) -> dict | list:
        cues = [cue.to_dict() for cue in self.cues]
        if include_adlibs:
            return {'cues': cues, 'adlibs': [cue.to_dict() for cue in self.adlibs]}
        return cues

    @classmethod
    def from_json(cls, state: dict | list) -> _CaptionState:
        if isinstance(state, list):
            state = {'cues': state}
        return cls(
            validate_cues([Cue.from_dict(cue) for cue in state['cues']]),
            validate_cues([Cue.from_dict(cue) for cue in state.get('adlibs', [])]),
        )


@dataclass
class Project:
    root: Path
    name: str
    media_path: Path
    media_hash: str
    cues: list[Cue] = field(default_factory=list)
    style: dict = field(default_factory=dict)
    export: dict = field(default_factory=dict)
    reference_text: str = ''
    cache_references: dict = field(default_factory=dict)
    word_markers: list[Cue] | None = None
    adlibs: list[Cue] = field(default_factory=list)
    _undo: list[_CaptionState] = field(default_factory=list, repr=False)
    _redo: list[_CaptionState] = field(default_factory=list, repr=False)
    _file: Path | None = field(default=None, repr=False)
    _file_revision: str | None = field(default=None, repr=False)

    @property
    def file(self) -> Path:
        return self._file or self.root / PROJECT_NAME

    @property
    def cache_dir(self) -> Path:
        return self.root / 'cache'

    @property
    def exports_dir(self) -> Path:
        return self.root / 'exports'

    def save(self) -> None:
        if self._file_revision is not None and not self.file.is_file():
            raise OSError('This project file changed in another window. Reopen it before saving further changes.')
        include_adlibs = bool(self.adlibs or any(entry.adlibs for entry in [*self._undo, *self._redo]))
        version = MARKER_PROJECT_VERSION if self.word_markers is not None else PROJECT_VERSION
        state = {
            # Older Studio builds must not silently discard edits to these tracks on save.
            'version': ADLIB_PROJECT_VERSION if include_adlibs else version,
            'name': self.name,
            'media_path': str(self.media_path),
            'media_hash': self.media_hash,
            'reference_text': self.reference_text,
            'style': self.style,
            'export': self.export,
            'cache_references': self.cache_references,
            'cues': [cue.to_dict() for cue in self.cues],
            'undo': [entry.to_json(include_adlibs) for entry in self._undo],
            'redo': [entry.to_json(include_adlibs) for entry in self._redo],
        }
        if include_adlibs:
            state['adlibs'] = [cue.to_dict() for cue in self.adlibs]
        if self.word_markers is not None:
            state['word_markers'] = [marker.to_dict() for marker in self.word_markers]
        contents = json.dumps(state, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
        with _save_lock(self.root):
            current = media_digest(self.file) if self.file.is_file() else None
            if current != self._file_revision:
                raise OSError('This project file changed in another window. Reopen it before saving further changes.')
            self.cache_dir.mkdir(exist_ok=True)
            self.exports_dir.mkdir(exist_ok=True)
            _atomic_write(self.file, contents)
            self._file_revision = hashlib.sha256(contents.encode('utf-8')).hexdigest()

    def relink(self, path: Path) -> None:
        path = local_path(path).resolve(strict=True)
        if not path.is_file() or (self.media_hash and media_digest(path) != self.media_hash):
            raise ValueError('The selected file does not match the original media. Choose the original file.')
        previous = self.media_path
        self.media_path = path
        try:
            self.save()
        except (OSError, ValueError):
            self.media_path = previous
            raise

    def replace_cues(self, cues: list[Cue], record: bool = True, *, adlibs: list[Cue] | None = None) -> None:
        cues = validate_cues(list(cues))
        adlibs = self.adlibs if adlibs is None else validate_cues(list(adlibs))
        if cues == self.cues and adlibs == self.adlibs:
            return
        if record:
            self._undo.append(_CaptionState(self.cues, self.adlibs))
            del self._undo[:-HISTORY_LIMIT]
        self._redo.clear()
        self.cues = cues
        self.adlibs = adlibs

    def import_cues(self, cues: list[Cue]) -> None:
        existing = defaultdict(deque)
        for cue in self.cues:
            existing[_cue_signature(cue)].append(cue)
        used = set()
        merged = []
        for cue in cues:
            matches = existing[_cue_signature(cue)]
            match = matches.popleft() if matches else cue
            if match.id in used:
                match = replace(match, id=str(uuid.uuid4()))
            used.add(match.id)
            merged.append(match)
        self.replace_cues(merged)

    @property
    def can_undo(self) -> bool:
        return bool(self._undo)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo)

    def undo(self) -> bool:
        if not self._undo:
            return False
        self._redo.append(_CaptionState(self.cues, self.adlibs))
        previous = self._undo.pop()
        self.cues, self.adlibs = previous.cues, previous.adlibs
        return True

    def redo(self) -> bool:
        if not self._redo:
            return False
        self._undo.append(_CaptionState(self.cues, self.adlibs))
        following = self._redo.pop()
        self.cues, self.adlibs = following.cues, following.adlibs
        return True


def create_project(root: Path, media_path: Path, name: str | None = None) -> Project:
    root = local_path(root).resolve()
    media_path = local_path(media_path).resolve(strict=True)
    if not media_path.is_file():
        raise ValueError('Choose an audio or video file.')
    if (root / PROJECT_NAME).exists():
        raise FileExistsError('This folder already contains an Audio & Lyric Video Studio project.')
    digest = media_digest(media_path)
    root.mkdir(parents=True, exist_ok=True)
    project = Project(root, name or media_path.stem, media_path, digest)
    project.save()
    return project


def load_project(file: Path) -> Project:
    file = local_path(file).resolve(strict=True)
    raw = file.read_bytes()
    data = json.loads(raw.decode('utf-8-sig'))
    if data.get('version') not in (PROJECT_VERSION, MARKER_PROJECT_VERSION, ADLIB_PROJECT_VERSION):
        raise ValueError('This project uses an unsupported file version.')
    media_path = Path(data['media_path'])
    if not media_path.is_absolute():
        media_path = file.parent / media_path
    style = data.get('style', {})
    if style.get('preset') == 'karaoke':
        style['preset'] = 'centered'
    if artwork := style.get('artwork'):
        style['artwork'] = str(local_path(file.parent / artwork))
    markers = None
    if (stored_markers := data.get('word_markers')) is not None:
        from .word_markers import normalize_word_markers

        markers = normalize_word_markers(Cue.from_dict(item) for item in stored_markers)
    captions = _CaptionState.from_json({'cues': data.get('cues', []), 'adlibs': data.get('adlibs', [])})
    return Project(
        root=file.parent, name=data['name'], media_path=local_path(media_path), media_hash=data['media_hash'],
        cues=captions.cues, adlibs=captions.adlibs,
        style=style, export=data.get('export', {}), reference_text=data.get('reference_text', ''),
        cache_references=data.get('cache_references', {}),
        word_markers=markers,
        _undo=[_CaptionState.from_json(state) for state in data.get('undo', [])[-HISTORY_LIMIT:]],
        _redo=[_CaptionState.from_json(state) for state in data.get('redo', [])[-HISTORY_LIMIT:]],
        _file=file, _file_revision=hashlib.sha256(raw).hexdigest(),
    )


@dataclass(frozen=True)
class ProjectDeletion:
    name: str
    file: Path
    root: Path
    managed_paths: tuple[Path, ...]
    retained_paths: tuple[Path, ...]
    _revision: str = field(repr=False)
    _shared: bool = field(repr=False)


def _is_link(info: os.stat_result) -> bool:
    attributes = getattr(info, 'st_file_attributes', 0)
    return stat.S_ISLNK(info.st_mode) or bool(attributes & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0))


def _looks_like_project(path: Path) -> bool:
    if path.name.lower() == PROJECT_NAME or path.suffix.lower() == '.alsproject':
        return True
    if path.suffix.lower() != '.json' or not path.is_file():
        return False
    try:
        with path.open(encoding='utf-8-sig') as stream:
            data = json.load(stream)
    except (UnicodeError, ValueError):
        return False
    return isinstance(data, dict) and {'version', 'name', 'media_path', 'media_hash'} <= data.keys()


def _contains_protected_data(folder: Path, protected: tuple[Path, ...]) -> bool:
    if any(path.is_relative_to(folder) for path in protected):
        return True
    if folder.resolve(strict=True) != folder or _is_link(folder.lstat()):
        return True
    for entry in folder.iterdir():
        metadata = entry.lstat()
        if _is_link(metadata) or _looks_like_project(entry):
            return True
        if stat.S_ISDIR(metadata.st_mode) and _contains_protected_data(entry, ()):
            return True
    return False


def plan_project_deletion(file: Path) -> ProjectDeletion:
    """Validate the exact local project and identify its disposable workspace paths."""
    file = local_path(file)
    metadata = file.lstat()
    if _is_link(metadata) or not stat.S_ISREG(metadata.st_mode) or file.resolve(strict=True) != file:
        raise ValueError('Choose the original local project file to delete it.')
    try:
        project = load_project(file)
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError('This file is not a readable Studio project.') from error
    lock = project.root / '.project.lock'
    if lock.is_symlink() or (lock.exists() and (_is_link(lock.lstat()) or not lock.is_file())):
        raise ValueError('The project lock is not a regular local file.')
    shared = any(
        path != file and not _is_link(path.lstat()) and path.is_file() and _looks_like_project(path)
        for path in project.root.iterdir()
    )
    protected = [project.media_path.resolve()]
    if artwork := project.style.get('artwork'):
        protected.append(Path(artwork).resolve())
    managed = []
    retained = []
    for folder in (project.cache_dir, project.exports_dir):
        try:
            metadata = folder.lstat()
        except FileNotFoundError:
            continue
        if (shared or project.root == Path(project.root.anchor) or _is_link(metadata)
                or not stat.S_ISDIR(metadata.st_mode) or _contains_protected_data(folder, tuple(protected))):
            retained.append(folder)
        else:
            managed.append(folder)
    return ProjectDeletion(project.name, file, project.root, tuple(managed), tuple(retained), project._file_revision, shared)


def delete_project(plan: ProjectDeletion) -> None:
    """Delete the confirmed manifest and its managed directories. Keep the manifest until cleanup succeeds."""
    # Check the target before opening a lock in its directory. Recheck under the
    # lock so a Studio save cannot change scope after the user confirms deletion.
    if plan_project_deletion(plan.file) != plan:
        raise OSError('This project changed. Review it and confirm deletion again.')
    with _save_lock(plan.root):
        if plan_project_deletion(plan.file) != plan:
            raise OSError('This project changed. Review it and confirm deletion again.')
        for folder in plan.managed_paths:
            if folder.parent != plan.root or _contains_protected_data(folder, ()):
                raise OSError('The project folders changed. Review them and confirm deletion again.')
            shutil.rmtree(folder)
        plan.file.unlink()

    if not plan._shared:
        try:
            (plan.root / '.project.lock').unlink(missing_ok=True)
            plan.root.rmdir()
        except OSError:
            # Files outside the confirmed scope can keep the parent directory in use.
            pass


def _parse_time(value: str) -> int:
    match = CLOCK.fullmatch(value)
    if match is None:
        raise ValueError(f'Invalid subtitle timestamp {value!r}.')
    hours, minutes, seconds, milliseconds = (int(part or 0) for part in match.groups())
    return (((hours * 60) + minutes) * 60 + seconds) * 1000 + milliseconds


def format_time(value: int, decimal: str = ',') -> str:
    seconds, milliseconds = divmod(value, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f'{hours:02d}:{minutes:02d}:{seconds:02d}{decimal}{milliseconds:03d}'


def import_subtitles(path: Path) -> list[Cue]:
    path = local_path(path)
    try:
        text = path.read_text(encoding='utf-8-sig')
    except UnicodeDecodeError:
        with path.open('rb') as source:
            bom = source.read(2)
        text = path.read_text(encoding='utf-16' if bom in (b'\xff\xfe', b'\xfe\xff') else 'cp1252')
    cues = []
    for block in re.split(r'\n[ \t]*\n', text.strip()):
        lines = block.splitlines()
        if not lines or lines[0].startswith(('WEBVTT', 'NOTE', 'STYLE', 'REGION')):
            continue
        for index, line in enumerate(lines[:2]):
            timing = TIMING_LINE.fullmatch(line)
            if timing is not None:
                break
        else:
            raise ValueError('A subtitle block is missing a start and end time.')
        start, end = map(_parse_time, timing.groups())
        cues.append(Cue(start, end, '\n'.join(lines[index + 1:]), alignment_status='imported'))
    cues = validate_cues(cues)
    if path.suffix.lower() == '.srt' and (sidecar := subtitle_metadata_path(path)).is_file():
        try:
            metadata = json.loads(sidecar.read_text(encoding='utf-8'))
            original = validate_cues([Cue.from_dict(cue) for cue in metadata['cues']])
            if metadata['version'] == 1 and list(map(_cue_signature, original)) == list(map(_cue_signature, cues)):
                return original
        except (OSError, KeyError, TypeError, ValueError):
            pass
    return cues


def _caption_text(text: str) -> str:
    return '\n'.join(line for line in text.splitlines() if line.strip()).strip()


def _cue_signature(cue: Cue) -> tuple[int, int, str]:
    return cue.start_ms, cue.end_ms, _caption_text(cue.text)


def subtitle_metadata_path(path: Path) -> Path:
    return path.with_name(path.name + '.lyric.json')


def export_subtitles(cues: list[Cue], path: Path, *, include_metadata: bool = False) -> None:
    path = local_path(path)
    cues = validate_cues(list(cues))
    kind = path.suffix.lower()
    if kind in ('.srt', '.vtt'):
        decimal = ',' if kind == '.srt' else '.'
        blocks = []
        for number, cue in enumerate(cues, 1):
            timing = f'{format_time(cue.start_ms, decimal)} --> {format_time(cue.end_ms, decimal)}'
            text = _caption_text(cue.text)
            blocks.append(f'{number}\n{timing}\n{text}')
        result = ('WEBVTT\n\n' if kind == '.vtt' else '') + '\n\n'.join(blocks) + '\n'
    elif kind == '.txt':
        result = '\n'.join(cue.text for cue in cues) + '\n'
    elif kind == '.csv':
        buffer = io.StringIO(newline='')
        writer = csv.writer(buffer)
        writer.writerow(['start_ms', 'end_ms', 'text', 'confidence', 'alignment_status'])
        def safe_cell(value: str) -> str:
            # Text such as lyrics beginning with '=' should stay text in spreadsheet software.
            return "'" + value if value.lstrip().startswith(('=', '+', '-', '@')) else value
        writer.writerows([
            cue.start_ms, cue.end_ms, safe_cell(cue.text), cue.confidence, safe_cell(cue.alignment_status),
        ] for cue in cues)
        result = buffer.getvalue()
    else:
        raise ValueError('Choose SRT, VTT, TXT, or CSV for subtitle export.')
    _atomic_write(path, result)
    if kind == '.srt' and include_metadata:
        write_json(subtitle_metadata_path(path), {'version': 1, 'cues': [cue.to_dict() for cue in cues]})
