from __future__ import annotations

import threading

import pytest

from durable_jobs import jobs, store
from durable_jobs.notify import ACCEPTED, FAILED, TIMEOUT_AFTER_ACCEPT, CommandNotifier
from durable_jobs.retry import schedule
from tests.helpers import BAD, ScriptedNotifier, finish, notify_state, start_job, vanish

MIN, HOUR = 60, 3600


def run_checks(cfg, notifier, clock, n, step):
    for _ in range(n):
        jobs.check(cfg, notifier)
        clock.advance(step)


def test_start_records_the_job_and_launches_the_wrapper(cfg, units):
    job_id = start_job(cfg, ["sh", "-c", "exit 3"], setenv={"FOO": "1"}, max_runtime=60)
    job = store.read_json(cfg.root / "jobs" / job_id / "job.json")
    assert job["launched"] is True and job["argv"] == ["sh", "-c", "exit 3"]
    assert job["env_names"] == ["FOO"] and "1" not in str(job["env_names"])
    (call,) = units.started
    assert call["unit"] == "daj-" + job_id
    assert call["argv"][-2:] == ["_run", str(cfg.root / "jobs" / job_id)]
    assert call["max_runtime"] == 60


def test_failed_start_is_recorded_and_never_notified(cfg, units):
    units.start_error = "Failed to connect to bus: No medium found"
    with pytest.raises(jobs.JobError, match="not started"):
        start_job(cfg)
    (d,) = store.list_jobs(cfg.root)
    assert store.read_json(d / "result.json")["state"] == jobs.START_FAILED
    n = ScriptedNotifier()
    jobs.check(cfg, n)
    assert n.events == []


def test_running_job_is_not_notified(cfg, clock):
    start_job(cfg)
    n = ScriptedNotifier()
    run_checks(cfg, n, clock, 3, 10 * MIN)
    assert n.events == []


@pytest.mark.parametrize(("code", "state"), [(0, "done"), (3, "failed")])
def test_ended_job_is_notified_once(cfg, clock, code, state):
    job_id = start_job(cfg)
    finish(cfg, job_id, code)
    n = ScriptedNotifier(ACCEPTED)
    run_checks(cfg, n, clock, 6, HOUR)
    (event,) = n.events
    assert event["state"] == state and event["exit_code"] == code
    assert event["event_id"] == f"{job_id}:{state}"
    assert notify_state(cfg, job_id)["status"] == "sent"


def test_bad_sample_2_vanished_unit_becomes_lost_with_one_wake(cfg, clock):
    job_id = start_job(cfg)
    vanish(cfg, job_id)
    n = ScriptedNotifier(ACCEPTED)
    lines, _ = jobs.check(cfg, n)
    assert any("lost" in ln for ln in lines)
    run_checks(cfg, n, clock, 5, HOUR)
    (event,) = n.events
    assert event["state"] == "lost" and event["exit_code"] is None


def test_unit_state_unknown_never_marks_a_job_lost(cfg, units):
    job_id = start_job(cfg)
    units.alive.clear()
    units.status_error = "Failed to connect to bus: No medium found"
    n = ScriptedNotifier()
    lines, problems = jobs.check(cfg, n)
    assert problems == 1 and "left as it was" in lines[0]
    assert store.read_json(cfg.root / "jobs" / job_id / "result.json") is None
    assert n.events == []


def test_result_written_while_check_looks_is_not_lost(cfg, units, monkeypatch):
    job_id = start_job(cfg)
    real = units.status

    def status_then_finish(unit):
        finish(cfg, job_id, 0)  # the wrapper writes its result as the unit ends
        return real(unit)

    monkeypatch.setattr(units, "status", status_then_finish)
    n = ScriptedNotifier()
    monkeypatch.setattr(store, "job_lock", _no_lock)
    lines, _ = jobs.check(cfg, n)
    assert [e["state"] for e in n.events] == ["done"]
    assert not any("lost" in ln for ln in lines)


class _no_lock:
    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_bad_sample_1_accepted_but_slow_notify_is_never_repeated(cfg, clock):
    job_id = start_job(cfg)
    finish(cfg, job_id, 0)
    n = ScriptedNotifier(TIMEOUT_AFTER_ACCEPT, ACCEPTED)
    run_checks(cfg, n, clock, 20, 15 * MIN)
    assert len(n.events) == 1
    st = notify_state(cfg, job_id)
    assert st["status"] == "sent" and st["outcome"] == TIMEOUT_AFTER_ACCEPT


def test_bad_sample_1_accepted_but_slow_command_notifier_is_woken_once(cfg, clock, tmp_path):
    job_id = start_job(cfg)
    finish(cfg, job_id, 0)
    calls = tmp_path / "calls.txt"
    n = CommandNotifier(["sh", str(BAD / "notify_accepts_then_hangs.sh"), str(calls)], timeout=1)
    for _ in range(4):
        jobs.check(cfg, n)
        clock.advance(HOUR)
    assert calls.read_text().splitlines() == ["call"]
    assert notify_state(cfg, job_id)["outcome"] == TIMEOUT_AFTER_ACCEPT


def test_failed_notify_is_retried_on_the_schedule_not_before(cfg, clock):
    job_id = start_job(cfg)
    finish(cfg, job_id, 0)
    n = ScriptedNotifier(FAILED, FAILED, ACCEPTED)
    jobs.check(cfg, n)
    clock.advance(14 * MIN)
    jobs.check(cfg, n)
    assert len(n.events) == 1
    clock.advance(1 * MIN)
    jobs.check(cfg, n)
    assert len(n.events) == 2  # exactly a quarter hour after the failure
    clock.advance(15 * MIN)
    jobs.check(cfg, n)
    run_checks(cfg, n, clock, 5, HOUR)
    assert [e["attempt"] for e in n.events] == [1, 2, 3]
    assert notify_state(cfg, job_id)["status"] == "sent"


def test_notify_that_always_fails_gives_up_at_48_hours(cfg, clock):
    job_id = start_job(cfg)
    finish(cfg, job_id, 1)
    n = ScriptedNotifier(FAILED)
    run_checks(cfg, n, clock, 60 * 4, 15 * MIN)
    assert len(n.events) == 1 + len(schedule())
    st = notify_state(cfg, job_id)
    assert st["status"] == "gave-up"
    assert st["first_failure_at"] == "2026-01-01T00:00:00Z"
    assert n.events[-1]["attempt"] == 55


def test_a_check_after_a_long_outage_gives_up_without_calling(cfg, clock):
    job_id = start_job(cfg)
    finish(cfg, job_id, 0)
    n = ScriptedNotifier(FAILED)
    jobs.check(cfg, n)
    clock.advance(49 * HOUR)
    lines, _ = jobs.check(cfg, n)
    assert len(n.events) == 1 and "gave up" in lines[0]
    assert notify_state(cfg, job_id)["status"] == "gave-up"


def test_bad_sample_3_check_finds_the_job_locked_and_sends_nothing(cfg, clock):
    job_id = start_job(cfg)
    finish(cfg, job_id, 0)
    d = cfg.root / "jobs" / job_id
    held, release = threading.Event(), threading.Event()

    def other_check():
        with store.job_lock(d):
            held.set()
            release.wait(10)

    t = threading.Thread(target=other_check)
    t.start()
    held.wait(10)
    n = ScriptedNotifier(ACCEPTED)
    try:
        lines, _ = jobs.check(cfg, n)
    finally:
        release.set()
        t.join()
    assert n.events == [] and "busy" in lines[0]
    jobs.check(cfg, n)
    assert len(n.events) == 1


def test_check_killed_during_notify_retries_on_the_schedule_not_at_once(cfg, clock):
    job_id = start_job(cfg)
    finish(cfg, job_id, 0)

    class Dies:
        def send(self, event):
            raise KeyboardInterrupt  # the process ends in the middle of the call

    with pytest.raises(KeyboardInterrupt):
        jobs.check(cfg, Dies())
    assert notify_state(cfg, job_id)["status"] == "sending"
    n = ScriptedNotifier(ACCEPTED)
    jobs.check(cfg, n)
    clock.advance(10 * MIN)
    jobs.check(cfg, n)
    assert n.events == []
    clock.advance(5 * MIN)
    jobs.check(cfg, n)
    assert len(n.events) == 1 and n.events[0]["attempt"] == 2
    assert notify_state(cfg, job_id)["interrupted"] == 1


def test_stop_marks_stopped_first_then_stops_the_unit(cfg, units, clock):
    job_id = start_job(cfg)
    assert jobs.stop(cfg, job_id) == f"{job_id}: stopped"
    assert units.stopped == ["daj-" + job_id]
    finish(cfg, job_id, -15)  # the wrapper, terminated by the stop, must not overwrite it
    n = ScriptedNotifier()
    run_checks(cfg, n, clock, 3, HOUR)
    assert [e["state"] for e in n.events] == ["stopped"]
    assert jobs.stop(cfg, job_id) == f"{job_id}: already stopped"


def test_unknown_or_malformed_job_id_is_a_job_error(cfg):
    with pytest.raises(jobs.JobError, match="no such job"):
        jobs.stop(cfg, "20260101-000000-abcdef")
    with pytest.raises(jobs.JobError, match="not a job id"):
        jobs.status(cfg, "../../etc")


def test_corrupt_state_of_one_job_does_not_stop_the_others(cfg, clock):
    bad, good = start_job(cfg), start_job(cfg)
    finish(cfg, bad, 0)
    finish(cfg, good, 0)
    truncated = (BAD / "result_truncated.json").read_text()
    (cfg.root / "jobs" / bad / "result.json").write_text(truncated)
    n = ScriptedNotifier()
    lines, problems = jobs.check(cfg, n)
    assert problems == 1 and any("state unreadable" in ln for ln in lines)
    assert [e["job_id"] for e in n.events] == [good]


def test_event_carries_the_log_tail(cfg):
    job_id = start_job(cfg)
    d = cfg.root / "jobs" / job_id
    (d / "out.log").write_text("".join(f"line {i}\n" for i in range(30)))
    finish(cfg, job_id, 0)
    n = ScriptedNotifier()
    jobs.check(cfg, n)
    assert n.events[0]["log_tail"] == [f"line {i}" for i in range(10, 30)]


def test_status_lists_state_and_notify_status(cfg, units, clock):
    running, ended = start_job(cfg), start_job(cfg)
    finish(cfg, ended, 2)
    jobs.check(cfg, ScriptedNotifier(FAILED))
    rows = {r["id"]: r for r in jobs.status(cfg)}
    assert rows[running]["state"] == "running" and rows[running]["notify"] == "-"
    assert rows[ended]["state"] == "failed" and rows[ended]["exit_code"] == 2
    assert rows[ended]["notify"] == "pending" and rows[ended]["next_try"] == "2026-01-01T00:15:00Z"
