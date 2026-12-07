#!/usr/bin/env python3
"""
download_tri_basic_plus_tx.py
=============================================================================
Downloads EPA TRI *Basic Plus* data files for every reporting year and
extracts the Texas facility records.

WHY IT WORKS THIS WAY
    EPA only publishes Basic Plus as NATIONAL zip files (one per year) -- the
    old per-state Basic Plus downloads are gone. So this script pulls the
    national zips, unzips them, and filters every table down to rows whose
    "FACILITY STATE" column == TX.

Each yearly zip (~50-70 MB) expands to ~350 MB of tab-delimited .txt files:
    1a on-site releases / transfers     1b chemical activities & uses
    2a waste-management totals          2b on-site treatment detail
    3a off-site transfer detail         3b/3c POTW transfers
    4  facility detail                  5  optional P2 info    6 misc optional

OUTPUT  (under --outdir)
    zips/us_<year>.zip     raw downloaded archives (kept, so reruns are cheap)
    raw/<year>/*.txt       unzipped national tables (removed unless --keep-raw)
    texas/<year>/*.txt     STATE-only rows, original header line preserved

Standard library only -- no pip install needed. Python 3.8+.

EXAMPLES
    python download_tri_basic_plus_tx.py
    python download_tri_basic_plus_tx.py --state LA --end-year 2023 --keep-raw
=============================================================================
"""
from __future__ import annotations

import argparse
import re
import shutil
import sys
import urllib.request
import zipfile
from pathlib import Path

EPA_PAGE = (
    "https://www.epa.gov/toxics-release-inventory-tri-program/"
    "tri-basic-plus-data-files-calendar-years-1987-present"
)
# <option value="/system/files/other-files/2025-11/us_2023.zip">
OPTION_RE = re.compile(r'/system/files/[^"\']*us_(\d{4})[^"\']*\.zip')
# Strip the leading "14. " numbering that prefixes every TRI column header.
HEADER_NUM_RE = re.compile(r"^\d+\.\s+")

UA = {"User-Agent": "Mozilla/5.0 (tri-download script)"}


def http_get(url: str) -> bytes:
    """Fetch a URL and return the raw body."""
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=120) as resp:
        return resp.read()


def download(url: str, dest: Path) -> None:
    """Stream a URL to a file, printing a simple progress line."""
    tmp = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=120) as resp:
        total = int(resp.headers.get("Content-Length", 0))
        done = 0
        with open(tmp, "wb") as fh:
            while True:
                chunk = resp.read(1 << 16)
                if not chunk:
                    break
                fh.write(chunk)
                done += len(chunk)
                if total:
                    pct = done * 100 // total
                    print(f"\r   {pct:3d}%  {done/1e6:7.1f} / {total/1e6:.1f} MB",
                          end="", flush=True)
                else:
                    print(f"\r   {done/1e6:7.1f} MB", end="", flush=True)
    print()
    tmp.replace(dest)


def discover_zip_urls() -> dict[int, str]:
    """Scrape the EPA page for the per-year national Basic Plus zip URLs."""
    html = http_get(EPA_PAGE).decode("utf-8", "replace")
    urls: dict[int, str] = {}
    for m in OPTION_RE.finditer(html):
        year = int(m.group(1))
        urls[year] = "https://www.epa.gov" + m.group(0)
    return urls


def normalize_header(name: str) -> str:
    """'14. FACILITY STATE' -> 'FACILITY STATE'."""
    return HEADER_NUM_RE.sub("", name).strip()


def find_state_column(header_fields: list[str]) -> int | None:
    """
    Locate the facility-state column by NAME (positions vary by file and year).
    Prefer 'FACILITY STATE'; fall back to a bare 'STATE' (used in file 4).
    """
    norm = [normalize_header(f) for f in header_fields]
    for i, n in enumerate(norm):
        if n == "FACILITY STATE":
            return i
    for i, n in enumerate(norm):
        if n == "STATE":
            return i
    return None


def filter_table(src: Path, dst: Path, state: str) -> tuple[int, int]:
    """
    Copy `src` -> `dst` keeping the header line plus every data row whose
    facility-state cell equals `state`. Returns (kept_rows, total_rows).

    Read/write as latin-1 so bytes round-trip untouched (these EPA files are
    Windows-1252) and we never choke on a stray non-UTF-8 byte.
    """
    kept = total = 0
    with open(src, "r", encoding="latin-1", newline="") as fin, \
         open(dst, "w", encoding="latin-1", newline="") as fout:
        header = fin.readline()
        fout.write(header)
        col = find_state_column(header.rstrip("\n").split("\t"))
        for line in fin:
            total += 1
            if col is None:
                continue
            parts = line.rstrip("\n").split("\t")
            if col < len(parts) and parts[col].strip().upper() == state:
                fout.write(line)
                kept += 1
    return kept, total


def iter_txt_files(root: Path):
    for p in sorted(root.rglob("*")):
        if p.is_file() and p.suffix.lower() == ".txt":
            yield p


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--outdir", type=Path,
                    default=Path(r"C:/work/_projects/tri/basic-plus-tx"))
    ap.add_argument("--start-year", type=int, default=1987)
    ap.add_argument("--end-year", type=int, default=2024,
                    help="2024 is EPA's preliminary dataset")
    ap.add_argument("--state", default="TX", help="2-letter facility state code")
    ap.add_argument("--keep-raw", action="store_true",
                    help="also keep the full unzipped national tables")
    args = ap.parse_args()

    state = args.state.upper()
    outdir: Path = args.outdir
    zips_dir = outdir / "zips"
    raw_dir = outdir / "raw"
    out_dir = outdir / "texas"
    for d in (zips_dir, raw_dir, out_dir):
        d.mkdir(parents=True, exist_ok=True)

    print(">> fetching Basic Plus file list from EPA ...")
    try:
        year_urls = discover_zip_urls()
    except Exception as exc:  # noqa: BLE001
        print(f"!! could not fetch/parse EPA page: {exc}", file=sys.stderr)
        return 1
    if not year_urls:
        print("!! no Basic Plus files parsed from EPA page", file=sys.stderr)
        return 1
    print(f">> found {len(year_urls)} yearly files on EPA's site")

    for year in range(args.start_year, args.end_year + 1):
        url = year_urls.get(year)
        if not url:
            print(f"-- {year}: not listed on EPA site, skipping")
            continue

        zip_path = zips_dir / f"us_{year}.zip"
        if zip_path.exists() and zip_path.stat().st_size > 0:
            print(f">> {year}: zip already downloaded")
        else:
            print(f">> {year}: downloading {url.rsplit('/', 1)[-1]}")
            download(url, zip_path)

        print(f">> {year}: unzipping + filtering to {state}")
        year_raw = raw_dir / str(year)
        year_out = out_dir / str(year)
        if year_raw.exists():
            shutil.rmtree(year_raw)
        year_raw.mkdir(parents=True)
        year_out.mkdir(parents=True, exist_ok=True)

        with zipfile.ZipFile(zip_path) as zf:
            zf.extractall(year_raw)

        for txt in iter_txt_files(year_raw):
            kept, total = filter_table(txt, year_out / txt.name, state)
            print(f"     {txt.name:<20} {kept:>7} / {total} rows")

        if not args.keep_raw:
            shutil.rmtree(year_raw)
        print(f">> {year}: done -> {year_out}")

    print()
    print(f"Finished. {state} Basic Plus tables under: {out_dir}\\<year>\\")
    print(f"National zips retained in:               {zips_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
