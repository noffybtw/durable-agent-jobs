"""Shared test helpers: in-process fake units, a scripted notifier, job shortcuts."""

from __future__ import annotations

import json
from pathlib import Path

from durable_jobs import jobs, store
from durable_jobs.clock import parse_iso
from durable_jobs.notify import ACCEPTED, Outcome
from durable_jobs.units import UnitsError, UnitStatus

CAPTURED = Path(__file__).parent / "fixtures" / "captured"
BAD = Path(__file__).parent / "bad_samples"
START = parse_iso("2026-01-01T00:00:00Z")


def load_captured(name: str) -> dict:
    return json.loads((CAPTURED / name).read_text())


class FakeUnits:
    """In-process stand-in for SystemdUnits: units are alive until a test ends them."""

    def __init__(self):
        self.alive: set[str] = set()
        self.started: list[dict] = []
        self.stopped: list[str] = []
        self.start_error: str | None = None
        self.status_error: str | None = None

    def start(self, unit, argv, *, cwd, setenv, max_runtime):
        if self.start_error:
            raise UnitsError(self.start_error)
        self.started.append(
            {
                "unit": unit,
                "argv": list(argv),
                "cwd": cwd,
                "setenv": dict(setenv),
                "max_runtime": max_runtime,
            }  # fmt: skip
        )
        self.alive.add(unit)

    def status(self, unit):
        if self.status_error:
            raise UnitsError(self.status_error)
        if unit in self.alive:
            return UnitStatus("loaded", "active", "running")
        return UnitStatus("not-found", "inactive", "dead")

    def stop(self, unit):
        self.stopped.append(unit)
        self.alive.discard(unit)


class ScriptedNotifier:
    """Returns the scripted outcomes in order (the last one repeats) and records every event."""

    def __init__(self, *statuses: str):
        self.statuses = list(statuses) or [ACCEPTED]
        self.events: list[dict] = []

    def send(self, event):
        self.events.append(event)
        i = min(len(self.events), len(self.statuses)) - 1
        return Outcome(self.statuses[i], f"scripted {self.statuses[i]}")


def start_job(cfg, argv=("sleep", "30"), **kw) -> str:
    kw.setdefault("cwd", "/")
    kw.setdefault("setenv", {})
    return jobs.start(cfg, list(argv), **kw)


def finish(cfg, job_id, exit_code=0, sig=None):
    """What the wrapper does when the command ends: write the result, then the unit goes."""
    d = cfg.root / "jobs" / job_id
    state = jobs.DONE if exit_code == 0 and sig is None else jobs.FAILED
    with store.job_lock(d):
        store.write_result_once(
            d, jobs._result(state, cfg.clock.now(), exit_code=exit_code, sig=sig)
        )
    cfg.units.alive.discard(cfg.prefix + job_id)


def vanish(cfg, job_id):
    """SIGKILL of the whole unit: no result is written, the unit is gone."""
    cfg.units.alive.discard(cfg.prefix + job_id)


def notify_state(cfg, job_id) -> dict:
    return json.loads((cfg.root / "jobs" / job_id / "notify.json").read_text())


def cli_env(tmp_path: Path, path_prefix: str = "", **extra: str) -> dict[str, str]:
    """A small, known environment for `djobs` run as a child of bash (the env guard compares the
    child with bash's start environment, so nothing else may differ)."""
    import os

    path = os.environ["PATH"]
    env = {
        "PATH": f"{path_prefix}{os.pathsep}{path}" if path_prefix else path,
        "HOME": str(tmp_path),
        "LANG": "C.UTF-8",
        "DURABLE_JOBS_DIR": str(tmp_path / "state"),
    }
    for key in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS"):
        if key in os.environ:
            env[key] = os.environ[key]
    return env | extra


def run_cli(args: list[str], env: dict[str, str], prefix: str = "", timeout: float = 60):
    """`jobs ARGS` as a child of bash; `prefix` goes in front, e.g. "FOO=1"."""
    import subprocess
    import sys

    script = f'{prefix} "$@"; exit $?'
    return subprocess.run(
        ["bash", "-c", script, "bash", sys.executable, "-m", "durable_jobs", *args],
        env=env, capture_output=True, text=True, timeout=timeout,
    )  # fmt: skip


def wait_for(cond, timeout: float = 30.0, every: float = 0.1):
    import time

    end = time.monotonic() + timeout
    while True:
        value = cond()
        if value:
            return value
        if time.monotonic() > end:
            raise AssertionError("condition not reached in time")
        time.sleep(every)


def job_result(state_dir: Path, job_id: str) -> dict | None:
    return store.read_json(state_dir / "jobs" / job_id / "result.json")
