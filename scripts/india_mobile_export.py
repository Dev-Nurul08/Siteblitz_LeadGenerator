"""
India mobile-number export - every Overture place in India that lists an Indian mobile number, as
Excel-sized CSV parts plus one summary, for enrichment.

Input:  <out>/_work/by_country/country=IN/*.parquet   (made by `scripts/world_extract.py split`)
Output: <out>/india/IN_mobile_places_partNN_of_MM.csv (<= 1,000,000 rows each, UTF-8 with BOM)
        <out>/india/IN_mobile_summary.csv             (all-India row + one row per state)
        <out>/india/IN_mobile_counts.txt              (how many numbers were kept / dropped and why)
        <out>/india/READY.txt                         (absolute paths of the CSV parts; written last)

Phone rules:
  - A number is reduced to its 10-digit national form (+91 / 0091 / 91 / trunk 0 removed) and written
    as +91XXXXXXXXXX.
  - Mobile = 10 digits starting 6-9 that libphonenumber does NOT call a fixed line. Why: Indian STD codes
    also start with 6, 7 or 8 (0755 Bhopal, 079 Ahmedabad, 080 Bengaluru), so "0755 2551234" is 10
    digits starting 7 but is a landline. The count of such numbers is in IN_mobile_counts.txt.
  - Every other Indian number (10 digits starting 1-5, or a fixed line starting 6-8, or 1800/1860
    toll-free) goes to the `landlines` column. Foreign (+CC other than 91) and malformed numbers are dropped.
  - One row per place; `mobile` is the first mobile the place lists, `other_mobiles` the rest.
    Places are de-duplicated by mobile + name (case and spacing ignored), keeping the highest confidence.

State, city, website and social columns come from world_extract._export_sql, so they match the country
export (ISO state names, "same city" state guess, own website vs listing/social links).

Needs: duckdb, pycountry, phonenumbers (pure Python).
Usage:  python scripts/india_mobile_export.py [--out E:/SiteBlitz-World-Business-Data] [--memory-limit 3GB]
"""

import argparse
import csv
import ctypes
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Optional

import duckdb
import phonenumbers

sys.path.insert(0, str(Path(__file__).resolve().parent))
import world_extract as wx  # noqa: E402  (same scripts folder)

ROWS_PER_PART = wx.ROWS_PER_PART
BOM = wx.BOM
SOCIAL_COLS = list(wx.SOCIAL)

# Separators between several numbers written in one phone field ("98250 12345, 0261 2345678").
_SPLIT = re.compile(r"[,;/|]|\s+or\s+|\s+and\s+", re.IGNORECASE)
_TOLL_FREE = re.compile(r"^(1800|1860)\d{6,7}$")


def free_ram_mb() -> Optional[int]:
    """Free physical memory in MB (Windows; None elsewhere). Same check as scripts/pool_e1.py."""
    if sys.platform != "win32":
        return None

    class MemoryStatus(ctypes.Structure):
        _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total_phys", ctypes.c_ulonglong),
                    ("avail_phys", ctypes.c_ulonglong), ("total_page", ctypes.c_ulonglong),
                    ("avail_page", ctypes.c_ulonglong), ("total_virtual", ctypes.c_ulonglong),
                    ("avail_virtual", ctypes.c_ulonglong), ("avail_extended", ctypes.c_ulonglong)]

    status = MemoryStatus()
    status.length = ctypes.sizeof(MemoryStatus)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return None
    return status.avail_phys // (1024 * 1024)


def _one(piece: str) -> tuple[str, str]:
    """(number, kind) for one written number. kind: mobile | landline | foreign | invalid | fixed_6to8."""
    digits = re.sub(r"\D", "", piece)
    if not digits:
        return "", "invalid"
    if piece.strip().startswith("+"):
        if not digits.startswith("91"):
            return "", "foreign"
        nat = digits[2:]
    elif digits.startswith("0091"):
        nat = digits[4:]
    elif len(digits) == 12 and digits.startswith("91"):
        nat = digits[2:]
    else:
        nat = digits
    if len(nat) == 11 and nat.startswith("0"):
        nat = nat[1:]  # trunk prefix: 09825012345, 02612345678, "+91 (0) 98250..."
    if _TOLL_FREE.match(nat):
        return nat, "landline"
    if len(nat) != 10 or nat[0] == "0":
        return "", "invalid"
    if nat[0] in "6789":
        parsed = phonenumbers.parse("+91" + nat)
        if phonenumbers.number_type(parsed) == phonenumbers.PhoneNumberType.FIXED_LINE:
            return "+91" + nat, "fixed_6to8"
        return "+91" + nat, "mobile"
    return "+91" + nat, "landline"


def classify_phone(raw: str) -> list[tuple[str, str]]:
    """Every number in one phone field, in written order, as (number, kind).

    kind "fixed_6to8" is a landline whose STD code starts 6-8 (kept as a landline, counted apart).
    A field holding two numbers separated only by spaces ("98250 12345 98251 23456") is read token by
    token when the whole field is not one number.
    """
    found: list[tuple[str, str]] = []
    for piece in _SPLIT.split(raw or ""):
        if not piece.strip():
            continue
        number, kind = _one(piece)
        if kind == "invalid" and len(re.sub(r"\D", "", piece)) > 13:
            tokens = [t for t in re.split(r"\s+", piece.strip()) if len(re.sub(r"\D", "", t)) >= 10]
            sub = [_one(t) for t in tokens]
            if sub and all(k != "invalid" for _, k in sub):
                found.extend(sub)
                continue
        found.append((number, kind))
    return found


def _phone_map(con, places: str, dest: Path) -> dict[str, int]:
    """Distinct raw phone strings -> classified numbers, written to a CSV DuckDB can join on."""
    counts: dict[str, int] = {}
    cur = con.execute(f"""SELECT DISTINCT trim(x) FROM (SELECT unnest(string_split(phones, ' | ')) AS x
                          FROM read_parquet('{places}') WHERE phones <> '') WHERE trim(x) <> ''""")
    with open(dest, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["raw", "sub", "number", "kind"])
        while batch := cur.fetchmany(50_000):
            for (raw,) in batch:
                for sub, (number, kind) in enumerate(classify_phone(raw)):
                    counts[kind] = counts.get(kind, 0) + 1
                    w.writerow([raw, sub, number, kind])
    return counts


def _write_parts(con, total: int, folder: Path, tmp_dir: Path) -> list[Path]:
    parts = max(1, -(-total // ROWS_PER_PART))
    paths = []
    for k in range(parts):
        dest = folder / f"IN_mobile_places_part{k + 1:02d}_of_{parts:02d}.csv"
        tmp = tmp_dir / (dest.name + ".tmp")
        con.execute(f"COPY (SELECT * EXCLUDE (rn) FROM final WHERE rn > {k * ROWS_PER_PART} "
                    f"AND rn <= {(k + 1) * ROWS_PER_PART} ORDER BY rn) TO '{tmp.as_posix()}' (HEADER)")
        with open(dest, "wb") as f, open(tmp, "rb") as src:
            f.write(BOM)
            shutil.copyfileobj(src, f, 1 << 20)
        tmp.unlink()
        paths.append(dest)
    return paths


def run(out: Path, release: str = wx.DEFAULT_RELEASE, memory_limit: str = "3GB", min_free_mb: int = 1500,
        threads: int = 4) -> dict:
    part = out / "_work" / "by_country" / "country=IN"
    if not any(part.glob("*.parquet")):
        raise SystemExit(f"no India partition at {part} - run world_extract.py download + split first")
    folder = out / "india"
    work = out / "_work" / "india_tmp"
    folder.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    ready = folder / "READY.txt"
    ready.unlink(missing_ok=True)  # a stale READY.txt must never point at half-written parts
    for old in folder.glob("IN_mobile_places_part*.csv"):
        old.unlink()

    free = free_ram_mb()
    if free is not None and free < min_free_mb:
        raise SystemExit(f"free RAM {free} MB < {min_free_mb} MB: not starting (close programs or lower --min-free-mb)")

    t0 = time.time()
    con = duckdb.connect()
    con.execute(f"SET memory_limit = '{memory_limit}'")
    con.execute(f"SET threads = {int(threads)}")
    con.execute(f"SET temp_directory = '{(out / '_work' / 'duckdb_spill').as_posix()}'")
    con.execute("SET preserve_insertion_order = false")
    state_map = wx.build_state_map(out)
    con.execute("CREATE OR REPLACE TABLE state_map AS SELECT * FROM read_csv(?, header=true, all_varchar=true)",
                [state_map.as_posix()])

    # 1. Flatten India once to parquet (same columns as the country CSV), so later steps stream from disk.
    places = work / "in_places.parquet"
    con.execute(f"COPY ({wx._export_sql((part / '*.parquet').as_posix(), 'IN')}) "
                f"TO '{places.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)")
    wx.log(f"India flattened in {time.time() - t0:.0f}s")

    # 2. Classify every distinct phone string in Python (libphonenumber), then join back in SQL.
    phone_map = work / "phone_map.csv"
    kinds = _phone_map(con, places.as_posix(), phone_map)
    wx.log(f"phones classified: {kinds}")
    con.execute("CREATE OR REPLACE TABLE pm AS SELECT * FROM read_csv(?, header=true, all_varchar=true, "
                "columns={'raw': 'VARCHAR', 'sub': 'INTEGER', 'number': 'VARCHAR', 'kind': 'VARCHAR'})",
                [phone_map.as_posix()])

    social_sel = ", ".join(f"p.{c}" for c in SOCIAL_COLS)
    # Each place's Indian numbers in written order (pos = place of the field, sub = place inside it).
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE nums AS
        WITH ph AS (
          SELECT overture_id, unnest(string_split(phones, ' | ')) AS raw,
                 unnest(range(len(string_split(phones, ' | ')))) AS pos
          FROM read_parquet('{places.as_posix()}') WHERE phones <> ''
        )
        SELECT ph.overture_id, pm.number,
               CASE WHEN pm.kind = 'mobile' THEN 'mobile' ELSE 'landline' END AS kind,
               min(ph.pos * 1000 + pm.sub) AS ord
        FROM ph JOIN pm ON pm.raw = trim(ph.raw)
        WHERE pm.kind IN ('mobile', 'landline', 'fixed_6to8')
        GROUP BY ALL
    """)
    con.execute("""
        CREATE OR REPLACE TEMP TABLE agg AS
        SELECT overture_id,
               coalesce(list(number ORDER BY ord) FILTER (WHERE kind = 'mobile'), []) AS mobiles,
               coalesce(list(number ORDER BY ord) FILTER (WHERE kind = 'landline'), []) AS landlines
        FROM nums GROUP BY overture_id
    """)
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE joined AS
        SELECT a.mobiles[1] AS mobile,
               array_to_string(a.mobiles[2:], ' | ') AS other_mobiles,
               array_to_string(a.landlines, ' | ') AS landlines,
               p.name, p.category, p.address, p.city, p.state, p.state_from,
               CASE WHEN regexp_matches(regexp_replace(coalesce(p.postcode, ''), '[[:space:]]', '', 'g'), '^[1-9][0-9]{{5}}$')
                    THEN regexp_replace(p.postcode, '[[:space:]]', '', 'g')
                    ELSE nullif(regexp_extract(coalesce(p.address, ''),
                                               '(^|[^0-9])([1-9][0-9]{{2}} ?[0-9]{{3}})([^0-9]|$)', 2), '')
               END AS pin_raw,
               regexp_matches(regexp_replace(coalesce(p.postcode, ''), '[[:space:]]', '', 'g'), '^[1-9][0-9]{{5}}$') AS pin_is_postcode,
               p.lat, p.lon, p.website, {social_sel}, p.emails, p.online_presence, p.confidence, p.overture_id
        FROM agg a JOIN read_parquet('{places.as_posix()}') p USING (overture_id)
        WHERE len(a.mobiles) > 0
    """)
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE final AS
        WITH dedup AS (
          SELECT *, row_number() OVER (
                     PARTITION BY mobile, regexp_replace(lower(trim(name)), '[[:space:]]+', ' ', 'g')
                     ORDER BY confidence DESC NULLS LAST, (website IS NOT NULL) DESC, overture_id) AS dup
          FROM joined
        )
        SELECT mobile, other_mobiles, landlines, name, category, address, city, state, state_from,
               replace(pin_raw, ' ', '') AS pincode,
               CASE WHEN pin_raw IS NULL THEN '' WHEN pin_is_postcode THEN 'postcode' ELSE 'address' END AS pincode_from,
               lat, lon, website, {", ".join(SOCIAL_COLS)}, emails, online_presence, confidence,
               'Overture Maps Places {release}' AS source, overture_id,
               row_number() OVER (ORDER BY state, city, name, mobile) AS rn
        FROM dedup WHERE dup = 1
    """)
    total = con.execute("SELECT count(*) FROM final").fetchone()[0]
    paths = _write_parts(con, total, folder, work)
    wx.log(f"{total:,} rows in {len(paths)} part(s)")

    # 3. Summary: all India + per state. Totals count every place; mobile columns count exported rows.
    summary = folder / "IN_mobile_summary.csv"
    rows = con.execute(f"""
        WITH allp AS (SELECT state, count(*) AS places,
                             count(*) FILTER (WHERE online_presence = 'has website') AS places_with_website
                      FROM read_parquet('{places.as_posix()}') GROUP BY state),
             mob AS (SELECT state, count(*) AS with_mobile,
                            count(*) FILTER (WHERE website IS NOT NULL) AS with_mobile_and_website,
                            count(*) FILTER (WHERE landlines <> '') AS with_mobile_and_landline
                     FROM final GROUP BY state)
        SELECT state, places, coalesce(with_mobile, 0), places_with_website, coalesce(with_mobile_and_website, 0),
               coalesce(with_mobile_and_landline, 0)
        FROM allp LEFT JOIN mob USING (state) ORDER BY places DESC""").fetchall()
    head = ["state", "places_total", "with_mobile", "places_with_website", "with_mobile_and_website",
            "with_mobile_and_landline"]
    all_india = ["ALL INDIA", *[sum(r[i] for r in rows) for i in range(1, len(head))]]
    with open(summary, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(head)
        w.writerow(all_india)
        w.writerows(rows)

    landline_only = con.execute("SELECT count(*) FROM agg WHERE len(mobiles) = 0 AND len(landlines) > 0").fetchone()[0]
    duplicates_removed = con.execute("SELECT count(*) FROM joined").fetchone()[0] - total
    stats = {
        "places_total": all_india[1], "rows_with_mobile": total, "with_mobile_and_website": all_india[4],
        "places_with_website": all_india[3], "landline_only_places_not_exported": landline_only,
        "duplicates_removed_same_mobile_and_name": duplicates_removed,
        "distinct_numbers_by_kind": kinds, "release": release, "seconds": round(time.time() - t0),
    }
    with open(folder / "IN_mobile_counts.txt", "w", encoding="utf-8") as f:
        f.write("India mobile export\n")
        for k, v in stats.items():
            f.write(f"{k}: {v}\n")
        f.write("kinds: mobile = exported; landline + fixed_6to8 = landlines column (fixed_6to8 = 10 digits "
                "starting 6-8 that libphonenumber calls a fixed line, e.g. 0755/079/080 STD codes); "
                "foreign/invalid = dropped. Counts are per distinct written phone value.\n")

    # READY.txt last: the enrichment chat starts as soon as it appears.
    tmp_ready = folder / "READY.txt.tmp"
    tmp_ready.write_text("\n".join(str(p.resolve()) for p in paths) + "\n", encoding="utf-8")
    tmp_ready.replace(ready)
    shutil.rmtree(work, ignore_errors=True)
    wx.log(f"done: {stats}")
    return {**stats, "paths": paths, "summary": summary}


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=wx.DEFAULT_OUT)
    ap.add_argument("--release", default=wx.DEFAULT_RELEASE, help="release named in the source column")
    ap.add_argument("--memory-limit", default="3GB", help="DuckDB memory_limit (spills to disk above it)")
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--min-free-mb", type=int, default=1500, help="do not start below this much free RAM")
    a = ap.parse_args()
    run(Path(a.out), a.release, a.memory_limit, a.min_free_mb, a.threads)
