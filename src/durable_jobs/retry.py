"""Retry schedule for a failed notification, as a pure function of the first failure and now.

Attempts after the first failure: every 15 minutes for the first 2 hours, then every hour,
and none later than 48 hours after the first failure.
"""

from __future__ import annotations

import math

FAST_STEP = 15 * 60
FAST_WINDOW = 2 * 3600
SLOW_STEP = 3600
GIVE_UP_AFTER = 48 * 3600


def next_attempt(first_failure: float, now: float) -> float | None:
    """The first scheduled retry strictly after `now`, or None when the schedule has ended."""
    elapsed = max(0.0, now - first_failure)
    if elapsed < FAST_WINDOW:
        offset = (math.floor(elapsed / FAST_STEP) + 1) * FAST_STEP
    else:
        offset = FAST_WINDOW + (math.floor((elapsed - FAST_WINDOW) / SLOW_STEP) + 1) * SLOW_STEP
    if offset > GIVE_UP_AFTER:
        return None
    return first_failure + offset


def given_up(first_failure: float, due: float) -> bool:
    """True when the attempt due at `due` is past the schedule (a late check still makes the last
    slot's attempt)."""
    return due - first_failure > GIVE_UP_AFTER


def schedule() -> list[int]:
    """Every retry offset in seconds after the first failure (for docs and tests)."""
    out, t = [], 0.0
    while (nxt := next_attempt(0.0, t)) is not None:
        out.append(int(nxt))
        t = nxt
    return out
