"""Notifiers: tell someone (an agent, a person, a queue) that a job has ended.

Every notifier returns one of three outcomes:
  accepted              the receiver has the event
  failed                it does not; the watcher retries on the schedule in retry.py
  timeout-after-accept  the receiver took the event but did not finish answering in time;
                        recorded as sent and never repeated (a retry here is a duplicate wake)

Kinds (spec string, as given to `djobs check --notifier`):
  file:PATH       append one JSON line per event (flock), always accepted unless the write fails
  command:CMD     run CMD with the event JSON on stdin. Exit status 0 within the timeout =
                  accepted; a child it leaves in the background keeps running. A first stdout
                  line `accepted` means the event is delivered even if the command then fails or
                  runs past the timeout. Anything else = failed.
  webhook:URL     POST the event JSON (http or https) with an Idempotency-Key header. 2xx =
                  accepted; no connection or a non-2xx status = failed; no answer in time after
                  the request was sent = timeout-after-accept.
"""

from __future__ import annotations

import contextlib
import fcntl
import http.client
import json
import os
import shlex
import signal
import subprocess
import tempfile
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

ACCEPTED = "accepted"
FAILED = "failed"
TIMEOUT_AFTER_ACCEPT = "timeout-after-accept"
DELIVERED = frozenset({ACCEPTED, TIMEOUT_AFTER_ACCEPT})
DEFAULT_TIMEOUT = 30.0
KILL_WAIT = 5.0  # seconds to wait for a killed command to be reaped
READ_LIMIT = 4096  # bytes read from a command's stdout or stderr


@dataclass(frozen=True)
class Outcome:
    status: str
    detail: str = ""


class Notifier(Protocol):
    def send(self, event: dict) -> Outcome: ...


class NotifierSpecError(ValueError):
    pass


class FileNotifier:
    def __init__(self, path: Path):
        self.path = Path(path)

    def send(self, event: dict) -> Outcome:
        line = json.dumps(event, sort_keys=True) + "\n"
        try:
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as f:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX)
                f.write(line)
                f.flush()
                os.fsync(f.fileno())
        except OSError as exc:
            return Outcome(FAILED, f"file: {exc.strerror}")
        return Outcome(ACCEPTED)


class CommandNotifier:
    """The outcome comes from the exit status, not from the end of stdout: a command that exits 0
    and leaves a child in the background (the woken turn) is accepted at once and the child lives.
    stdin and stdout are temp files, so nothing waits for a pipe that a child still holds."""

    def __init__(self, argv: list[str], timeout: float = DEFAULT_TIMEOUT):
        self.argv = argv
        self.timeout = timeout

    def send(self, event: dict) -> Outcome:
        with (
            tempfile.TemporaryFile() as stdin,
            tempfile.TemporaryFile() as out,
            tempfile.TemporaryFile() as err,
        ):
            stdin.write(json.dumps(event).encode() + b"\n")
            stdin.flush()
            stdin.seek(0)
            return self._send(stdin, out, err)

    def _send(self, stdin, out, err) -> Outcome:
        try:
            proc = subprocess.Popen(
                self.argv, stdin=stdin, stdout=out, stderr=err, start_new_session=True
            )
        except OSError as exc:
            return Outcome(FAILED, f"command: cannot start: {exc.__class__.__name__}")
        code, timed_out = self._wait(proc)
        said_accepted = _first_line(out) == "accepted"
        if timed_out:
            if code == 0 or said_accepted:
                return Outcome(TIMEOUT_AFTER_ACCEPT, "command: accepted, then ran past the timeout")
            return Outcome(FAILED, "command: timed out before accepting")
        if code == 0 or said_accepted:
            return Outcome(ACCEPTED)
        tail = _tail(err).splitlines()
        why = tail[-1][:200] if tail else "no stderr"
        return Outcome(FAILED, f"command: exit status {code}: {why}")

    def _wait(self, proc: subprocess.Popen) -> tuple[int | None, bool]:
        """(exit status, timed out). The process group is killed only while the command itself
        still runs; the wait for the killed command is bounded too."""
        try:
            return proc.wait(timeout=self.timeout), False
        except subprocess.TimeoutExpired:
            pass
        code = proc.poll()  # it may have exited just after the timeout
        if code is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            with contextlib.suppress(subprocess.TimeoutExpired):
                code = proc.wait(timeout=KILL_WAIT)
        return code, True


def _first_line(f) -> str:
    """The first stdout line, from at most READ_LIMIT bytes; children may still be writing."""
    head = os.pread(f.fileno(), READ_LIMIT, 0)
    return head.split(b"\n", 1)[0].decode("utf-8", "replace").strip()


def _tail(f) -> str:
    size = os.fstat(f.fileno()).st_size
    return os.pread(f.fileno(), READ_LIMIT, max(0, size - READ_LIMIT)).decode("utf-8", "replace")


class WebhookNotifier:
    def __init__(self, url: str, timeout: float = DEFAULT_TIMEOUT):
        try:
            parts = urllib.parse.urlsplit(url)
            parts.port  # noqa: B018 - raises ValueError for a port that is not a number
        except ValueError as exc:
            raise NotifierSpecError(f"webhook URL: {exc}") from None
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise NotifierSpecError("webhook URL must be http:// or https:// with a host")
        self.parts = parts
        self.timeout = timeout

    def send(self, event: dict) -> Outcome:
        p = self.parts
        cls = http.client.HTTPSConnection if p.scheme == "https" else http.client.HTTPConnection
        conn = cls(p.hostname, p.port, timeout=self.timeout)
        path = (p.path or "/") + (f"?{p.query}" if p.query else "")
        body = json.dumps(event).encode()
        headers = {
            "Content-Type": "application/json",
            "Idempotency-Key": str(event.get("event_id", "")),
        }
        try:
            try:
                conn.connect()
                conn.request("POST", path, body=body, headers=headers)
            except (OSError, http.client.HTTPException) as exc:
                return Outcome(FAILED, f"webhook: not sent: {exc.__class__.__name__}")
            try:
                resp = conn.getresponse()
            except TimeoutError:
                return Outcome(TIMEOUT_AFTER_ACCEPT, "webhook: sent, no answer before the timeout")
            except (OSError, http.client.HTTPException) as exc:
                return Outcome(FAILED, f"webhook: no answer: {exc.__class__.__name__}")
            if 200 <= resp.status < 300:
                return Outcome(ACCEPTED)
            return Outcome(FAILED, f"webhook: HTTP {resp.status}")
        finally:
            conn.close()


def from_spec(spec: str, timeout: float = DEFAULT_TIMEOUT) -> Notifier:
    kind, sep, rest = spec.partition(":")
    if not sep or not rest:
        raise NotifierSpecError("notifier must be file:PATH, command:CMD or webhook:URL")
    if kind == "file":
        return FileNotifier(Path(rest))
    if kind == "command":
        try:
            argv = shlex.split(rest)
        except ValueError as exc:
            raise NotifierSpecError(f"command notifier: {exc}") from None
        if not argv:
            raise NotifierSpecError("command notifier: empty command")
        return CommandNotifier(argv, timeout)
    if kind == "webhook":
        return WebhookNotifier(rest, timeout)
    raise NotifierSpecError(f"unknown notifier kind {kind!r}: use file, command or webhook")
