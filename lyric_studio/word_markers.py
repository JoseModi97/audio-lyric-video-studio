"""Editable word markers shared by the project, preview, and exports."""

from collections.abc import Iterable, Sequence
from dataclasses import replace

from .alignment import _tokens
from .project import Cue, Project
from .word_captions import _caption_token, word_captions


def clamp_marker_start(markers: Sequence[Cue], index: int, start_ms: int, duration_ms: int) -> int:
    """Limit a timeline edit to the audio and keep the marker between its neighbors."""
    earliest = markers[index - 1].start_ms + 1 if index else 0
    latest = duration_ms - 1
    if index + 1 < len(markers):
        latest = min(latest, markers[index + 1].start_ms - 1)
    if earliest > latest:
        return markers[index].start_ms
    return max(earliest, min(start_ms, latest))


def normalize_word_markers(markers: Iterable[Cue], *, duration_ms: int = 0) -> list[Cue]:
    """Clean and order markers while retaining their IDs and available duration."""
    ordered = []
    starts = set()
    ids = set()
    for marker in markers:
        if type(marker.start_ms) is not int or type(marker.end_ms) is not int:
            raise ValueError('Word marker times must be in whole milliseconds.')
        if marker.start_ms < 0:
            raise ValueError('Word markers must start at or after zero.')
        if duration_ms > 0 and marker.start_ms >= duration_ms:
            raise ValueError('Each word marker must start before the end of the audio.')
        if marker.start_ms in starts:
            raise ValueError('Use a different start time for each word marker.')
        if not isinstance(marker.id, str) or not marker.id or marker.id in ids:
            raise ValueError('Each word marker needs a unique identifier.')
        if not isinstance(marker.text, str):
            raise ValueError('Enter exactly one word per marker.')
        labels = [
            label for token in _tokens(marker.text)
            if (label := _caption_token(marker.text[token.start:token.end]))
        ]
        if len(labels) != 1:
            raise ValueError('Enter exactly one word per marker.')
        starts.add(marker.start_ms)
        ids.add(marker.id)
        ordered.append(replace(marker, text=labels[0]))

    ordered.sort(key=lambda marker: marker.start_ms)
    result = []
    for index, marker in enumerate(ordered):
        end = max(marker.start_ms + 1, marker.end_ms)
        if index + 1 < len(ordered):
            end = min(end, ordered[index + 1].start_ms)
        if duration_ms > 0:
            end = min(end, duration_ms)
        result.append(replace(marker, end_ms=end))
    return result


def project_word_captions(project: Project) -> list[Cue]:
    """Use edited markers when present, otherwise derive them from line captions."""
    if project.word_markers is None:
        return word_captions(project.cues)
    return list(project.word_markers)
