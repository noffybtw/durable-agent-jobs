"""Job state on disk: one directory per job, JSON written by atomic replace, one flock per job.

Layout under the state root:
  jobs/<id>/job.json      what to run and where (written by `start`)
  jobs/<id>/result.json   how it ended: done / failed / stopped / lost / start-failed (written once)
  jobs/<id>/notify.json   notification state for that end
  jobs/<id>/out.log       stdout and stderr of the command
  jobs/<id>/lock          flock target; every read-decide-write of one job holds it
Directories are created 0700, files 0600, whatever the umask.
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import json
import os
import secrets
from collections.abc import Iterator
from pathlib import Path

DIR_MODE = 0o700
FILE_MODE = 0o600


class StoreError(Exception):
    """State that cannot be read or written; the message is one line."""


class Busy(Exception):
    """Another process holds the job lock."""


def default_root(env: dict[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    if env.get("DURABLE_JOBS_DIR"):
        return Path(env["DURABLE_JOBS_DIR"])
    base = env.get("XDG_STATE_HOME") or str(
        Path(env.get("HOME", "~")).expanduser() / ".local/state"
    )
    return Path(base) / "durable-jobs"


def ensure_dir(path: Path) -> Path:
    path.mkdir(mode=DIR_MODE, parents=True, exist_ok=True)
    os.chmod(path, DIR_MODE)
    return path


def jobs_dir(root: Path) -> Path:
    ensure_dir(root)
    return ensure_dir(root / "jobs")


def write_json(path: Path, data: dict) -> None:
    """Write to a new temp file in the same directory, fsync, then rename over the target."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, FILE_MODE)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, sort_keys=True)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    dfd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


def read_json(path: Path) -> dict | None:
    """The JSON object in `path`, None if there is no file; anything unreadable is a StoreError."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise StoreError(f"{path.name}: cannot read: {exc.strerror}") from None
    try:
        data = json.loads(raw.decode("utf-8"))
    except UnicodeDecodeError:
        raise StoreError(f"{path.name}: not valid UTF-8") from None
    except ValueError:
        raise StoreError(f"{path.name}: not valid JSON") from None
    if not isinstance(data, dict):
        raise StoreError(f"{path.name}: expected a JSON object")
    return data


@contextlib.contextmanager
def job_lock(job_dir: Path, *, blocking: bool = True) -> Iterator[None]:
    """Exclusive flock on <job>/lock. Non-blocking: raises Busy while another holder has it."""
    fd = os.open(job_dir / "lock", os.O_RDWR | os.O_CREAT, FILE_MODE)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        except OSError as exc:
            if exc.errno in (errno.EWOULDBLOCK, errno.EAGAIN):
                raise Busy(job_dir.name) from None
            raise
        yield
    finally:
        os.close(fd)


def new_job_dir(root: Path, job_id_factory) -> tuple[str, Path]:
    """Create a fresh job directory; a name that already exists gets a new id."""
    parent = jobs_dir(root)
    for _ in range(100):
        job_id = job_id_factory()
        path = parent / job_id
        try:
            path.mkdir(mode=DIR_MODE)
        except FileExistsError:
            continue
        os.chmod(path, DIR_MODE)
        return job_id, path
    raise StoreError("could not find a free job id")


def list_jobs(root: Path) -> list[Path]:
    parent = root / "jobs"
    if not parent.is_dir():
        return []
    return sorted(p for p in parent.iterdir() if p.is_dir() and not p.name.startswith("."))


def write_result_once(job_dir: Path, result: dict) -> dict:
    """Store the end of a job unless one is stored already; return the stored one.
    The caller holds the job lock."""
    path = job_dir / "result.json"
    existing = read_json(path)
    if existing is not None:
        return existing
    write_json(path, result)
    return result


def open_log(job_dir: Path) -> int:
    return os.open(job_dir / "out.log", os.O_WRONLY | os.O_CREAT | os.O_APPEND, FILE_MODE)


def tail(job_dir: Path, lines: int) -> list[str]:
    try:
        data = (job_dir / "out.log").read_bytes()
    except FileNotFoundError:
        return []
    text = data[-64 * 1024 :].decode("utf-8", "replace")
    return text.splitlines()[-lines:] if lines > 0 else []
