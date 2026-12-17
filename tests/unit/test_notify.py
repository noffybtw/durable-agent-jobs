from __future__ import annotations

import http.server
import json
import socket
import threading
import time
from pathlib import Path

import pytest

from durable_jobs import notify
from durable_jobs.notify import ACCEPTED, FAILED, TIMEOUT_AFTER_ACCEPT

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"
EVENT = {"event_id": "job-1:done", "job_id": "job-1", "state": "done"}


def test_spec_parsing_and_bad_specs():
    assert isinstance(notify.from_spec("file:/srv/e.jsonl"), notify.FileNotifier)
    c = notify.from_spec("command:sh -c 'exit 0'", 5)
    assert isinstance(c, notify.CommandNotifier) and c.argv == ["sh", "-c", "exit 0"]
    assert isinstance(notify.from_spec("webhook:http://127.0.0.1:9/x"), notify.WebhookNotifier)
    for bad in ("file:", "nothing", "smtp:x", "command:'", "webhook:ftp://x", "command:   "):
        with pytest.raises(notify.NotifierSpecError):
            notify.from_spec(bad)


@pytest.mark.parametrize("url", ["http://[::1", "http://127.0.0.1:abc/", "http://127.0.0.1:99999/"])
def test_webhook_url_that_does_not_parse_is_a_spec_error(url):
    with pytest.raises(notify.NotifierSpecError, match="webhook URL"):
        notify.from_spec(f"webhook:{url}")


def test_file_notifier_appends_one_json_line_per_event(tmp_path):
    n = notify.FileNotifier(tmp_path / "events.jsonl")
    assert n.send(EVENT).status == ACCEPTED
    assert n.send(EVENT | {"state": "failed"}).status == ACCEPTED
    lines = (tmp_path / "events.jsonl").read_text().splitlines()
    assert [json.loads(x)["state"] for x in lines] == ["done", "failed"]


def test_file_notifier_that_cannot_write_fails(tmp_path):
    out = notify.FileNotifier(tmp_path / "missing-dir" / "e.jsonl").send(EVENT)
    assert out.status == FAILED


def test_command_exit_zero_is_accepted_and_gets_the_event_on_stdin(tmp_path):
    sink = tmp_path / "got.json"
    n = notify.CommandNotifier(["sh", "-c", f"cat > {sink}"], timeout=10)
    assert n.send(EVENT).status == ACCEPTED
    assert json.loads(sink.read_text()) == EVENT


def test_command_non_zero_without_accept_line_fails_with_stderr_tail():
    out = notify.CommandNotifier(["sh", "-c", "echo gateway down >&2; exit 4"], 10).send(EVENT)
    assert out.status == FAILED and "exit status 4" in out.detail and "gateway down" in out.detail


def test_command_that_accepts_then_overruns_the_timeout_is_timeout_after_accept():
    started = time.monotonic()
    n = notify.CommandNotifier(["sh", "-c", "echo accepted; sleep 30"], timeout=1)
    out = n.send(EVENT)
    assert out.status == TIMEOUT_AFTER_ACCEPT
    assert time.monotonic() - started < 15  # the whole process group was killed


def test_command_that_exits_0_is_accepted_at_once_and_its_background_child_lives(tmp_path):
    pid_file = tmp_path / "child.pid"
    argv = ["sh", "-c", 'sleep 3 & echo $! > "$1"; exit 0', "sh", str(pid_file)]
    out = notify.CommandNotifier(argv, timeout=1).send(EVENT)
    assert out.status == ACCEPTED  # not timeout-after-accept: decided before the timeout
    time.sleep(0.5)  # a kill sent to the group would have landed by now
    assert _running(int(pid_file.read_text()))  # the woken turn is not killed


def test_command_that_accepts_and_leaves_a_setsid_child_returns_within_the_timeout():
    started = time.monotonic()
    argv = ["sh", "-c", "echo accepted; setsid sleep 6 & exit 0"]
    out = notify.CommandNotifier(argv, timeout=1).send(EVENT)
    assert out.status == ACCEPTED and time.monotonic() - started < 3


def test_command_killed_at_the_timeout_does_not_wait_for_a_setsid_child():
    started = time.monotonic()
    argv = ["sh", "-c", "setsid sleep 6 & sleep 30"]
    out = notify.CommandNotifier(argv, timeout=1).send(EVENT)
    assert out.status == FAILED and "timed out" in out.detail
    assert time.monotonic() - started < 4


def _running(pid: int) -> bool:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except FileNotFoundError:
        return False
    return stat.rsplit(")", 1)[1].split()[0] not in ("Z", "X")


def test_command_that_overruns_without_accepting_fails():
    out = notify.CommandNotifier(["sh", "-c", "sleep 30"], timeout=1).send(EVENT)
    assert out.status == FAILED and "timed out" in out.detail


def test_command_that_accepts_then_fails_is_still_delivered():
    out = notify.CommandNotifier(["sh", "-c", "echo accepted; exit 1"], 10).send(EVENT)
    assert out.status == ACCEPTED


def test_command_that_cannot_start_fails():
    out = notify.CommandNotifier(["/nonexistent/notifier"], 10).send(EVENT)
    assert out.status == FAILED and "cannot start" in out.detail


def test_example_append_notifier_accepts_and_appends(tmp_path):
    log = tmp_path / "wakes.jsonl"
    n = notify.CommandNotifier(["sh", str(EXAMPLES / "notify-append.sh"), str(log)], 10)
    assert n.send(EVENT).status == ACCEPTED
    assert n.send(EVENT).status == ACCEPTED
    assert len(log.read_text().splitlines()) == 2


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.got.append((self.headers["Idempotency-Key"], json.loads(body)))
        if self.server.delay:
            time.sleep(self.server.delay)
        self.send_response(self.server.code)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *a):
        pass


@pytest.fixture
def server():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    srv.got, srv.code, srv.delay = [], 200, 0
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv
    srv.shutdown()


@pytest.mark.allow_hosts(["127.0.0.1"])
@pytest.mark.parametrize(
    ("code", "status"),
    [(200, ACCEPTED), (202, ACCEPTED), (301, FAILED), (404, FAILED), (500, FAILED)],
)
def test_webhook_status_codes(server, code, status):
    server.code = code
    url = f"http://127.0.0.1:{server.server_address[1]}/wake"
    assert notify.WebhookNotifier(url, 10).send(EVENT).status == status
    assert server.got == [("job-1:done", EVENT)]


@pytest.mark.allow_hosts(["127.0.0.1"])
def test_webhook_sent_but_answered_after_the_timeout_is_timeout_after_accept(server):
    server.delay = 4
    url = f"http://127.0.0.1:{server.server_address[1]}/wake"
    assert notify.WebhookNotifier(url, 1).send(EVENT).status == TIMEOUT_AFTER_ACCEPT


@pytest.mark.allow_hosts(["127.0.0.1"])
def test_webhook_nobody_listening_fails():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    assert notify.WebhookNotifier(f"http://127.0.0.1:{port}/", 5).send(EVENT).status == FAILED
