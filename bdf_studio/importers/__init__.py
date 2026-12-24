"""Project/media importers."""
from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from bdf_studio.core.models import Note


def trim_overlapping_monophonic_notes(notes: Iterable[Note]) -> list[Note]:
    """Sort vocal notes chronologically and trim overlaps to satisfy monophonic track rules."""
    ordered = sorted(notes, key=lambda note: (note.start_ticks, note.pitch, note.id))
    kept: list[Note] = []
    for index, note in enumerate(ordered):
        if index + 1 < len(ordered):
            following = ordered[index + 1]
            if note.start_ticks + note.duration_ticks > following.start_ticks:
                trimmed = following.start_ticks - note.start_ticks
                if trimmed <= 0:
                    continue
                note.duration_ticks = trimmed
        kept.append(note)
    return kept
