from __future__ import annotations

import pytest

from durable_jobs import jobs
from durable_jobs.clock import FakeClock
from tests.helpers import START, FakeUnits


@pytest.fixture
def clock():
    return FakeClock(START)


@pytest.fixture
def units():
    return FakeUnits()


@pytest.fixture
def cfg(tmp_path, units, clock):
    return jobs.Config(root=tmp_path / "state", units=units, clock=clock, python="python3")
