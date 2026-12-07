#!/usr/bin/env python3
"""
download_rmp_reports.py
=============================================================================
Downloads every PDF linked in the "Risk Management Plan Report" column of
E:\\gis_master\\analyses\\EPA_RMP_Galveston2024_PEDP.xlsx
(sheet "GalvestonCo" by default).

WHY THIS ISN'T A SIMPLE "READ THE CELL, DOWNLOAD THE URL" SCRIPT
    The cells in that column aren't plain URLs -- they're formulas like:

        =HYPERLINK(CONCATENATE("https://github.com/.../reports/",G2,"/",
                                A2,".pdf"), CONCATENATE(A2,".pdf"))

    The displayed text is just a filename; the real link is assembled at
    formula-evaluation time from OTHER cells in the row (State, Facility ID).
    So this script parses each row's CONCATENATE(...) call -- pulling out its
    literal-string pieces and cell references -- and reassembles the URL
    itself, rather than assuming a fixed column layout.

    It also converts the result from a GitHub "blob" URL (the human-facing
    file-viewer page, which returns HTML) to the matching "raw" URL (the
    actual file bytes) before downloading.

OUTPUT
    By default, PDFs are saved next to the source spreadsheet, in a sibling
    "RMP_reports" folder -- override with --outdir.

Standard library only -- no pip install needed. Python 3.8+ (needs openpyxl,
which is already on this machine; `pip install openpyxl` if it's ever not).

EXAMPLES
    python download_rmp_reports.py
    python download_rmp_reports.py --limit 3          # test on the first 3 rows
    python download_rmp_reports.py --outdir "D:\\rmp"  # save somewhere else
=============================================================================
"""
from __future__ import annotations

import argparse
import re
import sys
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

import openpyxl
from openpyxl.utils import column_index_from_string

DEFAULT_XLSX = r"E:\gis_master\analyses\EPA_RMP_Galveston2024_PEDP.xlsx"
DEFAULT_SHEET = "GalvestonCo"
DEFAULT_COLUMN = "Risk Management Plan Report"
UA = {"User-Agent": "Mozilla/5.0 (rmp-download script)"}

CELL_REF_RE = re.compile(r"^\$?([A-Za-z]+)\$?(\d+)$")


# --------------------------------------------------------------------------
# Formula parsing: pull the real target URL out of a HYPERLINK(CONCATENATE(...))
# formula, resolving cell references against that row's actual values.
# --------------------------------------------------------------------------
def extract_concatenate_args(formula: str) -> list[str]:
    """Return the raw, comma-separated arguments of the first CONCATENATE(...)
    call in a formula, respecting nested parens and quoted strings."""
    marker = "CONCATENATE("
    start = formula.index(marker) + len(marker)
    depth, i, in_quotes = 1, start, False
    while i < len(formula) and depth > 0:
        ch = formula[i]
        if ch == '"':
            in_quotes = not in_quotes
        elif not in_quotes:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
        i += 1
    inner = formula[start:i - 1]

    args, cur, depth, in_quotes = [], "", 0, False
    for ch in inner:
        if ch == '"':
            in_quotes = not in_quotes
            cur += ch
        elif not in_quotes and ch == "(":
            depth += 1
            cur += ch
        elif not in_quotes and ch == ")":
            depth -= 1
            cur += ch
        elif not in_quotes and depth == 0 and ch == ",":
            args.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        args.append(cur.strip())
    return args


def resolve_arg(arg: str, ws, row: int) -> str:
    """A CONCATENATE argument is either a "quoted literal" or a cell ref
    (relative refs like G2 use *that row's* number already; bare column
    refs would use `row`, included for completeness)."""
    if arg.startswith('"') and arg.endswith('"'):
        return arg[1:-1]
    m = CELL_REF_RE.match(arg)
    if m:
        col_letters, row_num = m.groups()
        col = column_index_from_string(col_letters.upper())
        val = ws.cell(row=int(row_num), column=col).value
        return "" if val is None else str(val)
    raise ValueError(f"unsupported CONCATENATE argument: {arg!r}")


def build_url_for_row(cell_value, ws, row: int) -> str | None:
    """Return the blob/report URL for one row's link cell, or None if the
    cell is empty / not a recognizable link."""
    if not cell_value:
        return None
    if isinstance(cell_value, str) and cell_value.startswith("="):
        formula = cell_value
        if "HYPERLINK(" not in formula or "CONCATENATE(" not in formula:
            print(f"  !! row {row}: formula doesn't match the expected "
                  f"HYPERLINK(CONCATENATE(...)) shape -- skipping: {formula!r}",
                  file=sys.stderr)
            return None
        args = extract_concatenate_args(formula)
        return "".join(resolve_arg(a, ws, row) for a in args)
    if isinstance(cell_value, str) and cell_value.startswith("http"):
        return cell_value  # already a plain URL, use as-is
    print(f"  !! row {row}: cell isn't a formula or URL -- skipping: {cell_value!r}",
          file=sys.stderr)
    return None


def github_blob_to_raw(url: str) -> str:
    """https://github.com/OWNER/REPO/blob/REF/path -> raw.githubusercontent.com equivalent."""
    m = re.match(r"^https://github\.com/([^/]+)/([^/]+)/blob/(.+)$", url)
    if m:
        owner, repo, rest = m.groups()
        return f"https://raw.githubusercontent.com/{owner}/{repo}/{rest}"
    return url


# --------------------------------------------------------------------------
# Download helper
# --------------------------------------------------------------------------
def download(url: str, dest: Path) -> tuple[bool, str]:
    tmp = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers=UA)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            ctype = resp.headers.get("Content-Type", "")
            with open(tmp, "wb") as fh:
                while True:
                    chunk = resp.read(1 << 16)
                    if not chunk:
                        break
                    fh.write(chunk)
    except Exception as exc:  # noqa: BLE001
        if tmp.exists():
            tmp.unlink()
        return False, str(exc)

    if tmp.stat().st_size == 0 or "text/html" in ctype:
        tmp.unlink()
        return False, f"unexpected response (content-type={ctype!r}, likely a 404/redirect page)"

    tmp.replace(dest)
    return True, f"{dest.stat().st_size / 1024:.0f} KB"


# --------------------------------------------------------------------------
def find_column(headers: list, name: str) -> int | None:
    for i, h in enumerate(headers, start=1):
        if h and name.lower() in str(h).lower():
            return i
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--xlsx", type=Path, default=Path(DEFAULT_XLSX))
    ap.add_argument("--sheet", default=DEFAULT_SHEET)
    ap.add_argument("--column", default=DEFAULT_COLUMN,
                    help="header text (substring match) of the link column")
    ap.add_argument("--header-row", type=int, default=1)
    ap.add_argument("--outdir", type=Path, default=None,
                    help="default: an 'RMP_reports' folder next to the xlsx")
    ap.add_argument("--limit", type=int, default=None,
                    help="only process the first N data rows (useful for testing)")
    args = ap.parse_args()

    if not args.xlsx.exists():
        print(f"!! file not found: {args.xlsx}", file=sys.stderr)
        return 1

    outdir = args.outdir or (args.xlsx.parent / "RMP_reports")
    outdir.mkdir(parents=True, exist_ok=True)

    print(f">> reading {args.xlsx} [{args.sheet}]")
    wb = openpyxl.load_workbook(args.xlsx, data_only=False)
    if args.sheet not in wb.sheetnames:
        print(f"!! sheet {args.sheet!r} not found. Available: {wb.sheetnames}", file=sys.stderr)
        return 1
    ws = wb[args.sheet]

    headers = [c.value for c in ws[args.header_row]]
    link_col = find_column(headers, args.column)
    if link_col is None:
        print(f"!! column matching {args.column!r} not found. Headers: {headers}", file=sys.stderr)
        return 1
    name_col = find_column(headers, "Facility Name")
    id_col = find_column(headers, "EPA Facility ID")
    print(f">> link column: {openpyxl.utils.get_column_letter(link_col)} ({headers[link_col-1]!r})")

    rows = range(args.header_row + 1, ws.max_row + 1)
    if args.limit:
        rows = list(rows)[: args.limit]

    ok = skipped = failed = empty = 0
    for row in rows:
        cell_value = ws.cell(row=row, column=link_col).value
        label = ws.cell(row=row, column=id_col).value if id_col else f"row {row}"
        if name_col:
            label = f"{label} ({ws.cell(row=row, column=name_col).value})"

        blob_url = build_url_for_row(cell_value, ws, row)
        if blob_url is None:
            if cell_value:
                failed += 1
            else:
                empty += 1
            continue

        raw_url = github_blob_to_raw(blob_url)
        fname = Path(urlparse(raw_url).path).name or f"row{row}.pdf"
        dest = outdir / fname

        if dest.exists() and dest.stat().st_size > 0:
            print(f"-- {label}: already have {fname}")
            skipped += 1
            continue

        print(f">> {label}: downloading {fname}")
        success, info = download(raw_url, dest)
        if success:
            print(f"   saved ({info})")
            ok += 1
        else:
            print(f"   !! failed: {info}", file=sys.stderr)
            failed += 1

    print()
    print(f"Done. downloaded={ok}  already-had={skipped}  failed={failed}  empty-cells={empty}")
    print(f"Files in: {outdir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
