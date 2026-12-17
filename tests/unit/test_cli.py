from __future__ import annotations

import os

import pytest

from durable_jobs import cli, envguard, store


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
    assert err.startswith("djobs: ")


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ([], "djobs: error: the following arguments are required: command"),
        (["start", "--max-runtime", "x", "--", "true"], "djobs start: error: argument"),
        (["start", "--ignore-env", "1A", "--", "true"], "djobs: --ignore-env '1A': not a variable"),
    ],
)
def test_argument_errors_are_one_line_too(state, capsys, args, message):
    assert cli.main(args) == 2
    err = capsys.readouterr().err
    assert err.startswith(message) and len(err.strip().splitlines()) == 1


@pytest.mark.parametrize("url", ["http://[::1", "http://127.0.0.1:abc/"])
def test_webhook_url_that_does_not_parse_is_exit_2_before_any_attempt(state, capsys, url):
    d = state / "jobs" / "20260101-000000-cccccc"
    d.mkdir(parents=True)
    store.write_json(d / "job.json", {"id": d.name, "name": "x", "unit": "daj-none-cccccc"})
    store.write_json(d / "result.json", {"state": "done", "exit_code": 0})
    assert cli.main(["check", "--notifier", f"webhook:{url}"]) == 2
    err = capsys.readouterr().err
    assert err.startswith("djobs: webhook URL: ") and len(err.strip().splitlines()) == 1
    assert not (d / "notify.json").exists()


def test_wrong_shape_job_is_one_line_for_stop_and_an_unreadable_row_for_status(state, capsys):
    for name, body in [("20260101-000000-aaaaaa", {}), ("20260101-000000-zzzzzz", None)]:
        d = state / "jobs" / name
        d.mkdir(parents=True)
        good = {"id": name, "name": "ok", "unit": "daj-" + name}
        store.write_json(d / "job.json", good if body is None else body)
        if body is None:
            store.write_json(d / "result.json", {"state": "done", "exit_code": 0})
    assert cli.main(["stop", "20260101-000000-aaaaaa"]) == 1
    err = capsys.readouterr().err
    assert err.startswith("djobs: StoreError: job.json: 'id' missing") and err.count("\n") == 1
    assert cli.main(["status"]) == 1
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("20260101-000000-aaaaaa  unreadable  job.json: 'id' missing")
    assert out[1].startswith("20260101-000000-zzzzzz  done  exit 0")


def test_hidden_run_of_a_missing_job_dir_is_one_line(state, capsys):
    assert cli.main(["_run", str(state / "nonexistent")]) == 1
    err = capsys.readouterr().err
    assert err == "djobs: nonexistent: job.json missing\n"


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
