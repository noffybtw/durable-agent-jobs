"""docs/RESULTS.md values must be what their raw files say (CONVENTIONS 4.2). One test, not
parametrized, so the test count does not change when rows are added."""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HEADER = ["ID", "Metric", "Value", "Unit", "Command", "Date", "Environment", "Commit", "Raw"]


def rows() -> list[dict[str, str]]:
    text = (ROOT / "docs" / "RESULTS.md").read_text()
    lines = [ln for ln in text.splitlines() if ln[:3] == "| R"]
    return [
        dict(zip(HEADER, [c.strip() for c in ln.strip("|").split("|")], strict=True))
        for ln in lines
    ]


def raw_value(row: dict[str, str]) -> str:
    raw = (ROOT / row["Raw"].strip("`")).read_text()
    metric = row["Metric"]
    if metric.endswith("tests passed"):
        return re.search(r"(\d+) passed", raw).group(1)
    if metric.endswith("tests skipped"):
        return re.search(r"(\d+) skipped", raw).group(1)
    if metric.startswith("reliability matrix"):
        return json.loads(raw.splitlines()[-1])["summary"]
    raise AssertionError(f"no reader for metric {metric!r}")


def test_every_results_value_is_read_from_its_raw_file():
    for row in rows():
        assert row["Value"] == raw_value(row), row["ID"]
