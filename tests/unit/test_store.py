from __future__ import annotations

import os
import stat
import threading

import pytest

from durable_jobs import store


def mode(p) -> int:
    return stat.S_IMODE(os.stat(p).st_mode)


def test_write_then_read_round_trip(tmp_path):
    p = tmp_path / "a.json"
    store.write_json(p, {"x": 1})
    assert store.read_json(p) == {"x": 1}
    assert store.read_json(tmp_path / "missing.json") is None


def test_a_file_that_is_not_utf8_is_a_store_error(tmp_path):
    p = tmp_path / "job.json"
    p.write_bytes(b'{"id": "\xff\xfe"}')
    with pytest.raises(store.StoreError, match="job.json: not valid UTF-8"):
        store.read_json(p)


def test_files_are_0600_and_dirs_0700_whatever_the_umask(tmp_path):
    old = os.umask(0)
    try:
        job_id, d = store.new_job_dir(tmp_path / "root", lambda: "job-a")
        store.write_json(d / "job.json", {})
        with store.job_lock(d):
            pass
        fd = store.open_log(d)
        os.close(fd)
    finally:
        os.umask(old)
    assert mode(tmp_path / "root") == 0o700
    assert mode(tmp_path / "root" / "jobs") == 0o700
    assert mode(d) == 0o700
    for name in ("job.json", "lock", "out.log"):
        assert mode(d / name) == 0o600, name


def test_a_failed_replace_leaves_the_old_content_whole(tmp_path, monkeypatch):
    p = tmp_path / "state.json"
    store.write_json(p, {"v": "old"})

    def boom(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(store.os, "replace", boom)
    with pytest.raises(OSError):
        store.write_json(p, {"v": "new" * 1000})
    assert store.read_json(p) == {"v": "old"}


def test_write_goes_through_a_temp_file_then_rename(tmp_path, monkeypatch):
    p = tmp_path / "state.json"
    store.write_json(p, {"v": "old"})
    seen = []
    real = os.replace

    def spy(src, dst):
        seen.append((os.path.basename(src), store.read_json(p)))
        real(src, dst)

    monkeypatch.setattr(store.os, "replace", spy)
    store.write_json(p, {"v": "new"})
    assert len(seen) == 1
    tmp_name, during = seen[0]
    assert tmp_name != "state.json" and tmp_name.endswith(".tmp")
    assert during == {"v": "old"}  # the target is never half-written


def test_corrupt_json_is_one_line_store_error(tmp_path):
    p = tmp_path / "bad.json"
    p.write_text('{"state": "do')
    with pytest.raises(store.StoreError, match="not valid JSON"):
        store.read_json(p)
    p.write_text("[1, 2]")
    with pytest.raises(store.StoreError, match="JSON object"):
        store.read_json(p)


def test_non_blocking_lock_is_busy_while_another_holder_has_it(tmp_path):
    held, release = threading.Event(), threading.Event()

    def holder():
        with store.job_lock(tmp_path):
            held.set()
            release.wait(10)

    t = threading.Thread(target=holder)
    t.start()
    held.wait(10)
    try:
        with pytest.raises(store.Busy), store.job_lock(tmp_path, blocking=False):
            pass
    finally:
        release.set()
        t.join()
    with store.job_lock(tmp_path, blocking=False):
        pass


def test_result_is_written_once(tmp_path):
    first = store.write_result_once(tmp_path, {"state": "stopped"})
    again = store.write_result_once(tmp_path, {"state": "failed"})
    assert first == again == {"state": "stopped"}
    assert store.read_json(tmp_path / "result.json") == {"state": "stopped"}


def test_new_job_dir_skips_a_taken_id(tmp_path):
    ids = iter(["same", "same", "other"])
    a, _ = store.new_job_dir(tmp_path, lambda: next(ids))
    b, _ = store.new_job_dir(tmp_path, lambda: next(ids))
    assert (a, b) == ("same", "other")


def test_state_root_from_env(tmp_path):
    assert store.default_root({"DURABLE_JOBS_DIR": "/srv/x"}) == store.Path("/srv/x")
    assert store.default_root({"XDG_STATE_HOME": "/srv/s"}) == store.Path("/srv/s/durable-jobs")
    assert store.default_root({"HOME": "/srv/h"}) == store.Path("/srv/h/.local/state/durable-jobs")
