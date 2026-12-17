"""systemd --user calls behind one interface: start a transient unit, ask if it is alive, stop it.

Shapes follow one real run of each call on systemd 255 (tests/fixtures/captured/). With `--collect`
a unit that has ended is unloaded at once: `systemctl show` then reports LoadState=not-found,
ActiveState=inactive and Result=success whether the command succeeded, failed or was killed. So the
unit only answers "still alive?"; how the command ended is written by the wrapper (result.json).
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

ALIVE_STATES = frozenset({"active", "activating", "deactivating", "reloading", "refreshing"})
SHOW_PROPERTIES = ("LoadState", "ActiveState", "SubState")
MAX_RUNTIME_LIMIT = 7 * 24 * 3600


class UnitsError(Exception):
    """The user manager could not be asked; never read as "the unit is gone"."""


@dataclass(frozen=True)
class UnitStatus:
    load_state: str
    active_state: str
    sub_state: str

    @property
    def alive(self) -> bool:
        return self.active_state in ALIVE_STATES


class Units(Protocol):
    def start(
        self,
        unit: str,
        argv: Sequence[str],
        *,
        cwd: str,
        setenv: Mapping[str, str],
        max_runtime: int | None,
    ) -> None: ...

    def status(self, unit: str) -> UnitStatus: ...

    def stop(self, unit: str) -> None: ...


def user_bus_env(env: Mapping[str, str], uid: int) -> dict[str, str]:
    """The caller's environment with the bus of this user's manager. A missing or foreign
    XDG_RUNTIME_DIR (for example root's after `su` without `-`) would reach the wrong manager, and
    every job would look gone."""
    out = dict(env)
    run = f"/run/user/{uid}"
    if out.get("XDG_RUNTIME_DIR") != run:
        out["XDG_RUNTIME_DIR"] = run
        out["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={run}/bus"
    out.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path={run}/bus")
    return out


def parse_show(text: str) -> dict[str, str]:
    out = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            out[key.strip()] = value.strip()
    return out


def start_argv(
    unit: str,
    argv: Sequence[str],
    *,
    cwd: str,
    setenv: Mapping[str, str],
    max_runtime: int | None,
) -> list[str]:
    cmd = ["systemd-run", "--user", "--unit", unit, "--collect", "--working-directory", cwd]
    if max_runtime is not None:
        if not 1 <= max_runtime <= MAX_RUNTIME_LIMIT:
            raise ValueError("max runtime must be between one second and seven days")
        cmd += ["-p", f"RuntimeMaxSec={max_runtime}"]
    for key in sorted(setenv):
        cmd += ["--setenv", f"{key}={setenv[key]}"]
    return [*cmd, "--", *argv]


def _first_line(text: str) -> str:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return lines[0][:300] if lines else "no output"


Runner = Callable[..., subprocess.CompletedProcess]


class SystemdUnits:
    def __init__(self, runner: Runner = subprocess.run, env: Mapping[str, str] | None = None):
        self._run = runner
        self._env = user_bus_env(os.environ if env is None else env, os.getuid())

    def _call(self, argv: list[str]) -> subprocess.CompletedProcess:
        try:
            return self._run(argv, capture_output=True, text=True, env=self._env, timeout=60)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise UnitsError(f"{argv[0]}: {exc.__class__.__name__}") from None

    def start(self, unit, argv, *, cwd, setenv, max_runtime) -> None:
        proc = self._call(start_argv(unit, argv, cwd=cwd, setenv=setenv, max_runtime=max_runtime))
        if proc.returncode != 0:
            raise UnitsError(f"systemd-run failed: {_first_line(proc.stderr)}")

    def status(self, unit: str) -> UnitStatus:
        props = [a for p in SHOW_PROPERTIES for a in ("-p", p)]
        proc = self._call(["systemctl", "--user", "show", *props, f"{unit}.service"])
        if proc.returncode != 0:
            raise UnitsError(f"systemctl show failed: {_first_line(proc.stderr)}")
        values = parse_show(proc.stdout)
        if "ActiveState" not in values:
            raise UnitsError("systemctl show: no ActiveState in the answer")
        return UnitStatus(
            values.get("LoadState", ""), values["ActiveState"], values.get("SubState", "")
        )

    def stop(self, unit: str) -> None:
        proc = self._call(["systemctl", "--user", "stop", f"{unit}.service"])
        # exit status 5 = "not loaded": the unit has ended already, which is what stop wants
        if proc.returncode not in (0, 5):
            raise UnitsError(f"systemctl stop failed: {_first_line(proc.stderr)}")

    def available(self) -> bool:
        """True if a user manager answers (used to skip the real-systemd tests where none runs)."""
        try:
            self.status("daj-availability-probe")
        except UnitsError:
            return False
        return True
