#!/usr/bin/env bash
# download_tri_basic_plus_tx.sh
# --------------------------------------------------------------------------
# Downloads EPA TRI *Basic Plus* data files for every reporting year and
# extracts the Texas facility records.
#
# WHY IT WORKS THIS WAY:
#   EPA only publishes Basic Plus as NATIONAL zip files (one per year) -- the
#   old per-state Basic Plus downloads are gone. So this script pulls the
#   national zips, unzips them, and filters every table down to rows whose
#   "FACILITY STATE" column == TX.
#
# Each yearly zip (~50-70 MB) expands to ~350 MB of tab-delimited .txt files:
#   1a on-site releases / transfers     1b chemical activities & uses
#   2a waste-management totals          2b on-site treatment detail
#   3a off-site transfer detail         3b/3c POTW transfers
#   4  facility detail                  5  optional P2 info    6 misc optional
#
# OUTPUT (under $OUTDIR):
#   zips/us_<year>.zip        raw downloaded archives (kept, so reruns are cheap)
#   raw/<year>/*.txt          unzipped national tables (removed unless KEEP_RAW=1)
#   texas/<year>/*.txt        TX-only rows, original header line preserved
#
# CONFIG (environment variables):
#   OUTDIR      output root         (default /c/work/_projects/CEER/GalvestonLandscape/tri/basic-plus-tx)
#   START_YEAR  first year          (default 1987)
#   END_YEAR    last year           (default 2024 -- 2024 is preliminary data)
#   STATE       2-letter code       (default TX)
#   KEEP_RAW    keep national .txt  (default 0)
#
# USAGE:  bash download_tri_basic_plus_tx.sh
#         STATE=LA END_YEAR=2023 bash download_tri_basic_plus_tx.sh
# --------------------------------------------------------------------------
set -euo pipefail

OUTDIR="${OUTDIR:-/c/work/_projects/CEER/GalvestonLandscape/tri/basic-plus-tx}"
START_YEAR="${START_YEAR:-1987}"
END_YEAR="${END_YEAR:-2024}"
STATE="${STATE:-TX}"
KEEP_RAW="${KEEP_RAW:-0}"
PAGE="https://www.epa.gov/toxics-release-inventory-tri-program/tri-basic-plus-data-files-calendar-years-1987-present"

# Download helper: prefer wget, fall back to curl.
dl() { # dl <url> <outfile>
  if command -v wget >/dev/null 2>&1; then
    wget -q --show-progress -c -O "$2" "$1"
  else
    curl -fSL --retry 4 --retry-delay 3 -o "$2" "$1"
  fi
}

mkdir -p "$OUTDIR"/{zips,raw,texas}
cd "$OUTDIR"

echo ">> Fetching Basic Plus file list from EPA ..."
html="$(curl -fsSL "$PAGE")" || { echo "!! could not fetch EPA page" >&2; exit 1; }

# Parse the <option value="/system/files/.../us_<year>.zip"> list into year -> URL.
declare -A URL
while IFS= read -r path; do
  fname="${path##*/}"
  yr="$(printf '%s' "$fname" | grep -oE '[0-9]{4}' | head -1)"
  [ -n "$yr" ] && URL["$yr"]="https://www.epa.gov${path}"
done < <(printf '%s\n' "$html" | grep -oE '/system/files/[^"]*us_[0-9]{4}[^"]*\.zip')

[ "${#URL[@]}" -gt 0 ] || { echo "!! no Basic Plus files parsed from EPA page" >&2; exit 1; }
echo ">> found ${#URL[@]} yearly files on EPA's site"

for (( y=START_YEAR; y<=END_YEAR; y++ )); do
  url="${URL[$y]:-}"
  if [ -z "$url" ]; then
    echo "-- $y: not listed on EPA site, skipping"
    continue
  fi

  zip="zips/us_${y}.zip"
  if [ -s "$zip" ]; then
    echo ">> $y: zip already downloaded"
  else
    echo ">> $y: downloading $(basename "$url")"
    dl "$url" "$zip.part"
    mv "$zip.part" "$zip"
  fi

  echo ">> $y: unzipping + filtering to $STATE"
  rm -rf "raw/$y"; mkdir -p "raw/$y" "texas/$y"
  unzip -o -q "$zip" -d "raw/$y"

  # Filter each tab-delimited table to rows for $STATE, keeping the header line.
  # Column positions differ by file and by year, so locate the state column by
  # its header name at runtime ("FACILITY STATE", or plain "STATE" in file 4).
  while IFS= read -r -d '' f; do
    base="$(basename "$f")"
    awk -F'\t' -v st="$STATE" '
      function norm(s) { sub(/^[0-9]+\. +/, "", s); gsub(/^[ \t]+|[ \t]+$/, "", s); return s }
      NR == 1 {
        col = 0
        for (i = 1; i <= NF; i++) if (norm($i) == "FACILITY STATE") { col = i; break }
        if (!col) for (i = 1; i <= NF; i++) if (norm($i) == "STATE") { col = i; break }
        print
        next
      }
      col && norm($col) == st
    ' "$f" > "texas/$y/$base"
  done < <(find "raw/$y" -type f -iname '*.txt' -print0)

  [ "$KEEP_RAW" = "1" ] || rm -rf "raw/$y"
  echo ">> $y: done -> texas/$y/"
done

echo
echo "Finished. Texas Basic Plus tables are under: $OUTDIR/texas/<year>/"
echo "National zips retained in:                   $OUTDIR/zips/"
