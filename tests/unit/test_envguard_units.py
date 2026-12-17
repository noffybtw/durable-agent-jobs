from __future__ import annotations

import subprocess

import pytest

from durable_jobs import envguard, units
from durable_jobs.units import SystemdUnits, UnitsError
from tests.helpers import load_captured

SHAPES = {c["label"]: c for c in load_captured("systemd-255-calls.json")["calls"]}
PARENT = {"HOME": "/srv/h", "PATH": "/usr/bin", "LANG": "C.UTF-8"}


def test_variable_set_for_this_call_is_lost():
    own = PARENT | {"FOO": "1"}
    assert envguard.lost_vars(own, PARENT, set()) == ["FOO"]


def test_changed_value_is_lost_too():
    assert envguard.lost_vars(PARENT | {"LANG": "de_DE"}, PARENT, set()) == ["LANG"]


def test_variable_passed_with_env_is_fine():
    assert envguard.lost_vars(PARENT | {"FOO": "1"}, PARENT, {"FOO"}) == []


def test_shell_noise_and_own_config_are_ignored():
    own = PARENT | {"SHLVL": "3", "_": "/usr/bin/djobs", "PWD": "/x", "DURABLE_JOBS_DIR": "/s"}
    assert envguard.lost_vars(own, PARENT, set()) == []


def test_venv_activation_after_the_shell_started_is_not_refused():
    venv = {"VIRTUAL_ENV": "/srv/v", "VIRTUAL_ENV_PROMPT": "v", "PATH": "/srv/v/bin:/usr/bin",
            "PS1": "(v) \\u@\\h:\\w\\$ "}  # fmt: skip
    own = PARENT | venv
    assert envguard.lost_vars(own, PARENT, {"PATH"}) == []


def test_stock_bashrc_and_make_bookkeeping_are_ignored():
    rc = {"LS_COLORS": "rs=0", "LESSOPEN": "| /usr/bin/lesspipe %s", "LESSCLOSE": "x %s %s"}
    make = {"MAKEFLAGS": "s", "MAKELEVEL": "1", "MFLAGS": "-s"}
    assert envguard.lost_vars(PARENT | rc | make, PARENT, set()) == []
    assert envguard.lost_vars(PARENT | rc | {"FOO": "1"}, PARENT, set()) == ["FOO"]


def test_unreadable_parent_means_no_check():
    assert envguard.lost_vars(PARENT | {"FOO": "1"}, None, set()) == []


def test_parent_environ_reads_proc_and_skips_wrappers(tmp_path):
    def proc(pid, comm, ppid, env):
        d = tmp_path / str(pid)
        d.mkdir()
        (d / "comm").write_text(comm + "\n")
        (d / "stat").write_text(f"{pid} ({comm}) S {ppid} 1 1")
        (d / "environ").write_bytes(b"\0".join(f"{k}={v}".encode() for k, v in env.items()))

    proc(40, "bash", 1, {"A": "1"})
    proc(41, "timeout", 40, {"A": "2"})
    proc(50, "systemd", 1, {"A": "3"})
    assert envguard.parent_environ(41, tmp_path) == {"A": "1"}
    assert envguard.parent_environ(40, tmp_path) == {"A": "1"}
    assert envguard.parent_environ(50, tmp_path) is None
    assert envguard.parent_environ(77, tmp_path) is None


def test_refusal_names_the_variable_and_the_fix():
    msg = envguard.refusal(["FOO"])
    assert "FOO" in msg and "--env FOO" in msg and "\n" not in msg


def test_user_bus_env_fills_a_missing_or_foreign_runtime_dir():
    assert units.user_bus_env({}, 1234)["XDG_RUNTIME_DIR"] == "/run/user/1234"
    foreign = units.user_bus_env({"XDG_RUNTIME_DIR": "/run/user/0"}, 1234)
    assert foreign["DBUS_SESSION_BUS_ADDRESS"] == "unix:path=/run/user/1234/bus"
    own = {"XDG_RUNTIME_DIR": "/run/user/1234", "DBUS_SESSION_BUS_ADDRESS": "unix:abstract=x"}
    assert units.user_bus_env(own, 1234) == own


def test_start_argv_has_collect_runtime_limit_and_setenv():
    argv = units.start_argv(
        "daj-x", ["python3", "-m", "durable_jobs", "_run", "/s/j"], cwd="/w",
        setenv={"B": "2", "A": "1"}, max_runtime=120,
    )  # fmt: skip
    assert argv[:4] == ["systemd-run", "--user", "--unit", "daj-x"]
    assert "--collect" in argv
    assert argv[argv.index("-p") + 1] == "RuntimeMaxSec=120"
    assert argv[argv.index("--") :] == ["--", "python3", "-m", "durable_jobs", "_run", "/s/j"]
    envs = [argv[i + 1] for i, a in enumerate(argv) if a == "--setenv"]
    assert envs == ["A=1", "B=2"]
    with pytest.raises(ValueError):
        units.start_argv("u", ["true"], cwd="/", setenv={}, max_runtime=0)


def fake_runner(label):
    def run(argv, **kw):
        c = SHAPES[label]
        return subprocess.CompletedProcess(argv, c["rc"], c["stdout"], c["stderr"])

    return run


@pytest.mark.parametrize(
    ("label", "alive", "active"),
    [("show-running", True, "active"), ("show-gone", False, "inactive")],
)
def test_status_reads_the_captured_show_shapes(label, alive, active):
    st = SystemdUnits(runner=fake_runner(label), env={}).status("daj-x")
    assert st.alive is alive and st.active_state == active


def test_status_without_a_bus_is_an_error_not_gone():
    with pytest.raises(UnitsError, match="No medium found"):
        SystemdUnits(runner=fake_runner("show-nobus"), env={}).status("daj-x")


def test_stop_of_a_unit_that_is_not_loaded_is_fine():
    SystemdUnits(runner=fake_runner("stop-gone"), env={}).stop("daj-x")
    with pytest.raises(UnitsError):
        SystemdUnits(runner=fake_runner("show-nobus"), env={}).stop("daj-x")


def test_start_failure_carries_the_first_stderr_line():
    with pytest.raises(UnitsError, match="already loaded"):
        SystemdUnits(runner=fake_runner("start-dup"), env={}).start(
            "daj-x", ["true"], cwd="/", setenv={}, max_runtime=None
        )
