"""Project/media importers."""
from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from bdf_studio.core.models import Note


def trim_overlapping_monophonic_notes(notes: Iterable[Note]) -> list[Note]:
    """Sort vocal notes chronologically and trim overlaps to satisfy monophonic track rules."""
    ordered = sorted(notes, key=lambda note: (note.start_ticks, note.pitch, note.id))
    for index in range(len(ordered) - 2, -1, -1):
        note = ordered[index]
        following = ordered[index + 1]
        if note.start_ticks + note.duration_ticks > following.start_ticks:
            note.duration_ticks = max(0, following.start_ticks - note.start_ticks)
    return [note for note in ordered if note.duration_ticks > 0]
