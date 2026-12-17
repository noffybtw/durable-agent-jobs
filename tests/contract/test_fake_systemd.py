"""The CLI against fake systemd-run / systemctl executables that answer with captured shapes."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from durable_jobs.units import SystemdUnits, UnitsError
from tests.contract.fake_systemd import install
from tests.helpers import CAPTURED, cli_env, job_result, run_cli, wait_for

SHAPES = CAPTURED / "systemd-255-calls.json"


@pytest.fixture
def fake(tmp_path, monkeypatch):
    return install(tmp_path, monkeypatch, SHAPES)


@pytest.fixture
def env(tmp_path, fake):
    return cli_env(tmp_path, str(fake.bin))


def start(env, *cmd, opts=(), prefix=""):
    p = run_cli(["start", "--max-runtime", "60", *opts, "--", *cmd], env, prefix)
    assert p.returncode == 0, p.stderr
    return p.stdout.strip()


def ended(tmp_path, job_id):
    return wait_for(lambda: job_result(tmp_path / "state", job_id))


def check(env, tmp_path, notifier=None):
    spec = notifier or f"file:{tmp_path / 'events.jsonl'}"
    return run_cli(["check", "--notifier", spec, "--timeout", "10"], env)


def events(tmp_path):
    p = tmp_path / "events.jsonl"
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def test_start_calls_systemd_run_with_the_captured_argv_shape(fake, env, tmp_path):
    job_id = start(env, "true", opts=["--env", "FOO=bar"])
    (call,) = [c for c in fake.calls() if c[0] == "systemd-run"]
    assert call[1:5] == ["--user", "--unit", f"daj-{job_id}", "--collect"]
    assert Path(call[call.index("--working-directory") + 1]).is_absolute()
    assert "RuntimeMaxSec=60" in call and "FOO=bar" in call
    tail = call[call.index("--") + 1 :]
    assert tail == [
        sys.executable,
        "-m",
        "durable_jobs",
        "_run",
        str(tmp_path / "state/jobs" / job_id),
    ]
    assert ended(tmp_path, job_id)["state"] == "done"


@pytest.mark.parametrize(
    ("cmd", "state", "code", "sig"),
    [
        (["true"], "done", 0, None),
        (["false"], "failed", 1, None),
        (["sh", "-c", "exit 3"], "failed", 3, None),
        (["sh", "-c", "kill -9 $$"], "failed", None, 9),
    ],
)
def test_wrapper_records_how_the_command_ended(env, tmp_path, cmd, state, code, sig):
    job_id = start(env, *cmd)
    res = ended(tmp_path, job_id)
    assert (res["state"], res["exit_code"], res["signal"]) == (state, code, sig)
    assert check(env, tmp_path).returncode == 0
    assert [e["state"] for e in events(tmp_path)] == [state]


def test_bad_sample_2_sigkill_of_the_unit_is_lost_and_woken_once(fake, env, tmp_path):
    job_id = start(env, "sleep", "30")
    fake.kill9(f"daj-{job_id}")
    wait_for(lambda: f"daj-{job_id}" not in fake.units())
    assert job_result(tmp_path / "state", job_id) is None
    p = check(env, tmp_path)
    assert "lost" in p.stdout
    check(env, tmp_path)
    assert [e["state"] for e in events(tmp_path)] == ["lost"]


def test_stop_ends_the_unit_and_the_stop_is_what_is_recorded(fake, env, tmp_path):
    job_id = start(env, "sleep", "30")
    wait_for(lambda: (fake.units().get(f"daj-{job_id}") or {}).get("pid"))
    p = run_cli(["stop", job_id], env)
    assert p.returncode == 0 and "stopped" in p.stdout
    assert ["systemctl", "--user", "stop", f"daj-{job_id}.service"] in fake.calls()
    wait_for(lambda: f"daj-{job_id}" not in fake.units())
    assert job_result(tmp_path / "state", job_id)["state"] == "stopped"
    check(env, tmp_path)
    assert [e["state"] for e in events(tmp_path)] == ["stopped"]


def test_no_user_bus_start_fails_in_one_line(tmp_path, monkeypatch):
    fake = install(tmp_path, monkeypatch, SHAPES, no_bus=True)
    p = run_cli(["start", "--", "true"], cli_env(tmp_path, str(fake.bin)))
    assert p.returncode == 1
    assert p.stderr.strip().endswith("Failed to connect to bus: No medium found")
    assert len(p.stderr.strip().splitlines()) == 1 and "Traceback" not in p.stderr


def test_no_user_bus_check_keeps_running_jobs_and_exits_1(tmp_path, monkeypatch):
    fake = install(tmp_path, monkeypatch, SHAPES, run=False)
    env = cli_env(tmp_path, str(fake.bin))
    job_id = start(env, "sleep", "30")
    conf = json.loads((fake.bin / "fake-config.json").read_text())
    (fake.bin / "fake-config.json").write_text(json.dumps(conf | {"no_bus": True}))
    p = check(env, tmp_path)
    assert p.returncode == 1 and "unit state unknown" in p.stdout
    assert job_result(tmp_path / "state", job_id) is None


def test_duplicate_unit_name_surfaces_the_captured_message(fake, tmp_path):
    u = SystemdUnits()
    u.start("daj-dup", ["sleep", "30"], cwd=str(tmp_path), setenv={}, max_runtime=60)
    with pytest.raises(UnitsError, match="already loaded or has a fragment file"):
        u.start("daj-dup", ["sleep", "30"], cwd=str(tmp_path), setenv={}, max_runtime=60)


def test_env_guard_refuses_a_variable_set_for_this_call(fake, env):
    p = run_cli(["start", "--", "true"], env, prefix="FOO=1")
    assert p.returncode == 2
    assert "FOO" in p.stderr and "--env FOO" in p.stderr
    assert not [c for c in fake.calls() if c[0] == "systemd-run"]


def test_env_guard_passes_with_env_and_the_unit_gets_the_value(fake, env, tmp_path):
    job_id = start(env, "sh", "-c", 'test "$FOO" = 1', opts=["--env", "FOO"], prefix="FOO=1")
    assert ended(tmp_path, job_id)["state"] == "done"


def test_ignore_env_lets_a_refused_variable_through_without_passing_it(fake, env, tmp_path):
    assert run_cli(["start", "--", "true"], env, prefix="FOO=1").returncode == 2
    job_id = start(env, "sh", "-c", 'test -z "$FOO"', opts=["--ignore-env", "FOO"], prefix="FOO=1")
    assert ended(tmp_path, job_id)["state"] == "done"


def test_start_from_an_interactive_shell_with_the_stock_ubuntu_bashrc(fake, env, tmp_path):
    """/etc/skel/.bashrc exports LS_COLORS, LESSOPEN and LESSCLOSE after the shell started."""
    rc = Path("/etc/skel/.bashrc")
    if not rc.is_file():
        pytest.skip("no /etc/skel/.bashrc on this host")
    # then a venv is activated in that shell: activate exports PS1
    script = 'test -n "$LESSOPEN$LS_COLORS" || exit 99; export PS1="(venv) $PS1"; "$@"; exit $?'
    p = subprocess.run(
        ["bash", "--rcfile", str(rc), "-i", "-c", script, "bash",
         sys.executable, "-m", "durable_jobs", "start", "--max-runtime", "30", "--", "true"],
        env=env, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL,
        start_new_session=True,  # no controlling terminal for the interactive shell
    )  # fmt: skip
    assert p.returncode == 0, p.stderr
    assert ended(tmp_path, p.stdout.strip())["state"] == "done"


def test_inherited_variable_is_not_flagged_and_does_not_reach_the_unit(fake, env, tmp_path):
    """The known gap: a variable the parent already had is not "set for this call"."""
    job_id = start(env | {"BAR": "1"}, "sh", "-c", 'test -z "$BAR"')
    assert ended(tmp_path, job_id)["state"] == "done"


def test_bad_sample_3_two_check_processes_at_once_notify_once(env, tmp_path):
    job_id = start(env, "true")
    ended(tmp_path, job_id)
    sink = tmp_path / "wakes.jsonl"
    spec = f"command:sh -c 'cat >> {sink}; sleep 2'"
    procs = [
        subprocess.Popen(
            [sys.executable, "-m", "durable_jobs", "check", "--notifier", spec, "--timeout", "20"],
            env=env,
            stdout=subprocess.PIPE,
            text=True,
        )  # fmt: skip
        for _ in range(2)
    ]
    outs = [p.communicate(timeout=60)[0] for p in procs]
    assert len(sink.read_text().splitlines()) == 1
    assert sum("notified" in o for o in outs) == 1


def test_status_and_tail_through_the_cli(env, tmp_path):
    job_id = start(env, "sh", "-c", "exit 0")
    ended(tmp_path, job_id)
    (tmp_path / "state/jobs" / job_id / "out.log").write_text("first\nsecond\n")
    st = run_cli(["status", job_id, "--json"], env)
    assert json.loads(st.stdout)[0]["state"] == "done"
    assert run_cli(["tail", job_id, "-n", "1"], env).stdout == "second\n"
