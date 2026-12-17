"""Refuse `FOO=1 djobs start -- cmd`: the unit is started by the user manager and does not inherit
the caller's environment, so FOO would be silently missing inside the job.

A variable counts as "set for this call" when the `djobs` process has it but its parent did not have
it (or had another value) when the parent started (/proc/<ppid>/environ). Those must be passed with
`--env NAME`. When the parent cannot be read (pid 1, the user manager itself, another user) the
guard has nothing to compare with and lets the start go ahead. `djobs start --ignore-env NAME`
lets one named variable through without passing it.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

# Set by shells and terminals per process, by the stock Ubuntu ~/.bashrc (colours, lesspipe), by
# make for its children, by venv activation (its effect reaches the job through the PATH that is
# always passed), or configuration for `djobs` itself; not meant for the command.
NOISE = frozenset(
    {
        "_",
        "SHLVL",
        "PWD",
        "OLDPWD",
        "COLUMNS",
        "LINES",
        "LS_COLORS",
        "LESSOPEN",
        "LESSCLOSE",
        "MAKEFLAGS",
        "MAKELEVEL",
        "MFLAGS",
        "VIRTUAL_ENV",
        "VIRTUAL_ENV_PROMPT",
        "PS1",
        "XDG_RUNTIME_DIR",
        "DBUS_SESSION_BUS_ADDRESS",
        "PYTEST_CURRENT_TEST",
    }
)
OWN_PREFIX = "DURABLE_JOBS_"
WRAPPERS = frozenset({"timeout", "nice", "nohup", "setsid", "stdbuf", "ionice", "time"})


def lost_vars(
    own: Mapping[str, str], parent: Mapping[str, str] | None, passed: set[str]
) -> list[str]:
    """Names set for this call that would not reach the unit."""
    if parent is None:
        return []
    return sorted(
        name
        for name, value in own.items()
        if parent.get(name) != value
        and name not in NOISE
        and not name.startswith(OWN_PREFIX)
        and name not in passed
    )


def read_environ(pid: int, proc: Path = Path("/proc")) -> dict[str, str] | None:
    try:
        raw = (proc / str(pid) / "environ").read_bytes()
    except OSError:
        return None
    out = {}
    for item in raw.split(b"\0"):
        key, sep, value = item.partition(b"=")
        if sep:
            out[os.fsdecode(key)] = os.fsdecode(value)
    return out


def parent_environ(pid: int | None = None, proc: Path = Path("/proc")) -> dict[str, str] | None:
    """Start environment of the process that called us, skipping wrappers like `timeout`."""
    pid = os.getppid() if pid is None else pid
    for _ in range(4):
        if pid <= 1:
            return None
        try:
            comm = (proc / str(pid) / "comm").read_text().strip()
            if comm == "systemd":
                return None
            if comm not in WRAPPERS:
                return read_environ(pid, proc)
            stat = (proc / str(pid) / "stat").read_text()
            pid = int(stat.rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            return None
    return None


def refusal(names: list[str]) -> str:
    hint = " ".join(f"--env {n}" for n in names)
    return (
        f"not started: {', '.join(names)} set for this call would not reach the job "
        f"(the systemd unit does not inherit the caller's environment); pass it with {hint}, "
        f"or --ignore-env NAME if the job does not need it"
    )
