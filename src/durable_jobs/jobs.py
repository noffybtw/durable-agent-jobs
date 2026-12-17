"""The job life cycle: start a unit, record how it ended, notify once per end.

A job ends in one of four states:
  done     the command exited with status 0
  failed   it exited non-zero or was killed by a signal it could see (SIGTERM, a runtime limit)
  stopped  `djobs stop` ended it
  lost     the unit is gone and the wrapper never wrote a result (SIGKILL, OOM kill, reboot)
`start-failed` marks a job whose unit never started; the caller got the error at once, so it is
not notified.
"""

from __future__ import annotations

import datetime as dt
import os
import re
import secrets
import signal
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from . import store
from .clock import Clock, SystemClock, iso, parse_iso
from .notify import DELIVERED, Notifier
from .retry import given_up, next_attempt
from .units import Units, UnitsError

DONE, FAILED, STOPPED, LOST, START_FAILED = "done", "failed", "stopped", "lost", "start-failed"
SENDING, SENT, PENDING, GAVE_UP = "sending", "sent", "pending", "gave-up"
JOB_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}")
LOG_TAIL_LINES = 20


class JobError(Exception):
    """A request that cannot be done; the message is one line."""


@dataclass
class Config:
    root: Path
    units: Units
    clock: Clock = field(default_factory=SystemClock)
    prefix: str = "daj-"
    python: str = sys.executable


# Keys this module reads from each state file, with their types. A file without one of them, or
# with another type, is unreadable state (StoreError) like a file that is not JSON.
JOB_KEYS = {"id": str, "name": str, "unit": str}
RUN_KEYS = JOB_KEYS | {"argv": list, "cwd": str}
RESULT_KEYS = {"state": str}
NOTIFY_KEYS = {"event_id": str, "status": str, "attempts": int, "next_at": str,
               "first_failure_at": (str, type(None))}  # fmt: skip
NOTIFY_TIMES = ("next_at", "first_failure_at", "last_attempt_at")


def read_state(path: Path, keys: Mapping[str, type | tuple[type, ...]]) -> dict | None:
    data = store.read_json(path)
    if data is None:
        return None
    for key, kind in keys.items():
        if key not in data or not isinstance(data[key], kind) or isinstance(data[key], bool):
            raise store.StoreError(f"{path.name}: {key!r} missing or of the wrong type")
    if path.name == "notify.json":
        for key in NOTIFY_TIMES:
            try:
                if data.get(key) is not None:
                    parse_iso(data[key])
            except (TypeError, ValueError):
                raise store.StoreError(f"{path.name}: {key!r} is not a time") from None
    return data


def _now(cfg: Config) -> float:
    """Whole seconds, so a time written to a state file reads back as the same value."""
    return float(int(cfg.clock.now()))


def new_job_id(clock: Clock) -> str:
    stamp = dt.datetime.fromtimestamp(int(clock.now()), dt.UTC).strftime("%Y%m%d-%H%M%S")
    return f"{stamp}-{secrets.token_hex(3)}"


def job_dir(cfg: Config, job_id: str) -> Path:
    if not JOB_ID.fullmatch(job_id):
        raise JobError(f"not a job id: {job_id!r}")
    path = cfg.root / "jobs" / job_id
    if not (path / "job.json").is_file():
        raise JobError(f"no such job: {job_id}")
    return path


def _result(state: str, now: float, *, exit_code=None, sig=None, detail="") -> dict:
    return {
        "state": state,
        "exit_code": exit_code,
        "signal": sig,
        "ended_at": iso(now),
        "detail": detail,
    }


# ---------- start / stop ----------


def start(
    cfg: Config,
    argv: Sequence[str],
    *,
    cwd: str,
    setenv: Mapping[str, str],
    name: str | None = None,
    max_runtime: int | None = None,
) -> str:
    if not argv:
        raise JobError("no command given after --")
    job_id, d = store.new_job_dir(cfg.root, lambda: new_job_id(cfg.clock))
    unit = cfg.prefix + job_id
    job = {
        "id": job_id,
        "name": name or Path(argv[0]).name,
        "argv": list(argv),
        "cwd": cwd,
        "unit": unit,
        "env_names": sorted(setenv),
        "max_runtime": max_runtime,
        "created_at": iso(_now(cfg)),
        "launched": False,
    }
    # The lock is held until the unit is recorded as launched, so a check running meanwhile skips
    # this job instead of calling it lost.
    with store.job_lock(d):
        store.write_json(d / "job.json", job)
        wrapper = [cfg.python, "-m", "durable_jobs", "_run", str(d)]
        try:
            cfg.units.start(unit, wrapper, cwd=cwd, setenv=setenv, max_runtime=max_runtime)
        except (UnitsError, ValueError) as exc:
            store.write_result_once(d, _result(START_FAILED, _now(cfg), detail=str(exc)))
            raise JobError(f"{job_id}: not started: {exc}") from None
        job.update(launched=True, launched_at=iso(_now(cfg)))
        store.write_json(d / "job.json", job)
    return job_id


def stop(cfg: Config, job_id: str) -> str:
    d = job_dir(cfg, job_id)
    with store.job_lock(d):
        done = read_state(d / "result.json", RESULT_KEYS)
        if done is not None:
            return f"{job_id}: already {done['state']}"
        job = read_state(d / "job.json", JOB_KEYS)
        # Written first: the wrapper, terminated by the stop, then finds a result and keeps it.
        store.write_result_once(d, _result(STOPPED, _now(cfg), detail="stopped by djobs stop"))
    try:
        cfg.units.stop(job["unit"])
    except UnitsError as exc:
        raise JobError(f"{job_id}: marked stopped, but the unit may still run: {exc}") from None
    return f"{job_id}: stopped"


# ---------- the wrapper that runs inside the unit ----------


def run_wrapper(d: Path, clock: Clock | None = None) -> int:
    clock = clock or SystemClock()
    job = read_state(d / "job.json", RUN_KEYS)
    if job is None:
        raise JobError(f"{d.name}: job.json missing")
    log = store.open_log(d)
    child: list[subprocess.Popen] = []
    terminated: list[int] = []

    def forward(signum, _frame):
        terminated.append(signum)
        if child and child[0].poll() is None:
            child[0].send_signal(signum)

    signal.signal(signal.SIGTERM, forward)
    signal.signal(signal.SIGINT, forward)
    try:
        child.append(
            subprocess.Popen(
                job["argv"], cwd=job["cwd"], stdin=subprocess.DEVNULL, stdout=log, stderr=log
            )
        )
    except OSError as exc:
        os.write(log, f"djobs: cannot start the command: {exc.__class__.__name__}\n".encode())
        code, result = (
            127,
            _result(FAILED, clock.now(), exit_code=127, detail="command not started"),
        )
    else:
        code = child[0].wait()
        if code >= 0 and not terminated:
            result = _result(DONE if code == 0 else FAILED, clock.now(), exit_code=code)
        elif code >= 0:
            result = _result(FAILED, clock.now(), exit_code=code, detail="terminated by SIGTERM")
        else:
            name = signal.Signals(-code).name
            why = " (stop or runtime limit)" if terminated else ""
            result = _result(FAILED, clock.now(), sig=-code, detail=f"killed by {name}{why}")
    finally:
        os.close(log)
    with store.job_lock(d):
        store.write_result_once(d, result)
    return code if code >= 0 else 128 - code


# ---------- check: find ended jobs, notify once ----------


def _ended(cfg: Config, d: Path) -> tuple[dict | None, dict | None, str]:
    """(job, result or None while running, line). Marks a vanished job as lost."""
    job = read_state(d / "job.json", JOB_KEYS)
    if job is None:
        return None, None, ""
    res = read_state(d / "result.json", RESULT_KEYS)
    if res is not None:
        return job, res, ""
    if cfg.units.status(job["unit"]).alive:
        return job, None, ""
    res = read_state(d / "result.json", RESULT_KEYS)  # the wrapper may have finished meanwhile
    if res is not None:
        return job, res, ""
    res = store.write_result_once(
        d, _result(LOST, _now(cfg), detail="unit gone without a result (killed or host restarted)")
    )
    return job, res, f"{job['id']}: lost (unit gone, no result written)"


def event_for(job: dict, res: dict, attempt: int, d: Path) -> dict:
    return {
        "event_id": f"{job['id']}:{res['state']}",
        "job_id": job["id"],
        "name": job["name"],
        "state": res["state"],
        "exit_code": res.get("exit_code"),
        "signal": res.get("signal"),
        "detail": res.get("detail", ""),
        "created_at": job.get("created_at"),
        "ended_at": res.get("ended_at"),
        "attempt": attempt,
        "log_tail": store.tail(d, LOG_TAIL_LINES),
    }


def _notify(cfg: Config, d: Path, job: dict, res: dict, notifier: Notifier) -> str:
    state = res["state"]
    if state == START_FAILED:
        return ""
    event_id = f"{job['id']}:{state}"
    path = d / "notify.json"
    n = read_state(path, NOTIFY_KEYS)
    now = _now(cfg)
    if n is None or n.get("event_id") != event_id:
        n = {"event_id": event_id, "state": state, "status": PENDING, "attempts": 0,
             "first_failure_at": None, "next_at": iso(now)}  # fmt: skip
    if n["status"] in (SENT, GAVE_UP):
        return ""
    if n["status"] == SENDING:  # an earlier check died during the call: retry on the schedule
        n["interrupted"] = n.get("interrupted", 0) + 1
        n["first_failure_at"] = n["first_failure_at"] or n.get("last_attempt_at")
    first = parse_iso(n["first_failure_at"]) if n["first_failure_at"] else None
    # Decided by the slot that is due, not by now: a check that runs late still makes the last one.
    if first is not None and given_up(first, parse_iso(n["next_at"])):
        n.update(status=GAVE_UP, gave_up_at=iso(now))
        store.write_json(path, n)
        return f"{job['id']}: {state}, gave up notifying after {n['attempts']} attempt(s)"
    if now < parse_iso(n["next_at"]):
        if n["status"] == SENDING:
            n["status"] = PENDING
            store.write_json(path, n)
        return ""
    # The attempt is written down before the call: if this process dies during the call, the next
    # check retries on the schedule instead of sending again at once.
    # No planned slot: this is the last attempt; after an interruption next_at is then past the
    # window and the next check gives up.
    planned = next_attempt(first if first is not None else now, now)
    n.update(status=SENDING, attempts=n["attempts"] + 1, last_attempt_at=iso(now),
             next_at=iso(planned if planned is not None else now + 1))  # fmt: skip
    store.write_json(path, n)
    outcome = notifier.send(event_for(job, res, n["attempts"], d))
    if outcome.status in DELIVERED:
        n.update(status=SENT, outcome=outcome.status, sent_at=iso(_now(cfg)))
        store.write_json(path, n)
        return f"{job['id']}: {state}, notified ({outcome.status})"
    if first is None:
        first = now
        n["first_failure_at"] = iso(now)
    nxt = next_attempt(first, now)
    n.update(outcome=outcome.status, last_error=outcome.detail[:300])
    if nxt is None:
        n.update(status=GAVE_UP, gave_up_at=iso(now))
        store.write_json(path, n)
        return f"{job['id']}: {state}, notify failed, gave up after {n['attempts']} attempt(s)"
    n.update(status=PENDING, next_at=iso(nxt))
    store.write_json(path, n)
    return f"{job['id']}: {state}, notify failed ({outcome.detail}), next try {iso(nxt)}"


def check(cfg: Config, notifier: Notifier) -> tuple[list[str], int]:
    """One pass over all jobs: (report lines, number of jobs whose state could not be read)."""
    lines, problems = [], 0
    for d in store.list_jobs(cfg.root):
        try:
            with store.job_lock(d, blocking=False):
                job, res, line = _ended(cfg, d)
                if line:
                    lines.append(line)
                if res is not None:
                    line = _notify(cfg, d, job, res, notifier)
                    if line:
                        lines.append(line)
        except store.Busy:
            lines.append(f"{d.name}: busy, skipped (another check or a start holds it)")
        except store.StoreError as exc:
            problems += 1
            lines.append(f"{d.name}: state unreadable: {exc}")
        except UnitsError as exc:
            problems += 1
            lines.append(f"{d.name}: unit state unknown, left as it was: {exc}")
    return lines, problems


# ---------- status ----------


def status(cfg: Config, job_id: str | None = None) -> list[dict]:
    dirs = [job_dir(cfg, job_id)] if job_id else store.list_jobs(cfg.root)
    rows = []
    for d in dirs:
        try:
            job = read_state(d / "job.json", JOB_KEYS)
            if job is None:
                continue
            res = read_state(d / "result.json", RESULT_KEYS)
            n = read_state(d / "notify.json", NOTIFY_KEYS) or {}
        except store.StoreError as exc:
            rows.append({"id": d.name, "state": "unreadable", "detail": str(exc)})
            continue
        if res is not None:
            state = res["state"]
        else:
            try:
                state = "running" if cfg.units.status(job["unit"]).alive else "ended-unchecked"
            except UnitsError:
                state = "unknown"
        rows.append(
            {
                "id": job["id"],
                "name": job["name"],
                "state": state,
                "exit_code": (res or {}).get("exit_code"),
                "signal": (res or {}).get("signal"),
                "notify": n.get("status", "-"),
                "next_try": n.get("next_at") if n.get("status") == PENDING else None,
                "created_at": job.get("created_at"),
            }
        )
    return rows
