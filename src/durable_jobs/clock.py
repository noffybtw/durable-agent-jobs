"""Time source. Every decision that depends on time takes a clock, so tests never sleep."""

from __future__ import annotations

import datetime as dt
import time
from typing import Protocol

ISO = "%Y-%m-%dT%H:%M:%SZ"


class Clock(Protocol):
    def now(self) -> float: ...


class SystemClock:
    def now(self) -> float:
        return time.time()


class FakeClock:
    """A clock that moves only when told to."""

    def __init__(self, start: float) -> None:
        self.t = float(start)

    def now(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


def iso(t: float) -> str:
    """UTC timestamp with whole seconds; state files store time only in this form."""
    return dt.datetime.fromtimestamp(int(t), dt.UTC).strftime(ISO)


def parse_iso(text: str) -> float:
    return dt.datetime.strptime(text, ISO).replace(tzinfo=dt.UTC).timestamp()
