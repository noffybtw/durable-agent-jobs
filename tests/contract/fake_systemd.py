"""Fake `systemd-run` and `systemctl` executables for contract tests.

They answer with the captured shapes in tests/fixtures/captured/systemd-255-calls.json (the
captured unit name replaced by the requested one), log every argv, and keep unit state in a JSON
file. A started unit runs its command in the background with only the `--setenv` variables, as a
real transient unit does; it is "alive" until the command exits or is killed.
"""

from __future__ import annotations

import json
import os
import signal
import sys
import time
from pathlib import Path

SCRIPT = r"""#!{python}
import fcntl, json, os, signal, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONF = json.loads((HERE / "fake-config.json").read_text())
STATE = Path(CONF["state"])
SHAPES = json.loads(Path(CONF["shapes"]).read_text())
CALLS = {{c["label"]: c for c in SHAPES["calls"]}}


def units(change=None):
    with open(STATE / "units.lock", "w") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        p = STATE / "units.json"
        data = json.loads(p.read_text()) if p.exists() else {{}}
        if change:
            change(data)
            tmp = STATE / f".units.{{os.getpid()}}.tmp"  # the test reads without the lock
            tmp.write_text(json.dumps(data))
            os.replace(tmp, p)
        return data


def reply(label, unit):
    c = CALLS[label]
    sys.stdout.write(c["stdout"].replace(SHAPES["unit"], unit))
    sys.stderr.write(c["stderr"].replace(SHAPES["unit"], unit))
    sys.exit(c["rc"])


def supervise(unit, cwd, env, argv):
    child = subprocess.Popen(argv, cwd=cwd, env=env, start_new_session=True)
    units(lambda d: d.__setitem__(unit, {{"pid": child.pid}}))
    child.wait()
    units(lambda d: d.pop(unit, None))


name = Path(sys.argv[0]).name
args = sys.argv[1:]
if name == "fake-supervise":
    unit, cwd, env = args[0], args[1], json.loads(args[2])
    supervise(unit, cwd, env, args[4:])
    sys.exit(0)
with open(STATE / "calls.jsonl", "a") as f:
    f.write(json.dumps([name, *args]) + "\n")
if CONF.get("no_bus"):
    reply("start-nobus" if name == "systemd-run" else "show-nobus", "x")
if name == "systemd-run":
    unit, cwd, env, i = None, "/", {{}}, 0
    while i < len(args):
        a = args[i]
        if a == "--":
            cmd = args[i + 1:]
            break
        if a == "--unit":
            unit = args[i + 1]; i += 1
        elif a == "--working-directory":
            cwd = args[i + 1]; i += 1
        elif a == "--setenv":
            k, _, v = args[i + 1].partition("="); env[k] = v; i += 1
        elif a == "-p":
            k, _, v = args[i + 1].partition("=")
            if k == "RuntimeMaxSec" and not v.isdigit():
                msg = "Failed to parse RuntimeMaxSec=%s: Invalid argument\n" % v
                CALLS["start-badprop"]["stderr"] = msg
                reply("start-badprop", unit)
            i += 1
        i += 1
    if unit in units():
        reply("start-dup", unit)
    units(lambda d: d.__setitem__(unit, {{"pid": None}}))
    if CONF.get("run", True):
        sup = [str(HERE / "fake-supervise"), unit, cwd, json.dumps(env), "--", *cmd]
        subprocess.Popen(sup, start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    reply("start-ok", unit)
if name == "systemctl" and args[:2] == ["--user", "show"]:
    unit = args[-1].removesuffix(".service")
    reply("show-running" if unit in units() else "show-gone", unit)
if name == "systemctl" and args[:2] == ["--user", "stop"]:
    unit = args[-1].removesuffix(".service")
    info = units().get(unit)
    if info is None:
        reply("stop-gone", unit)
    if info.get("pid"):
        try:
            os.killpg(info["pid"], signal.SIGTERM)
        except ProcessLookupError:
            pass
    units(lambda d: d.pop(unit, None))
    reply("stop-running", unit)
sys.stderr.write("fake: unexpected call\n")
sys.exit(99)
"""


class FakeSystemd:
    def __init__(self, root: Path, shapes: Path, *, run: bool = True, no_bus: bool = False):
        self.bin = root / "bin"
        self.state = root / "fake-state"
        self.bin.mkdir(parents=True)
        self.state.mkdir()
        conf = {"state": str(self.state), "shapes": str(shapes), "run": run, "no_bus": no_bus}
        (self.bin / "fake-config.json").write_text(json.dumps(conf))
        for name in ("systemd-run", "systemctl", "fake-supervise"):
            p = self.bin / name
            p.write_text(SCRIPT.format(python=sys.executable))
            p.chmod(0o755)

    def calls(self) -> list[list[str]]:
        p = self.state / "calls.jsonl"
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []

    def units(self) -> dict:
        p = self.state / "units.json"
        return json.loads(p.read_text()) if p.exists() else {}

    def wait(self, cond, timeout: float = 20.0) -> None:
        end = time.monotonic() + timeout
        while not cond():
            if time.monotonic() > end:
                raise AssertionError("fake systemd: condition not reached in time")
            time.sleep(0.05)

    def kill9(self, unit: str) -> None:
        """SIGKILL to every process of the unit, like `systemctl --user kill -s KILL`."""
        self.wait(lambda: (self.units().get(unit) or {}).get("pid"))
        os.killpg(self.units()[unit]["pid"], signal.SIGKILL)


def install(tmp_path: Path, monkeypatch, shapes: Path, **kw) -> FakeSystemd:
    fake = FakeSystemd(tmp_path, shapes, **kw)
    monkeypatch.setenv("PATH", f"{fake.bin}{os.pathsep}{os.environ['PATH']}")
    return fake
