"""Reliability matrix on a real systemd --user manager: 4 job ends x 3 notifier behaviours.

  python scripts/matrix.py --out results/<run-id>

Job ends: done (`true`), failed (`sh -c 'exit 3'`), killed (`sleep 60`, then SIGKILL to the whole
unit: the job must become lost), stopped (`sleep 60`, then `djobs stop`).
Notifiers (real command notifiers, real processes): ok (accepts at once), fails-twice (exits
non-zero on its first two calls), slow (accepts, then runs past the timeout).
The jobs run on the real manager; `check` runs with a fake clock that moves a quarter hour per
pass, so the retry schedule is exercised without waiting for it.
A scenario passes when the recorded end is the expected one, the receiver got exactly one event,
the notifier was called the expected number of times, and six more hourly checks call it no more.
Writes matrix.jsonl (one line per scenario, then a summary line) and prints the summary.
Every unit: daj- prefix, --collect, RuntimeMaxSec 60.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from durable_jobs import jobs, store
from durable_jobs.clock import FakeClock, parse_iso
from durable_jobs.notify import CommandNotifier
from durable_jobs.units import SystemdUnits, user_bus_env

ENDS = {
    "done": (["true"], "done"),
    "failed": (["sh", "-c", "exit 3"], "failed"),
    "killed": (["sleep", "60"], "lost"),
    "stopped": (["sleep", "60"], "stopped"),
}
NOTIFIERS = {
    # (shell body, timeout seconds, expected calls, expected outcome)
    "ok": ('echo call >> "$C"; cat >> "$D"; echo accepted', 10, 1, "accepted"),
    "fails-twice": (
        'echo call >> "$C"; [ "$(wc -l < "$C")" -gt 2 ] || exit 1; cat >> "$D"; echo accepted',
        10,
        3,
        "accepted",
    ),
    "slow": (
        'echo call >> "$C"; cat >> "$D"; echo accepted; sleep 30',
        2,
        1,
        "timeout-after-accept",
    ),
}
QUARTER, HOUR = 15 * 60, 3600


def lines(p: Path) -> list[str]:
    return p.read_text().splitlines() if p.exists() else []


def wait(cond, timeout=60.0):
    end = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > end:
            return False
        time.sleep(0.2)
    return True


def scenario(end: str, notifier: str, base: Path, env: dict[str, str]) -> dict:
    work = Path(tempfile.mkdtemp(prefix=f"{end}-{notifier}-", dir=base))
    calls, deliveries = work / "calls.txt", work / "deliveries.jsonl"
    body, timeout, want_calls, want_outcome = NOTIFIERS[notifier]
    script = f"C={shlex.quote(str(calls))}; D={shlex.quote(str(deliveries))}; {body}"
    clock = FakeClock(parse_iso("2026-01-01T00:00:00Z"))
    units = SystemdUnits(env=env)
    cfg = jobs.Config(root=work / "state", units=units, clock=clock)
    argv, want_state = ENDS[end]
    setenv = {k: env[k] for k in ("PATH", "HOME", "LANG") if k in env}
    job_id = jobs.start(cfg, argv, cwd=str(work), setenv=setenv, name=end, max_runtime=60)
    unit = cfg.prefix + job_id
    d = cfg.root / "jobs" / job_id
    if end in ("killed", "stopped"):
        wait(lambda: units.status(unit).alive)
        time.sleep(0.5)  # the wrapper has started its child
        if end == "killed":
            subprocess.run(
                ["systemctl", "--user", "kill", "--signal=SIGKILL", f"{unit}.service"],
                env=env,
                check=True,
            )
        else:
            jobs.stop(cfg, job_id)
    wait(lambda: not units.status(unit).alive)
    if end != "killed":
        wait(lambda: store.read_json(d / "result.json") is not None)
    n = CommandNotifier(["sh", "-c", script], timeout=timeout)
    for _ in range(12):
        jobs.check(cfg, n)
        clock.advance(QUARTER)
    calls_after_settle = len(lines(calls))
    for _ in range(6):
        jobs.check(cfg, n)
        clock.advance(HOUR)
    result = store.read_json(d / "result.json") or {}
    note = store.read_json(d / "notify.json") or {}
    got = [json.loads(x) for x in lines(deliveries)]
    row = {
        "scenario": f"{end} x {notifier}",
        "expected_state": want_state,
        "recorded_state": result.get("state"),
        "exit_code": result.get("exit_code"),
        "signal": result.get("signal"),
        "notifier_calls": len(lines(calls)),
        "expected_calls": want_calls,
        "calls_in_extra_checks": len(lines(calls)) - calls_after_settle,
        "deliveries": len(got),
        "delivered_state": got[0]["state"] if got else None,
        "notify_status": note.get("status"),
        "notify_outcome": note.get("outcome"),
    }
    row["pass"] = (
        row["recorded_state"] == want_state
        and row["deliveries"] == 1
        and row["delivered_state"] == want_state
        and row["notifier_calls"] == want_calls
        and row["calls_in_extra_checks"] == 0
        and row["notify_status"] == "sent"
        and row["notify_outcome"] == want_outcome
    )
    return row


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    env = user_bus_env(os.environ, os.getuid())
    if not SystemdUnits(env=env).available():
        print("matrix: no systemd --user manager answers here", file=sys.stderr)
        return 2
    a.out.mkdir(parents=True, exist_ok=True)
    base = Path(tempfile.mkdtemp(prefix="daj-matrix-"))
    rows = [scenario(e, n, base, env) for e in ENDS for n in NOTIFIERS]
    passed = sum(r["pass"] for r in rows)
    summary = {"summary": f"{passed}/{len(rows)}", "passed": passed, "scenarios": len(rows)}
    with (a.out / "matrix.jsonl").open("w") as f:
        for r in [*rows, summary]:
            f.write(json.dumps(r, sort_keys=True) + "\n")
    for r in rows:
        print(f"{'PASS' if r['pass'] else 'FAIL'}  {r['scenario']}")
    print(f"matrix: {passed}/{len(rows)} scenarios passed")
    return 0 if passed == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main())
