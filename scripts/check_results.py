"""Check that every number in README.md is backed by a row of docs/RESULTS.md.

Rules (CONVENTIONS section 4.3):
1. RESULTS.md table: unique IDs; Command, Date, Environment and Raw cells filled; Raw is a path
   under results/ that exists.
2. README.md outside fenced code: every [R<n>] marker names an existing row, and the number
   right before the marker equals that row's Value.
3. Every other number in README prose, link text, inline code and badge images (URL-decoded, so
   97%25 reads 97%) needs a [R<n>] marker right after it. Not counted as numbers: digits inside
   words (F1, p50, x86_64), versions (v1.2.0, 1.2.3, Python 3.12, >=3.12), years after a context
   word (in 2026, since 2025, Copyright 2026) and ISO dates, ports (port 5678, host:8080, a code
   span holding only 1024-65535), HTTP status codes (HTTP 404, a code span holding only a
   registered code), a section number at the start of a heading, ordered-list markers.
4. --approved FILE: phrases (one per line, # comments) that need no row, matched exactly.
   --readme-only: no RESULTS.md (a profile repo); every number needs a phrase or a pattern above.

Stdlib only. Usage: python scripts/check_results.py [--root DIR] [--approved FILE] [--readme-only].
Exit 0 clean, 1 findings, 2 setup error.
"""

from __future__ import annotations

import argparse
import re
import sys
import urllib.parse
from pathlib import Path

REQUIRED_CELLS = ("Command", "Date (UTC)", "Environment", "Raw")
MARKER = re.compile(r"\[R(\d+)\]")
NUMBER = re.compile(r"\$?\d[\d,]*(?:\.\d+)?(?:/\d[\d,]*)?%?")
ANY_NUMBER = re.compile(
    r"(?<![\w.:/\\-])[$€£]?\d(?:[\d,]*\d)?(?:\.\d+)*(?:/\d[\d,]*)?(?:%|\+|[xX](?![A-Za-z]))?"
)
MARKED_AFTER = re.compile(r"[^\[\d\n]{0,40}?\[R\d+\]")
INLINE_CODE = re.compile(r"`([^`\n]*)`")
IMAGE = re.compile(r"!\[([^\]]*)\]\(([^)\s]*)[^)]*\)")
LINK_TARGET = re.compile(r"\]\([^)\s]*\)|https?://\S+")
BADGE_HOST = re.compile(r"(?i)shields\.io|badgen\.net|badge\.fury\.io|/badge")
VERSION_CONTEXT = re.compile(
    r"(?i)(?:\b(?:python|node(?:\.js)?|npm|pip|pytest|ruff|n8n|ubuntu|debian|linux|macos|windows|chrome|"
    r"firefox|manifest|cli|claude|opus|sonnet|haiku|fable|whisper|postgres(?:ql)?|sqlite|docker|aiogram|"
    r"pydantic|fastapi|httpx|gitleaks|setuptools|version|release)\s?|[<>=!~]=?\s?)$"
)
YEAR_CONTEXT = re.compile(
    r"(?i)(?:\b(?:in|since|from|until|to|of|by|year|copyright|jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|"
    r"apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?"
    r"|\(c\)|©)\s*$"
)
HTTP_CODES = {
    "100",
    "101",
    "102",
    "103",
    "200",
    "201",
    "202",
    "203",
    "204",
    "205",
    "206",
    "207",
    "208",
    "226",
    "300",
    "301",
    "302",
    "303",
    "304",
    "305",
    "307",
    "308",
    "400",
    "401",
    "402",
    "403",
    "404",
    "405",
    "406",
    "407",
    "408",
    "409",
    "410",
    "411",
    "412",
    "413",
    "414",
    "415",
    "416",
    "417",
    "418",
    "421",
    "422",
    "423",
    "424",
    "425",
    "426",
    "428",
    "429",
    "431",
    "451",
    "500",
    "501",
    "502",
    "503",
    "504",
    "505",
    "506",
    "507",
    "508",
    "510",
    "511",
}


def normalise(value: str) -> str:
    return value.strip().strip("`").replace(",", "").lstrip("$").rstrip("%")


def parse_results(text: str) -> tuple[dict[str, dict[str, str]], list[str]]:
    """Return ({ID: row}, problems) for the first table whose header starts with ID."""
    rows: dict[str, dict[str, str]] = {}
    problems: list[str] = []
    header: list[str] | None = None
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip().startswith("|"):
            if header is not None and rows:
                break
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if header is None:
            if cells and cells[0] == "ID":
                header = cells
            continue
        if all(set(c) <= set("-: ") for c in cells):
            continue
        row = dict(zip(header, cells, strict=False))
        rid = row.get("ID", "")
        if not re.fullmatch(r"R\d+", rid):
            problems.append(f"RESULTS.md:{lineno}: bad ID {rid!r}")
            continue
        if rid in rows:
            problems.append(f"RESULTS.md:{lineno}: duplicate ID {rid}")
        for name in REQUIRED_CELLS:
            if not row.get(name, "").strip():
                problems.append(f"RESULTS.md:{lineno}: {rid} has an empty {name} cell")
        if not row.get("Value", "").strip():
            problems.append(f"RESULTS.md:{lineno}: {rid} has an empty Value cell")
        row["_line"] = str(lineno)
        rows[rid] = row
    if header is None:
        problems.append("RESULTS.md: no table with an ID column")
    return rows, problems


def readme_lines(text: str):
    """Yield (lineno, line) outside fenced code blocks."""
    fence = None
    for lineno, line in enumerate(text.splitlines(), 1):
        stripped = line.lstrip()
        if fence is None and (stripped.startswith("```") or stripped.startswith("~~~")):
            fence = stripped[:3]
            continue
        if fence is not None:
            if stripped.startswith(fence):
                fence = None
            continue
        yield lineno, line


def badge_text(target: str) -> str:
    url = urllib.parse.urlparse(urllib.parse.unquote(target))
    return re.sub(r"[-_/?&=]+", " ", f"{url.path} {url.query}")


def code_span(m: re.Match) -> str:
    body = m.group(1).strip()
    if body.isdigit() and (body in HTTP_CODES or 1024 <= int(body) <= 65535):
        return " "  # a port or an HTTP status code on its own in backticks
    return f" {m.group(1)} "


def prepare(raw: str) -> str:
    """Decode badge images, keep only the alt text of other images, drop link targets and URLs."""
    line = IMAGE.sub(
        lambda m: f"{m.group(1)} {badge_text(m.group(2)) if BADGE_HOST.search(m.group(2)) else ''}",
        raw,
    )
    line = LINK_TARGET.sub("]", line)
    return INLINE_CODE.sub(code_span, line)


def allowed(line: str, m: re.Match) -> bool:
    tok, s = m.group(), m.start()
    before, after = line[max(0, s - 40) : s], line[m.end() :]
    plain = not tok.startswith(("$", "€", "£")) and not tok.endswith(("%", "x", "X"))
    digits = tok.lstrip("$€£").rstrip("%+xX")
    if re.fullmatch(r"\d+(?:\.\d+){2,}", digits):
        return True  # 1.2.3, 127.0.0.1
    if plain and re.fullmatch(r"\d+(?:\.\d+)*", digits) and VERSION_CONTEXT.search(before):
        return True  # Python 3.12, Node 24, >=3.12
    if (
        tok == digits
        and re.fullmatch(r"(?:19|20)\d\d", digits)
        and (
            YEAR_CONTEXT.search(before)
            or re.match(r"-\d\d\b", after)
            or re.match(r"\s*-\s*(?:19|20)\d\d\b", after)
        )
    ):
        return True  # in 2026, 2026-12-15, 2025-2026
    if tok == digits and digits.isdigit():
        if 1 <= int(digits) <= 65535 and re.search(r"(?i)\bport\s*$", before):
            return True
        if digits in HTTP_CODES and re.search(r"(?i)\b(?:http|status|code)\s*$", before):
            return True
    head = re.match(r"\s*#{1,6}\s+", line) or re.match(r"\s*(?=\d{1,2}[.)]\s)", line)
    return bool(head) and s == head.end() and re.fullmatch(r"\d+(?:\.\d+)*", digits) is not None


def check_readme(
    text: str, rows: dict[str, dict[str, str]], approved: tuple[str, ...] = ()
) -> list[str]:
    problems: list[str] = []
    for lineno, raw in readme_lines(text):
        line = prepare(raw)
        for m in MARKER.finditer(line):
            rid = f"R{m.group(1)}"
            if rid not in rows:
                problems.append(f"README.md:{lineno}: marker [{rid}] has no row in RESULTS.md")
                continue
            before = MARKER.split(line[: m.start()])[-1]
            numbers = NUMBER.findall(before)
            if not numbers:
                problems.append(f"README.md:{lineno}: marker [{rid}] has no number before it")
            elif normalise(numbers[-1]) != normalise(rows[rid].get("Value", "")):
                problems.append(
                    f"README.md:{lineno}: {numbers[-1]} [{rid}] differs from RESULTS.md "
                    f"value {rows[rid].get('Value', '')!r}"
                )
        spans = [(a.start(), a.end()) for p in approved for a in re.finditer(re.escape(p), line)]
        for m in ANY_NUMBER.finditer(line):
            if MARKED_AFTER.match(line, m.end()) or allowed(line, m):
                continue
            if any(a <= m.start() and m.end() <= b for a, b in spans):
                continue
            problems.append(f"README.md:{lineno}: number {m.group()!r} has no [R<n>] marker")
    return problems


def read_approved(path: Path | None) -> tuple[str, ...]:
    if path is None:
        return ()
    lines = path.read_text(encoding="utf-8").splitlines()
    return tuple(ln.strip() for ln in lines if ln.strip() and not ln.lstrip().startswith("#"))


def check(root: Path, approved: tuple[str, ...] = (), readme_only: bool = False) -> list[str]:
    readme = root / "README.md"
    results = root / "docs" / "RESULTS.md"
    for path in (readme,) if readme_only else (readme, results):
        if not path.is_file():
            raise FileNotFoundError(path.relative_to(root).as_posix())
    rows: dict[str, dict[str, str]] = {}
    problems: list[str] = []
    if not readme_only:
        rows, problems = parse_results(results.read_text(encoding="utf-8"))
    for rid, row in rows.items():
        raw = row.get("Raw", "").strip().strip("`")
        parts = Path(raw).parts
        if raw and (len(parts) < 2 or parts[0] != "results" or ".." in parts):
            problems.append(
                f"RESULTS.md:{row['_line']}: {rid} raw path {raw!r} is not under results/"
            )
        elif raw and not (root / raw).exists():
            problems.append(f"RESULTS.md:{row['_line']}: {rid} raw path {raw!r} does not exist")
    problems += check_readme(readme.read_text(encoding="utf-8"), rows, approved)
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--approved", type=Path)
    parser.add_argument("--readme-only", action="store_true")
    args = parser.parse_args(argv)
    try:
        problems = check(args.root, read_approved(args.approved), args.readme_only)
    except FileNotFoundError as exc:
        print(f"check_results: missing {exc}", file=sys.stderr)
        return 2
    for problem in problems:
        print(problem)
    print(f"check_results: {'FAIL' if problems else 'OK'} ({len(problems)} problems)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
