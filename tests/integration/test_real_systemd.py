"""The CLI on a real systemd --user manager. Skipped where none answers (most CI runners).

Every unit gets the daj- prefix, --collect and a runtime limit; commands are sleep, true, false,
`sh -c 'exit N'` and `sh -c 'kill -9 $$'`.
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from durable_jobs.units import SystemdUnits, user_bus_env
from tests.helpers import cli_env, job_result, run_cli, wait_for

pytestmark = [
    pytest.mark.systemd,
    pytest.mark.skipif(
        not SystemdUnits().available(),
        reason="no systemd --user manager answers here (GitHub runners usually have none)",
    ),
]


@pytest.fixture
def env(tmp_path):
    import os

    bus = user_bus_env(os.environ, os.getuid())
    return cli_env(tmp_path, **{k: bus[k] for k in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")})


def start(env, *cmd, runtime="60"):
    p = run_cli(["start", "--max-runtime", runtime, "--", *cmd], env)
    assert p.returncode == 0, p.stderr
    return p.stdout.strip()


def unit_alive(env, job_id):
    p = subprocess.run(
        ["systemctl", "--user", "show", "-p", "ActiveState", "--value", f"daj-{job_id}.service"],
        env=env, capture_output=True, text=True,
    )  # fmt: skip
    return p.stdout.strip() in ("active", "activating", "deactivating")


def check(env, tmp_path):
    p = run_cli(["check", "--notifier", f"file:{tmp_path / 'events.jsonl'}"], env)
    assert p.returncode == 0, p.stdout + p.stderr
    return p.stdout


def events(tmp_path):
    p = tmp_path / "events.jsonl"
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


@pytest.mark.parametrize(
    ("cmd", "state", "code", "sig"),
    [
        (["true"], "done", 0, None),
        (["false"], "failed", 1, None),
        (["sh", "-c", "exit 3"], "failed", 3, None),
        (["sh", "-c", "kill -9 $$"], "failed", None, 9),
    ],
)
def test_real_unit_end_is_recorded_and_notified_once(env, tmp_path, cmd, state, code, sig):
    job_id = start(env, *cmd)
    res = wait_for(lambda: job_result(tmp_path / "state", job_id))
    assert (res["state"], res["exit_code"], res["signal"]) == (state, code, sig)
    wait_for(lambda: not unit_alive(env, job_id))
    check(env, tmp_path)
    check(env, tmp_path)
    assert [e["state"] for e in events(tmp_path)] == [state]


def test_real_job_outlives_the_process_that_started_it(env, tmp_path):
    job_id = start(env, "sleep", "3")  # `djobs start` has exited when start() returns
    assert unit_alive(env, job_id)
    assert job_result(tmp_path / "state", job_id) is None
    res = wait_for(lambda: job_result(tmp_path / "state", job_id), timeout=30)
    assert res["state"] == "done"


def test_bad_sample_2_real_sigkill_becomes_lost_with_one_wake(env, tmp_path):
    job_id = start(env, "sleep", "60")
    wait_for(lambda: unit_alive(env, job_id))
    subprocess.run(
        ["systemctl", "--user", "kill", "--signal=SIGKILL", f"daj-{job_id}.service"],
        env=env, check=True,
    )  # fmt: skip
    wait_for(lambda: not unit_alive(env, job_id))
    assert job_result(tmp_path / "state", job_id) is None
    assert "lost" in check(env, tmp_path)
    check(env, tmp_path)
    assert [e["state"] for e in events(tmp_path)] == ["lost"]


def test_real_stop(env, tmp_path):
    job_id = start(env, "sleep", "60")
    wait_for(lambda: unit_alive(env, job_id))
    p = run_cli(["stop", job_id], env)
    assert p.returncode == 0, p.stderr
    wait_for(lambda: not unit_alive(env, job_id))
    assert job_result(tmp_path / "state", job_id)["state"] == "stopped"
    check(env, tmp_path)
    assert [e["state"] for e in events(tmp_path)] == ["stopped"]


def test_real_runtime_limit_terminates_and_is_a_failure(env, tmp_path):
    job_id = start(env, "sleep", "60", runtime="2")
    res = wait_for(lambda: job_result(tmp_path / "state", job_id), timeout=40)
    assert res["state"] == "failed" and res["signal"] == 15
    assert "runtime limit" in res["detail"]


def test_bad_sample_3_real_two_checks_at_once_notify_once(env, tmp_path):
    job_id = start(env, "true")
    wait_for(lambda: job_result(tmp_path / "state", job_id))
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
    for p in procs:
        p.communicate(timeout=60)
    assert len(sink.read_text().splitlines()) == 1
