#!/usr/bin/env python3
"""
download_tri_basic_national.py
=============================================================================
Downloads EPA TRI *Basic* data files (the ~100-field flat CSV), NATIONAL
scope, one file per reporting year, straight from the Envirofacts bulk
download endpoint:

    https://data.epa.gov/efservice/downloads/tri/mv_tri_basic_download/<YEAR>_US/csv

One row per Form R / Form A submission (facility x chemical x year), with
release and waste-management quantities already summed into columns.

OUTPUT
    <outdir>/US_<year>.csv               ~40-70 MB each; ~2 GB for 1987-2024
    <outdir>/US_ALL_<start>-<end>.csv    only with --combine (header de-duped)

Standard library only -- no pip install needed. Python 3.8+.

EXAMPLES
    python download_tri_basic_national.py
    python download_tri_basic_national.py --combine
    python download_tri_basic_national.py --start-year 2010 --end-year 2024
=============================================================================
"""
from __future__ import annotations

import argparse
import sys
import urllib.request
from pathlib import Path

BASE = "https://data.epa.gov/efservice/downloads/tri/mv_tri_basic_download"
UA = {"User-Agent": "Mozilla/5.0 (tri-download script)"}


def download(url: str, dest: Path) -> None:
    """Stream a URL to <dest>.part, then rename into place."""
    tmp = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=180) as resp:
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


def looks_like_tri_csv(path: Path) -> bool:
    """The real file's first line starts with '1. YEAR,2. TRIFD,...'."""
    try:
        with open(path, "r", encoding="latin-1") as fh:
            return "YEAR" in fh.readline()[:200]
    except OSError:
        return False


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--outdir", type=Path,
                    default=Path(r"C:/work/_projects/tri/basic-national"))
    ap.add_argument("--start-year", type=int, default=1987)
    ap.add_argument("--end-year", type=int, default=2024,
                    help="2024 is EPA's preliminary dataset")
    ap.add_argument("--combine", action="store_true",
                    help="also write US_ALL_<start>-<end>.csv with one header")
    args = ap.parse_args()

    outdir: Path = args.outdir
    outdir.mkdir(parents=True, exist_ok=True)

    for year in range(args.start_year, args.end_year + 1):
        out = outdir / f"US_{year}.csv"
        if out.exists() and out.stat().st_size > 0 and looks_like_tri_csv(out):
            print(f">> {year}: already have {out.name} "
                  f"({out.stat().st_size/1e6:.0f} MB)")
            continue

        print(f">> {year}: downloading")
        url = f"{BASE}/{year}_US/csv"
        try:
            download(url, out)
        except Exception as exc:  # noqa: BLE001
            print(f"!! {year}: download failed: {exc}", file=sys.stderr)
            continue

        if looks_like_tri_csv(out):
            print(f">> {year}: saved {out.name} ({out.stat().st_size/1e6:.0f} MB)")
        else:
            bad = out.with_suffix(".csv.suspect")
            out.rename(bad)
            print(f"!! {year}: unexpected content -- left as {bad.name}",
                  file=sys.stderr)

    if args.combine:
        combined = outdir / f"US_ALL_{args.start_year}-{args.end_year}.csv"
        print(f">> building {combined.name}")
        wrote_header = False
        with open(combined, "w", encoding="latin-1", newline="") as out_fh:
            for year in range(args.start_year, args.end_year + 1):
                part = outdir / f"US_{year}.csv"
                if not (part.exists() and part.stat().st_size > 0):
                    continue
                with open(part, "r", encoding="latin-1", newline="") as in_fh:
                    header = in_fh.readline()
                    if not wrote_header:
                        out_fh.write(header)
                        wrote_header = True
                    shutil_copyfileobj(in_fh, out_fh)
        print(f">> {combined.name} -> {combined.stat().st_size/1e6:.0f} MB")

    print()
    print(f"Finished. Files in: {outdir}")
    return 0


def shutil_copyfileobj(src, dst, length: int = 1 << 20) -> None:
    """Copy the rest of a text stream in chunks (keeps memory flat on 2 GB files)."""
    while True:
        buf = src.read(length)
        if not buf:
            break
        dst.write(buf)


if __name__ == "__main__":
    raise SystemExit(main())
