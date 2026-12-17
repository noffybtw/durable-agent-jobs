"""Property: never two notifications for one job state, under any order of check, notify outcome,
timeout, a check that finds the job locked, and clock steps."""

from __future__ import annotations

import tempfile
from pathlib import Path

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from durable_jobs import jobs, store
from durable_jobs.clock import FakeClock
from durable_jobs.notify import ACCEPTED, DELIVERED, FAILED, TIMEOUT_AFTER_ACCEPT, Outcome
from durable_jobs.retry import FAST_STEP, GIVE_UP_AFTER
from tests.helpers import START, FakeUnits, finish, start_job, vanish

OUTCOMES = st.sampled_from([ACCEPTED, FAILED, TIMEOUT_AFTER_ACCEPT])
OPS = st.one_of(
    st.tuples(st.just("check")),
    st.tuples(st.just("check-while-locked"), st.integers(0, 1)),
    st.tuples(st.just("advance"), st.integers(1, 6 * 3600)),
    st.tuples(st.just("end"), st.integers(0, 1), st.sampled_from(["done", "failed", "lost"])),
)


class Recorder:
    def __init__(self, outcomes, clock):
        self.outcomes, self.clock = outcomes, clock
        self.calls: list[tuple[str, float, str]] = []

    def send(self, event):
        status = self.outcomes[len(self.calls) % len(self.outcomes)]
        self.calls.append((event["event_id"], self.clock.now(), status))
        return Outcome(status)


@settings(
    max_examples=120, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(ops=st.lists(OPS, max_size=40), outcomes=st.lists(OUTCOMES, min_size=1, max_size=8))
def test_property_one_delivery_per_job_state(tmp_path, ops, outcomes):
    clock = FakeClock(START)
    cfg = jobs.Config(Path(tempfile.mkdtemp(dir=tmp_path)), FakeUnits(), clock, python="python3")
    ids = [start_job(cfg), start_job(cfg)]
    rec = Recorder(outcomes, clock)
    for op in ops:
        if op[0] == "check":
            jobs.check(cfg, rec)
        elif op[0] == "check-while-locked":
            with store.job_lock(cfg.root / "jobs" / ids[op[1]]):
                jobs.check(cfg, rec)
        elif op[0] == "advance":
            clock.advance(op[1])
        elif store.read_json(cfg.root / "jobs" / ids[op[1]] / "result.json") is None:
            if op[2] == "lost":
                vanish(cfg, ids[op[1]])
            else:
                finish(cfg, ids[op[1]], 0 if op[2] == "done" else 1)
    # afterwards the receiver works again and checks run every hour for two days
    rec.outcomes = [ACCEPTED]
    for _ in range(50):
        jobs.check(cfg, rec)
        clock.advance(3600)

    by_event: dict[str, list[tuple[float, str]]] = {}
    for event_id, t, status in rec.calls:
        by_event.setdefault(event_id, []).append((t, status))
    for event_id, calls in by_event.items():
        delivered = [i for i, (_, s) in enumerate(calls) if s in DELIVERED]
        assert len(delivered) <= 1, event_id
        if delivered:
            assert delivered[0] == len(calls) - 1, f"{event_id}: called again after delivery"
        times = [t for t, _ in calls]
        assert all(b - a >= FAST_STEP for a, b in zip(times, times[1:], strict=False)), event_id
        assert times[-1] - times[0] <= GIVE_UP_AFTER, event_id
    for job_id in ids:
        res = store.read_json(cfg.root / "jobs" / job_id / "result.json")
        if res is None:
            continue
        calls = by_event.get(f"{job_id}:{res['state']}", [])
        n = store.read_json(cfg.root / "jobs" / job_id / "notify.json")
        assert n["status"] in ("sent", "gave-up")
        assert (n["status"] == "sent") == any(s in DELIVERED for _, s in calls)
        assert len(by_event) <= 2  # one event per job: a job has exactly one end
