from __future__ import annotations

import os

import pytest

from durable_jobs import cli, envguard


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("DURABLE_JOBS_DIR", str(tmp_path / "state"))
    monkeypatch.delenv("DURABLE_JOBS_NOTIFIER", raising=False)
    monkeypatch.setattr(envguard, "parent_environ", lambda: dict(os.environ))
    return tmp_path / "state"


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["check"], "check needs --notifier"),
        (["check", "--notifier", "smtp:x"], "unknown notifier kind"),
        (["check", "--notifier", "file:/x", "--timeout", "0"], "--timeout must be"),
        (["start"], "start needs a command"),
        (["start", "--env", "NOT_SET_ANYWHERE_X", "--", "true"], "not set in this environment"),
        (["start", "--env", "1BAD=x", "--", "true"], "not a variable name"),
        (["start", "--max-runtime", "0", "--", "true"], "--max-runtime must be"),
        (["start", "--cwd", "/nonexistent-dir-x", "--", "true"], "not a directory"),
        (["stop", "20260101-000000-abcdef"], "no such job"),
        (["tail", "../x"], "not a job id"),
        (["status", "--", "true"], "only start takes a command"),
    ],
)
def test_bad_usage_is_one_line_and_exit_2(state, capsys, args, message):
    assert cli.main(args) == 2
    err = capsys.readouterr().err
    assert message in err and len(err.strip().splitlines()) == 1


def test_env_guard_refuses_in_process(state, capsys, monkeypatch):
    monkeypatch.setenv("FOO", "1")
    monkeypatch.setattr(envguard, "parent_environ", lambda: {})
    assert cli.main(["start", "--", "true"]) == 2
    assert "--env FOO" in capsys.readouterr().err


def test_status_with_no_jobs(state, capsys):
    assert cli.main(["status"]) == 0
    assert capsys.readouterr().out == "no jobs\n"


def test_unknown_option_is_exit_2_without_traceback(state, capsys):
    assert cli.main(["start", "--no-such-option", "--", "true"]) == 2
    assert "Traceback" not in capsys.readouterr().err


def test_console_script_names_are_not_shell_builtins():
    import subprocess
    import tomllib
    from pathlib import Path

    project = tomllib.loads((Path(__file__).resolve().parents[2] / "pyproject.toml").read_text())
    names = set(project["project"]["scripts"])
    taken = set(
        subprocess.run(
            ["bash", "-c", "compgen -b; compgen -k"], capture_output=True, text=True, check=True
        ).stdout.split()
    )
    assert names and not names & taken, names & taken
