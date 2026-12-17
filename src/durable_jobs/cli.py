"""Command line: `djobs start | status | tail | stop | check`.

Exit status: 0 = done, 1 = the request failed (systemd or state error), 2 = bad usage or refused.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import envguard, jobs, store
from .notify import DEFAULT_TIMEOUT, NotifierSpecError, from_spec
from .units import MAX_RUNTIME_LIMIT, SystemdUnits

PASS_THROUGH = ("PATH", "HOME", "LANG")


class UsageError(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    """Bad usage is one line (no usage block); `djobs -h` still prints the full help."""

    def error(self, message):
        self.exit(2, f"{self.prog}: error: {message}\n")


def _parser() -> argparse.ArgumentParser:
    p = _Parser(prog="djobs", description="Durable jobs on systemd --user units.")
    p.add_argument("--state-dir", type=Path, help="default: $DURABLE_JOBS_DIR or ~/.local/state")
    sub = p.add_subparsers(dest="command", required=True)
    s = sub.add_parser(
        "start", help="start a command as a transient user unit: start [opts] -- CMD"
    )
    s.add_argument("--name", help="label shown in status and in the notification")
    s.add_argument("--cwd", help="working directory of the command (default: current)")
    s.add_argument("--env", action="append", default=[], metavar="NAME[=VALUE]",
                   help="variable for the job; NAME alone takes the current value")  # fmt: skip
    s.add_argument("--ignore-env", action="append", default=[], metavar="NAME",
                   help="let the env guard pass NAME; the job does not get it")  # fmt: skip
    s.add_argument("--max-runtime", type=int, metavar="SECONDS",
                   help="systemd RuntimeMaxSec: the unit ends after this long")  # fmt: skip
    st = sub.add_parser("status", help="list jobs, or one job (exit 1 if a job is unreadable)")
    st.add_argument("job", nargs="?")
    st.add_argument("--json", action="store_true")
    t = sub.add_parser("tail", help="last lines of a job's output")
    t.add_argument("job")
    t.add_argument("-n", "--lines", type=int, default=20)
    sp = sub.add_parser("stop", help="stop a running job")
    sp.add_argument("job")
    c = sub.add_parser("check", help="find ended and lost jobs, send due notifications")
    c.add_argument("--notifier", help="file:PATH | command:CMD | webhook:URL "
                   "(default: $DURABLE_JOBS_NOTIFIER)")  # fmt: skip
    c.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT,
                   help="seconds a notifier may take")  # fmt: skip
    r = sub.add_parser("_run", help=argparse.SUPPRESS)
    r.add_argument("job_dir", type=Path)
    return p


def _env_pairs(items: list[str]) -> dict[str, str]:
    out = {}
    for item in items:
        key, sep, value = item.partition("=")
        if not key.isidentifier():
            raise UsageError(f"--env {item!r}: not a variable name")
        if not sep:
            if key not in os.environ:
                raise UsageError(f"--env {key}: not set in this environment")
            value = os.environ[key]
        out[key] = value
    return out


def _cmd_start(cfg: jobs.Config, a, command: list[str]) -> int:
    if not command:
        raise UsageError("start needs a command after --")
    if a.max_runtime is not None and not 1 <= a.max_runtime <= MAX_RUNTIME_LIMIT:
        raise UsageError("--max-runtime must be between one second and seven days")
    user_env = _env_pairs(a.env)
    for name in a.ignore_env:
        if not name.isidentifier():
            raise UsageError(f"--ignore-env {name!r}: not a variable name")
    lost = envguard.lost_vars(
        os.environ, envguard.parent_environ(), set(user_env) | set(PASS_THROUGH) | set(a.ignore_env)
    )
    if lost:
        print(envguard.refusal(lost), file=sys.stderr)
        return 2
    setenv = {k: os.environ[k] for k in PASS_THROUGH if k in os.environ} | user_env
    cwd = os.path.abspath(a.cwd or os.getcwd())
    if not os.path.isdir(cwd):
        raise UsageError(f"--cwd {cwd}: not a directory")
    job_id = jobs.start(
        cfg, command, cwd=cwd, setenv=setenv, name=a.name, max_runtime=a.max_runtime
    )
    print(job_id)
    return 0


def _cmd_status(cfg: jobs.Config, a) -> int:
    rows = jobs.status(cfg, a.job)
    if a.json:
        print(json.dumps(rows, indent=1))
        return 1 if any(r["state"] == "unreadable" for r in rows) else 0
    if not rows:
        print("no jobs")
    for r in rows:
        if r["state"] == "unreadable":
            print(f"{r['id']}  unreadable  {r['detail']}")
            continue
        code = r.get("exit_code") if r.get("signal") is None else f"signal {r['signal']}"
        nxt = f" next try {r['next_try']}" if r.get("next_try") else ""
        print(f"{r['id']}  {r['state']}  exit {code if code is not None else '-'}  "
              f"notify {r.get('notify', '-')}{nxt}  {r.get('name', '')}")  # fmt: skip
    return 1 if any(r["state"] == "unreadable" for r in rows) else 0


def _cmd_check(cfg: jobs.Config, a) -> int:
    spec = a.notifier or os.environ.get("DURABLE_JOBS_NOTIFIER")
    if not spec:
        raise UsageError("check needs --notifier or $DURABLE_JOBS_NOTIFIER")
    if not 0 < a.timeout <= 3600:
        raise UsageError("--timeout must be more than zero and at most an hour")
    try:
        notifier = from_spec(spec, a.timeout)
    except NotifierSpecError as exc:
        raise UsageError(str(exc)) from None
    lines, problems = jobs.check(cfg, notifier)
    for line in lines:
        print(line)
    return 1 if problems else 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    command: list[str] = []
    if "--" in argv:
        i = argv.index("--")
        argv, command = argv[:i], argv[i + 1 :]
    parser = _parser()
    try:
        a = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code or 0)
    try:
        if a.command == "_run":
            return jobs.run_wrapper(a.job_dir)
        root = a.state_dir or store.default_root()
        cfg = jobs.Config(root=root, units=SystemdUnits())
        if command and a.command != "start":
            raise UsageError("only start takes a command after --")
        if a.command == "start":
            return _cmd_start(cfg, a, command)
        if a.command == "status":
            return _cmd_status(cfg, a)
        if a.command == "tail":
            print("\n".join(store.tail(jobs.job_dir(cfg, a.job), a.lines)))
            return 0
        if a.command == "stop":
            print(jobs.stop(cfg, a.job))
            return 0
        return _cmd_check(cfg, a)
    except UsageError as exc:
        print(f"djobs: {exc}", file=sys.stderr)
        return 2
    except jobs.JobError as exc:
        print(f"djobs: {exc}", file=sys.stderr)
        return 2 if str(exc).startswith(("no such job", "not a job id")) else 1
    except (store.StoreError, OSError) as exc:
        print(f"djobs: {exc.__class__.__name__}: {exc}", file=sys.stderr)
        return 1
