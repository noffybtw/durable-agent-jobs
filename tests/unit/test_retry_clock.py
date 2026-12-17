from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from durable_jobs.clock import FakeClock, iso, parse_iso
from durable_jobs.retry import (
    FAST_STEP,
    FAST_WINDOW,
    GIVE_UP_AFTER,
    SLOW_STEP,
    given_up,
    next_attempt,
    schedule,
)

MIN, HOUR = 60, 3600


def test_iso_round_trip_in_whole_seconds():
    t = parse_iso("2026-03-04T05:06:07Z")
    assert iso(t) == "2026-03-04T05:06:07Z"
    assert iso(t + 0.9) == "2026-03-04T05:06:07Z"


def test_fake_clock_moves_only_when_told():
    c = FakeClock(parse_iso("2026-01-01T00:00:00Z"))
    first = c.now()
    assert c.now() == first
    c.advance(90)
    assert c.now() - first == 90


def test_first_retry_is_a_quarter_hour_after_the_failure():
    assert next_attempt(0, 0) == 15 * MIN
    assert next_attempt(0, 14 * MIN) == 15 * MIN
    assert next_attempt(0, 15 * MIN) == 30 * MIN


def test_quarter_hour_steps_for_two_hours_then_hourly():
    offsets = schedule()
    fast = [o for o in offsets if o <= 2 * HOUR]
    assert fast == [k * 15 * MIN for k in range(1, 9)]
    assert offsets[len(fast)] == 3 * HOUR
    slow = offsets[len(fast) :]
    assert all(b - a == HOUR for a, b in zip(slow, slow[1:], strict=False))


def test_last_retry_is_at_48_hours_and_none_after():
    offsets = schedule()
    assert offsets[-1] == 48 * HOUR
    assert len(offsets) == 8 + 46
    assert next_attempt(0, 47 * HOUR + 59 * MIN) == 48 * HOUR
    assert next_attempt(0, 48 * HOUR) is None


def test_given_up_only_after_48_hours():
    assert not given_up(0, 48 * HOUR)
    assert given_up(0, 48 * HOUR + 1)
    assert not given_up(0, 47 * HOUR)


def test_a_clock_before_the_failure_gives_the_first_slot():
    assert next_attempt(10 * HOUR, 9 * HOUR) == 10 * HOUR + 15 * MIN


@given(
    first=st.integers(min_value=0, max_value=10**6),
    elapsed=st.integers(min_value=0, max_value=GIVE_UP_AFTER + 2 * HOUR),
)
def test_property_next_attempt_is_later_on_the_grid_and_within_48_hours(first, elapsed):
    now = first + elapsed
    nxt = next_attempt(first, now)
    if nxt is None:
        assert elapsed >= GIVE_UP_AFTER
        return
    assert now < nxt <= first + GIVE_UP_AFTER
    off = nxt - first
    assert off % FAST_STEP == 0 if off <= FAST_WINDOW else (off - FAST_WINDOW) % SLOW_STEP == 0
    assert nxt - now <= (FAST_STEP if elapsed < FAST_WINDOW else SLOW_STEP)
