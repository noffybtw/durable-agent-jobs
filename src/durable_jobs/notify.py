"""Notifiers: tell someone (an agent, a person, a queue) that a job has ended.

Every notifier returns one of three outcomes:
  accepted              the receiver has the event
  failed                it does not; the watcher retries on the schedule in retry.py
  timeout-after-accept  the receiver took the event but did not finish answering in time;
                        recorded as sent and never repeated (a retry here is a duplicate wake)

Kinds (spec string, as given to `djobs check --notifier`):
  file:PATH       append one JSON line per event (flock), always accepted unless the write fails
  command:CMD     run CMD with the event JSON on stdin. Exit status 0 = accepted. A first stdout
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
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

ACCEPTED = "accepted"
FAILED = "failed"
TIMEOUT_AFTER_ACCEPT = "timeout-after-accept"
DELIVERED = frozenset({ACCEPTED, TIMEOUT_AFTER_ACCEPT})
DEFAULT_TIMEOUT = 30.0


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
    def __init__(self, argv: list[str], timeout: float = DEFAULT_TIMEOUT):
        self.argv = argv
        self.timeout = timeout

    def send(self, event: dict) -> Outcome:
        try:
            proc = subprocess.Popen(
                self.argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
        except OSError as exc:
            return Outcome(FAILED, f"command: cannot start: {exc.__class__.__name__}")
        timed_out = False
        try:
            out, err = proc.communicate(json.dumps(event).encode() + b"\n", timeout=self.timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            out, err = proc.communicate()
        lines = out.decode("utf-8", "replace").splitlines()
        said_accepted = bool(lines) and lines[0].strip() == "accepted"
        if timed_out:
            if said_accepted:
                return Outcome(TIMEOUT_AFTER_ACCEPT, "command: accepted, then ran past the timeout")
            return Outcome(FAILED, "command: timed out before accepting")
        if proc.returncode == 0 or said_accepted:
            return Outcome(ACCEPTED)
        tail = err.decode("utf-8", "replace").strip().splitlines()
        why = tail[-1][:200] if tail else "no stderr"
        return Outcome(FAILED, f"command: exit status {proc.returncode}: {why}")


class WebhookNotifier:
    def __init__(self, url: str, timeout: float = DEFAULT_TIMEOUT):
        parts = urllib.parse.urlsplit(url)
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
