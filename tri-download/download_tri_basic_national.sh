#!/usr/bin/env bash
# download_tri_basic_national.sh
# --------------------------------------------------------------------------
# Downloads EPA TRI *Basic* data files (the ~100-field flat CSV), NATIONAL
# scope, one file per reporting year, straight from the Envirofacts bulk
# download endpoint:
#
#   https://data.epa.gov/efservice/downloads/tri/mv_tri_basic_download/<YEAR>_US/csv
#
# One row per Form R / Form A submission (facility x chemical x year), with
# release and waste-management quantities already summed into columns.
#
# OUTPUT:  $OUTDIR/US_<year>.csv     (~40-70 MB each; ~2 GB for 1987-2024)
#          $OUTDIR/US_ALL_<start>-<end>.csv   (only if COMBINE=1)
#
# CONFIG (environment variables):
#   OUTDIR      output dir     (default /c/work/_projects/CEER/GalvestonLandscape/tri/basic-national)
#   START_YEAR  first year     (default 1987)
#   END_YEAR    last year      (default 2024 -- 2024 is preliminary data)
#   COMBINE     1 = also concatenate all years into one CSV, header de-duped
#
# USAGE:  bash download_tri_basic_national.sh
#         COMBINE=1 bash download_tri_basic_national.sh
# --------------------------------------------------------------------------
set -euo pipefail

OUTDIR="${OUTDIR:-/c/work/_projects/CEER/GalvestonLandscape/tri/basic-national}"
START_YEAR="${START_YEAR:-1987}"
END_YEAR="${END_YEAR:-2024}"
COMBINE="${COMBINE:-0}"
BASE="https://data.epa.gov/efservice/downloads/tri/mv_tri_basic_download"

# Download helper: prefer wget, fall back to curl.
dl() { # dl <url> <outfile>
  if command -v wget >/dev/null 2>&1; then
    wget -q --show-progress -O "$2" "$1"
  else
    curl -fSL --retry 4 --retry-delay 3 -o "$2" "$1"
  fi
}

mkdir -p "$OUTDIR"
cd "$OUTDIR"

for (( y=START_YEAR; y<=END_YEAR; y++ )); do
  out="US_${y}.csv"
  if [ -s "$out" ] && head -1 "$out" | grep -q "YEAR"; then
    echo ">> $y: already have $out ($(du -h "$out" | cut -f1))"
    continue
  fi

  echo ">> $y: downloading"
  if dl "${BASE}/${y}_US/csv" "$out.part"; then
    if head -1 "$out.part" | grep -q "YEAR"; then
      mv "$out.part" "$out"
      echo ">> $y: saved $out ($(du -h "$out" | cut -f1))"
    else
      echo "!! $y: unexpected content -- left as $out.part for inspection" >&2
    fi
  else
    echo "!! $y: download failed" >&2
    rm -f "$out.part"
  fi
done

if [ "$COMBINE" = "1" ]; then
  combined="US_ALL_${START_YEAR}-${END_YEAR}.csv"
  echo ">> building $combined"
  : > "$combined"
  first=1
  for (( y=START_YEAR; y<=END_YEAR; y++ )); do
    f="US_${y}.csv"
    [ -s "$f" ] || continue
    if [ "$first" = "1" ]; then cat "$f" >> "$combined"; first=0
    else tail -n +2 "$f" >> "$combined"; fi
  done
  echo ">> $combined -> $(du -h "$combined" | cut -f1)"
fi

echo
echo "Finished. Files in: $OUTDIR"
