"""Tests for scripts/check_results.py (CONVENTIONS 4.3), including its bad samples."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BAD = ROOT / "tests" / "bad_samples"
_spec = importlib.util.spec_from_file_location(
    "check_results", ROOT / "scripts" / "check_results.py"
)
check_results = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_results)

RESULTS = """# Results

| ID | Metric | Value | Unit | Command | Date (UTC) | Environment | Commit | Raw |
|----|--------|-------|------|---------|------------|-------------|--------|-----|
| R1 | eval pass rate | 17/20 | cases | `x run` | 2026-12-20 | E1 | a1b2c3d | results/r1/out.jsonl |
"""


def make_root(tmp_path: Path, readme: str, results: str = RESULTS, raw: bool = True) -> Path:
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "RESULTS.md").write_text(results)
    (tmp_path / "README.md").write_text(readme)
    if raw:
        (tmp_path / "results" / "r1").mkdir(parents=True)
        (tmp_path / "results" / "r1" / "out.jsonl").write_text("{}\n")
    return tmp_path


def test_marked_number_matching_row_passes(tmp_path):
    root = make_root(tmp_path, "# x - y\n\nEval: 17/20 cases [R1].\n")
    assert check_results.check(root) == []


def test_bad_sample_unmarked_metric_fails(tmp_path):
    root = make_root(tmp_path, (BAD / "readme_unmarked_metric.md").read_text())
    problems = check_results.check(root)
    assert any("'95%' has no [R<n>] marker" in p for p in problems)


def test_bad_sample_wrong_value_fails(tmp_path):
    root = make_root(tmp_path, (BAD / "readme_wrong_value.md").read_text())
    problems = check_results.check(root)
    assert any("18/20 [R1] differs" in p for p in problems)


def test_bad_sample_number_missing_from_results_fails(tmp_path):
    root = make_root(tmp_path, (BAD / "readme_missing_row.md").read_text())
    problems = check_results.check(root)
    assert any("[R2] has no row" in p for p in problems)


@pytest.mark.parametrize(
    "line",
    [
        "Runs 12 tests in CI.",
        "Costs $0.42 per run.",
        "p50 is 310 ms.",
        "3x faster.",
        "Used 9 calls.",
    ],
)
def test_each_metric_unit_needs_a_marker(tmp_path, line):
    root = make_root(tmp_path, f"# x - y\n\n{line}\n")
    assert check_results.check(root), line


@pytest.mark.parametrize(
    "line",
    [
        "Python 3.12 and v1.2.0, built in 2026.",
        "Port `8080`, status `404`.",
        "See [R1 row](docs/RESULTS.md).",
    ],
)
def test_versions_years_and_code_spans_pass(tmp_path, line):
    root = make_root(tmp_path, f"# x - y\n\n{line}\n")
    assert check_results.check(root) == []


def test_fenced_code_is_ignored(tmp_path):
    root = make_root(tmp_path, "# x - y\n\n```\n95% of cases\n```\n")
    assert check_results.check(root) == []


def test_duplicate_id_fails(tmp_path):
    row = RESULTS.strip().splitlines()[-1]
    root = make_root(tmp_path, "# x - y\n", RESULTS + row + "\n")
    assert any("duplicate ID R1" in p for p in check_results.check(root))


def test_empty_command_cell_fails(tmp_path):
    root = make_root(tmp_path, "# x - y\n", RESULTS.replace("`x run`", " "))
    assert any("empty Command cell" in p for p in check_results.check(root))


def test_missing_raw_path_fails(tmp_path):
    root = make_root(tmp_path, "# x - y\n", raw=False)
    assert any("raw path" in p for p in check_results.check(root))


def test_main_exit_codes(tmp_path, capsys):
    good = tmp_path / "good"
    good.mkdir()
    make_root(good, "# x - y\n\nEval: 17/20 cases [R1].\n")
    assert check_results.main(["--root", str(good)]) == 0
    bad = tmp_path / "bad"
    bad.mkdir()
    make_root(bad, (BAD / "readme_unmarked_metric.md").read_text())
    assert check_results.main(["--root", str(bad)]) == 1
    assert check_results.main(["--root", str(tmp_path / "missing")]) == 2
    assert "FAIL" in capsys.readouterr().out


def test_bad_sample_unbacked_numbers_fail(tmp_path):
    root = make_root(tmp_path, (BAD / "readme_unbacked_numbers.md").read_text())
    flagged = {p.split(":")[1] for p in check_results.check(root)}
    assert flagged == {"3", "4", "5", "6", "7", "8"}, flagged


def test_approved_phrase_needs_no_row(tmp_path):
    root = make_root(tmp_path, "# x - y\n\nStore: 2,000+ installs, 4.8 rating.\n")
    approved = ("2,000+ installs", "4.8 rating")
    assert check_results.check(root, approved) == []
    assert check_results.check(root)


def test_raw_outside_results_fails(tmp_path):
    root = make_root(tmp_path, "# x - y\n", RESULTS.replace("results/r1/out.jsonl", "."))
    assert any("not under results/" in p for p in check_results.check(root))
