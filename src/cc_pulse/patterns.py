"""Sequence patterns shared by the report hints and the guard hook.

A step is ``(category, failed)``, in the order the calls finished.
"""

from __future__ import annotations

from collections.abc import Iterable

from .rules import EDITS

Step = tuple[str, bool]


def analysis_streaks(steps: Iterable[Step]) -> tuple[int, int]:
    """Return ``(longest, current)`` runs of analysis steps.

    Unclassified steps neither extend nor break a run; anything else ends it.
    """
    longest = current = 0
    for category, _ in steps:
        if category == "analysis":
            current += 1
            longest = max(longest, current)
        elif category != "other":
            current = 0
    return longest, current


def fix_loops(steps: Iterable[Step]) -> tuple[int, int]:
    """Return ``(longest, current)`` runs of edit -> failed check cycles.

    A passing check ends the run. Several edits before one check are one cycle.
    """
    longest = current = 0
    edited = False
    for category, failed in steps:
        if category in EDITS:
            edited = True
        elif category == "testing":
            if not failed:
                current = 0
            elif edited:
                current += 1
                longest = max(longest, current)
            edited = False
    return longest, current
