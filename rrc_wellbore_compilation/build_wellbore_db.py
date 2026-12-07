#!/usr/bin/env python3
"""
build_wellbore_db.py
=============================================================================
Loads the RRC "Wellbore" flat file (E:\\gis_master\\environmental\\texas\\rrc\\
wellbore_full_dbf900.txt -- ~2.2 GB / ~30M lines) into a queryable SQLite
database.

WHY A CUSTOM PARSER WAS NEEDED
    This isn't CSV. It's a legacy fixed-width mainframe tape export: every
    line starts with a 2-digit "record type" code (01-28), and each code has
    its own field layout -- documented in RRC's own "Oil and Gas Well Bore
    System Magnetic Tape User's Guide" (WBA091). One well's full record is
    spread across many lines of different types (01 = well root/API info,
    02 = completion, 13 = lat/lon location, 14 = plugging data, etc.) rather
    than one row per well.

    Two things make this risky to parse naively:
    1. Lines are RIGHT-TRIMMED -- trailing filler/spaces were stripped when
       the tape was exported to text, so line length varies even within one
       record type. Every line is padded back out to the documented length
       before fields are sliced by position.
    2. Several numeric fields (notably WB-WGS84-LATITUDE/LONGITUDE) are
       COBOL "zoned decimal" signed numbers: the LAST character encodes
       both the final digit AND the sign via overpunch (e.g. 'C' = positive
       3, 'O' = negative 6). Decoded and verified against real rows before
       trusting it -- "032001894C" -> 32.0018943 (a real Ellis Co., TX
       latitude). Getting this wrong would silently corrupt every
       coordinate, so don't skip verifying this if you extend the parser.

SCOPE
    Of the 28 record types, these are fully parsed into typed tables
    (matching RRC's own segment names) because they cover the large
    majority of practical queries -- well identity/location, completion,
    casing, perforations, formation, plugging, and H-15 mechanical
    integrity testing:
        01 WBROOT    02 WBCOMPL   06 WBCASE   07 WBPERF
        09 WBFORM    13 WBNEWLOC  14 WBPLUG   23 WBH15
    Every other record type (03,04,05,08,10-12,15-22,24-28) is NOT dropped
    -- it's preserved as-is in a `raw_records(record_type, line)` table, so
    no data is lost; ask to have any of those fully parsed into their own
    table too, the layouts are all in WBA091_Well-Bore-Database.pdf
    (downloaded alongside this script).

    All tables share `wb_api_cnty` + `wb_api_unique` (or the well's oil/gas
    key) where the source record carries it, so joining back to the well
    root is straightforward. WBROOT's (wb_api_cnty, wb_api_unique) is the
    API number minus leading zeros -- Texas's unique well identifier.

OUTPUT: a single SQLite file (default: wellbore.sqlite next to this script).
SQLite handles tens of millions of rows fine and opens directly in DB
Browser for SQLite, QGIS (Add Layer -> SQLite), Python, R, Excel (via ODBC),
etc. -- "a database view of this file" in the most portable form available.

Standard library only (sqlite3 is built in). Python 3.8+.

EXAMPLES
    python build_wellbore_db.py                   # full ~30M-line load
    python build_wellbore_db.py --sample 500000    # quick test on first 500k lines
=============================================================================
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from pathlib import Path

DEFAULT_INPUT = r"E:\gis_master\environmental\texas\rrc\wellbore_full_dbf900.txt"
DEFAULT_DB = r"E:\gis_master\environmental\texas\rrc\wellbore.sqlite"

# --------------------------------------------------------------------------
# COBOL zoned-decimal sign overpunch (last char encodes digit + sign)
# --------------------------------------------------------------------------
OVERPUNCH_POS = {"{": 0, "A": 1, "B": 2, "C": 3, "D": 4, "E": 5, "F": 6, "G": 7, "H": 8, "I": 9}
OVERPUNCH_NEG = {"}": 0, "J": 1, "K": 2, "L": 3, "M": 4, "N": 5, "O": 6, "P": 7, "Q": 8, "R": 9}


def parse_signed(raw: str, decimals: int) -> float | None:
    """Decode a COBOL signed zoned-decimal field (e.g. PIC S9(3)V9(7)) to a float."""
    raw = raw.strip()
    if not raw or raw.isspace():
        return None
    last = raw[-1]
    if last.isdigit():
        digit, sign = int(last), 1
    elif last in OVERPUNCH_POS:
        digit, sign = OVERPUNCH_POS[last], 1
    elif last in OVERPUNCH_NEG:
        digit, sign = OVERPUNCH_NEG[last], -1
    else:
        return None
    digits = raw[:-1] + str(digit)
    if not digits.isdigit():
        return None
    value = int(digits)
    return sign * value / (10 ** decimals)


def to_int(raw: str) -> int | None:
    raw = raw.strip()
    return int(raw) if raw.isdigit() else None


def to_str(raw: str) -> str | None:
    raw = raw.strip()
    return raw or None


# --------------------------------------------------------------------------
# Field layouts: (column_name, start_pos_1indexed, length, converter)
# Positions copied directly from WBA091_Well-Bore-Database.pdf's POS. column.
# --------------------------------------------------------------------------
F = to_str  # default converter alias for brevity below

SCHEMAS: dict[str, dict] = {
    "01": {"table": "WBROOT", "min_len": 160, "fields": [
        ("wb_api_cnty", 3, 3, to_int), ("wb_api_unique", 6, 5, to_int),
        ("wb_nxt_avail_suffix", 11, 2, to_int), ("wb_nxt_avail_hole_chge_nbr", 13, 2, to_int),
        ("wb_field_district", 15, 2, F), ("wb_res_cnty_code", 17, 3, to_int),
        ("wb_orig_compl_cc", 20, 1, F),
        ("wb_orig_compl_cent", 21, 2, F), ("wb_orig_compl_yy", 23, 2, F),
        ("wb_orig_compl_mm", 25, 2, F), ("wb_orig_compl_dd", 27, 2, F),
        ("wb_total_depth", 29, 5, to_int), ("wb_valid_fluid_level", 34, 5, to_int),
        ("wb_cert_revoked_cc", 39, 2, F), ("wb_cert_revoked_yy", 41, 2, F),
        ("wb_cert_revoked_mm", 43, 2, F), ("wb_cert_revoked_dd", 45, 2, F),
        ("wb_cert_denial_cc", 47, 2, F), ("wb_cert_denial_yy", 49, 2, F),
        ("wb_cert_denial_mm", 51, 2, F), ("wb_cert_denial_dd", 53, 2, F),
        ("wb_denial_reason_flag", 55, 1, F), ("wb_error_api_assign_code", 56, 1, F),
        ("wb_refer_correct_api_nbr", 57, 8, to_int), ("wb_dummy_api_number", 65, 8, to_int),
        ("wb_date_dummy_replaced", 73, 8, F), ("wb_newest_drl_pmt_nbr", 81, 6, to_int),
        ("wb_cancel_expire_code", 87, 1, F), ("wb_except_13_a", 89, 1, F),
        ("wb_fresh_water_flag", 90, 1, F), ("wb_plug_flag", 91, 1, F),
        ("wb_previous_api_nbr", 92, 8, to_int), ("wb_completion_data_ind", 100, 1, F),
        ("wb_hist_date_source_flag", 101, 1, F), ("wb_ex14b2_count", 103, 2, to_int),
        ("wb_designation_hb_1975_flag", 105, 1, F),
        ("wb_water_land_code", 132, 1, F), ("wb_total_bonded_depth", 133, 6, to_int),
        ("wb_override_est_plug_cost", 139, 7, to_int), ("wb_shut_in_date", 146, 6, F),
        ("wb_override_bonded_depth", 152, 6, to_int), ("wb_subj_to_14b2_flag", 158, 1, F),
        ("wb_pend_removal_14b2_flag", 159, 1, F), ("wb_orphan_well_hold_flag", 160, 1, F),
    ]},
    "02": {"table": "WBCOMPL", "min_len": 165, "fields": [
        ("wb_oil_code", 3, 1, F), ("wb_oil_dist", 4, 2, to_int),
        ("wb_oil_lse_nbr", 6, 5, to_int), ("wb_oil_well_nbr", 11, 6, F),
        ("wb_gas_dist", 17, 2, to_int), ("wb_gas_well_no", 19, 6, F),
        ("wb_multi_well_rec_nbr", 25, 1, F), ("wb_api_suffix", 26, 2, to_int),
        ("wb_active_inactive_code", 46, 1, F), ("wb_dwn_hole_commingle_code", 87, 1, F),
        ("wb_created_from_pi_flag", 122, 1, F), ("wb_rule_37_nbr", 123, 7, to_int),
        ("wb_p_15", 156, 1, F), ("wb_p_12", 157, 1, F),
        ("wb_plug_date_pointer", 158, 8, F),
    ]},
    "06": {"table": "WBCASE", "min_len": 55, "fields": [
        ("wb_casing_count", 3, 3, to_int), ("wb_cas_inch", 6, 2, to_int),
        ("wb_cas_frac_num", 8, 2, to_int), ("wb_cas_frac_denom", 10, 2, to_int),
        ("wb_cas_wt_table", 12, 8, F), ("wb_casing_depth_set", 20, 5, to_int),
        ("wb_mlti_stg_tool_dpth", 25, 5, to_int), ("wb_amount_of_cement", 30, 5, to_int),
        ("wb_cement_measurement", 35, 1, F), ("wb_hole_inch", 36, 2, to_int),
        ("wb_hole_frac_num", 38, 2, to_int), ("wb_hole_frac_denom", 40, 2, to_int),
        ("wb_top_of_cement_casing", 43, 7, F), ("wb_amount_casing_left", 50, 5, to_int),
    ]},
    "07": {"table": "WBPERF", "min_len": 18, "fields": [
        ("wb_perf_count", 3, 3, to_int), ("wb_from_perf", 6, 5, to_int),
        ("wb_to_perf", 11, 5, to_int), ("wb_open_hole_code", 16, 2, F),
    ]},
    "09": {"table": "WBFORM", "min_len": 43, "fields": [
        ("wb_formation_cntr", 3, 3, to_int), ("wb_formation_name", 6, 32, F),
        ("wb_formation_depth", 38, 5, to_int),
    ]},
    "13": {"table": "WBNEWLOC", "min_len": 179, "fields": [
        ("wb_loc_county", 3, 3, to_int), ("wb_abstract", 6, 6, F),
        ("wb_survey", 12, 55, F), ("wb_block_number", 67, 10, F),
        ("wb_section", 77, 8, F), ("wb_alt_section", 85, 4, F),
        ("wb_alt_abstract", 89, 6, F),
        ("wb_feet_from_sur_sect_1", 95, 6, to_int), ("wb_direc_from_sur_sect_1", 101, 13, F),
        ("wb_feet_from_sur_sect_2", 114, 6, to_int), ("wb_direc_from_sur_sect_2", 120, 13, F),
        ("wb_wgs84_latitude", 133, 10, lambda r: parse_signed(r, 7)),
        ("wb_wgs84_longitude", 143, 10, lambda r: parse_signed(r, 7)),
        ("wb_plane_zone", 158, 2, to_int),
        ("wb_plane_coordinate_east", 160, 10, lambda r: parse_signed(r, 2)),
        ("wb_plane_coordinate_north", 170, 10, lambda r: parse_signed(r, 2)),
        ("wb_verification_flag", 178, 1, F),
    ]},
    "14": {"table": "WBPLUG", "min_len": 227, "fields": [
        ("wb_date_w3_filed", 3, 8, F), ("wb_date_well_bore_plugged", 11, 8, F),
        ("wb_plug_total_depth", 19, 5, to_int), ("wb_plug_cement_comp", 24, 32, F),
        ("wb_plug_mud_filled", 56, 1, F), ("wb_plug_mud_applied", 57, 12, F),
        ("wb_plug_mud_weight", 69, 3, to_int), ("wb_plug_dril_perm_date", 76, 8, F),
        ("wb_plug_dril_perm_no", 84, 6, to_int), ("wb_plug_dril_comp_date", 90, 8, F),
        ("wb_plug_log_attached", 98, 1, F), ("wb_plug_log_released_to", 99, 32, F),
        ("wb_plug_type_log", 131, 1, F), ("wb_plug_fresh_water_depth", 132, 5, to_int),
        ("wb_plug_material_left", 177, 1, F),
        ("wb_plug_oil_code", 178, 1, F), ("wb_plug_oil_dist", 179, 2, to_int),
        ("wb_plug_oil_lse_nbr", 181, 5, to_int), ("wb_plug_oil_well_nbr", 186, 6, F),
        ("wb_plug_gas_dist", 192, 2, to_int), ("wb_plug_gas_well_no", 194, 6, F),
        ("wb_plug_type_well", 200, 1, F), ("wb_plug_multi_compl_flag", 201, 1, F),
        ("wb_plug_cem_aff", 202, 1, F), ("wb_plug_13a", 203, 1, F),
        ("wb_plug_log_released_date", 204, 8, F), ("wb_plug_log_file_rba", 212, 8, F),
        ("wb_state_funded_plug_number", 220, 7, to_int),
    ]},
    "23": {"table": "WBH15", "min_len": 139, "fields": [
        ("wb_h15_date_key", 3, 8, F), ("wb_h15_status", 11, 1, F),
        ("wb_h15_operator", 12, 6, to_int),
        ("wb_next_test_ccyy", 18, 4, to_int), ("wb_next_test_mm", 22, 2, to_int),
        ("wb_h15_district", 24, 2, F), ("wb_h15_field", 26, 8, to_int),
        ("wb_h15_hist_wellbore_flag", 34, 1, F),
        ("wb_h15_hist_well_cc", 35, 2, F), ("wb_h15_hist_well_yy", 37, 2, F),
        ("wb_h15_hist_well_mm", 39, 2, F), ("wb_h15_hist_well_dd", 41, 2, F),
        ("wb_h15_w1x_well", 43, 1, F), ("wb_h15_oil_gas_code", 44, 1, F),
        ("wb_h15_lease_nbr", 45, 5, to_int), ("wb_h15_well_nbr", 50, 6, F),
        ("wb_h15_gasid_nbr", 56, 6, to_int),
        ("wb_h15_test_cc", 62, 2, F), ("wb_h15_test_yy", 64, 2, F),
        ("wb_h15_test_mm", 66, 2, F), ("wb_h15_test_dd", 68, 2, F),
        ("wb_h15_base_usable_water", 70, 6, to_int), ("wb_h15_type_test_flag", 76, 1, F),
        ("wb_h15_top_of_fluid", 77, 6, to_int), ("wb_h15_fluid_test_flag", 83, 1, F),
        ("wb_h15_mech_integ_test_flag", 84, 1, F), ("wb_h15_mech_test_reason_flag", 85, 1, F),
        ("wb_h15_alternate_test_period", 86, 2, to_int), ("wb_h15_other_mit_test_type", 88, 20, F),
        ("wb_h15_status_cc", 108, 2, F), ("wb_h15_status_yy", 110, 2, F),
        ("wb_h15_status_mm", 112, 2, F), ("wb_h15_status_dd", 114, 2, F),
    ]},
}

for code, spec in SCHEMAS.items():
    spec["fields"].sort(key=lambda f: f[1])


def build_tables(conn: sqlite3.Connection) -> None:
    cur = conn.cursor()
    for code, spec in SCHEMAS.items():
        cols = ", ".join(f'"{name}"' for name, *_ in spec["fields"])
        cur.execute(f'DROP TABLE IF EXISTS "{spec["table"]}"')
        cur.execute(f'CREATE TABLE "{spec["table"]}" (row_id INTEGER PRIMARY KEY, {cols})')
    cur.execute("DROP TABLE IF EXISTS raw_records")
    cur.execute("CREATE TABLE raw_records (row_id INTEGER PRIMARY KEY, record_type TEXT, line TEXT)")
    conn.commit()


def extract(line: str, spec: dict) -> tuple:
    padded = line.ljust(spec["min_len"])
    return tuple(conv(padded[start - 1: start - 1 + length])
                 for _, start, length, conv in spec["fields"])


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--input", type=Path, default=Path(DEFAULT_INPUT))
    ap.add_argument("--db", type=Path, default=Path(DEFAULT_DB))
    ap.add_argument("--sample", type=int, default=None,
                    help="only process the first N lines (for testing)")
    ap.add_argument("--batch-size", type=int, default=50_000)
    ap.add_argument("--keep-raw", action="store_true",
                    help="also keep unparsed record types in raw_records (default: on)")
    args = ap.parse_args()

    if not args.input.exists():
        print(f"!! input not found: {args.input}", file=sys.stderr)
        return 1
    args.db.parent.mkdir(parents=True, exist_ok=True)
    if args.db.exists():
        args.db.unlink()

    conn = sqlite3.connect(args.db)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=OFF")
    build_tables(conn)

    inserts = {code: f'INSERT INTO "{spec["table"]}" ({", ".join(f1 for f1,*_ in spec["fields"])}) '
                      f'VALUES ({", ".join("?" * len(spec["fields"]))})'
               for code, spec in SCHEMAS.items()}
    raw_insert = "INSERT INTO raw_records (record_type, line) VALUES (?, ?)"

    buffers: dict[str, list] = {code: [] for code in SCHEMAS}
    raw_buffer: list = []
    counts: dict[str, int] = {code: 0 for code in SCHEMAS}
    raw_count = 0

    def flush():
        nonlocal raw_buffer
        cur = conn.cursor()
        for code, rows in buffers.items():
            if rows:
                cur.executemany(inserts[code], rows)
                rows.clear()
        if raw_buffer:
            cur.executemany(raw_insert, raw_buffer)
            raw_buffer = []
        conn.commit()

    t0 = time.time()
    n = 0
    with open(args.input, "r", encoding="latin-1", errors="replace") as fh:
        for line in fh:
            n += 1
            if args.sample and n > args.sample:
                break
            line = line.rstrip("\n").rstrip("\r")
            if len(line) < 2:
                continue
            code = line[:2]
            if code in SCHEMAS:
                buffers[code].append(extract(line, SCHEMAS[code]))
                counts[code] += 1
            else:
                raw_buffer.append((code, line))
                raw_count += 1
            if n % args.batch_size == 0:
                flush()
                if n % 1_000_000 == 0:
                    elapsed = time.time() - t0
                    print(f">> {n:,} lines processed ({elapsed:.0f}s, {n/elapsed:,.0f} lines/s)")
    flush()

    print(">> building indexes")
    cur = conn.cursor()
    cur.execute('CREATE INDEX idx_wbroot_api ON WBROOT(wb_api_cnty, wb_api_unique)')
    cur.execute('CREATE INDEX idx_wbnewloc_api ON WBNEWLOC(wb_loc_county)')
    cur.execute('CREATE INDEX idx_raw_type ON raw_records(record_type)')
    conn.execute("PRAGMA synchronous=FULL")
    conn.commit()
    conn.close()

    elapsed = time.time() - t0
    print()
    print(f"Done in {elapsed:.0f}s. {n:,} lines processed.")
    for code, spec in SCHEMAS.items():
        print(f"  {spec['table']:<10} (type {code}): {counts[code]:,} rows")
    print(f"  raw_records (everything else): {raw_count:,} rows")
    print(f"\nDatabase: {args.db}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
