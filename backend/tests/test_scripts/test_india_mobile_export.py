"""scripts/india_mobile_export.py - phone rules and a small end-to-end run on a fake India partition."""

import csv
import importlib.util
import sys
from pathlib import Path

import pytest

duckdb = pytest.importorskip("duckdb")
pytest.importorskip("phonenumbers")
pytest.importorskip("pycountry")

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"


@pytest.fixture(scope="module")
def mod():
    sys.path.insert(0, str(SCRIPTS))
    spec = importlib.util.spec_from_file_location("india_mobile_export", SCRIPTS / "india_mobile_export.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


@pytest.mark.parametrize("raw, expected", [
    ("+91 90000 00021", [("+919000000021", "mobile")]),
    ("09000000021", [("+919000000021", "mobile")]),
    ("919000000021", [("+919000000021", "mobile")]),
    ("0091-90000-00021", [("+919000000021", "mobile")]),
    ("+91 (0) 90000 00001", [("+919000000001", "mobile")]),
    ("+91 22 2345 6789", [("+912223456789", "landline")]),
    ("0261 2345678", [("+912612345678", "landline")]),
    # STD codes starting 6-8 (Bhopal 0755, Ahmedabad 079, Bengaluru 080) are landlines, not mobiles.
    ("0755 2551234", [("+917552551234", "fixed_6to8")]),
    ("+91 79 2656 1234", [("+917926561234", "fixed_6to8")]),
    ("080 4123 4567", [("+918041234567", "fixed_6to8")]),
    ("1800 123 4567", [("18001234567", "landline")]),
    ("+1 415 555 0100", [("", "foreign")]),
    ("12345", [("", "invalid")]),
    ("90000 00021, 0261 2345678", [("+919000000021", "mobile"), ("+912612345678", "landline")]),
    ("9000000021 9000000024", [("+919000000021", "mobile"), ("+919000000024", "mobile")]),
])
def test_classify_phone(mod, raw, expected):
    assert mod.classify_phone(raw) == expected


def _place(pid, name, phones, state=None, city="Surat", postcode=None, address=None, websites=None,
           socials=None, confidence=0.9):
    return dict(id=pid, name=name, basic_category="restaurant", category="restaurant", confidence=confidence,
                operating_status="open", websites=websites or [], socials=socials or [], emails=[],
                phones=phones, brand=None, country="IN", state=state, city=city, postcode=postcode,
                address=address, lat=21.17, lon=72.83)


def _write_partition(out: Path, places: list[dict]) -> None:
    part = out / "_work" / "by_country" / "country=IN"
    part.mkdir(parents=True)
    con = duckdb.connect()
    con.execute("""CREATE TABLE t (id VARCHAR, name VARCHAR, basic_category VARCHAR, category VARCHAR,
                   confidence DOUBLE, operating_status VARCHAR, websites VARCHAR[], socials VARCHAR[],
                   emails VARCHAR[], phones VARCHAR[], brand VARCHAR, country VARCHAR, state VARCHAR,
                   city VARCHAR, postcode VARCHAR, address VARCHAR, lat DOUBLE, lon DOUBLE)""")
    cols = list(places[0])
    con.executemany(f"INSERT INTO t ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
                    [[p[c] for c in cols] for p in places])
    con.execute(f"COPY t TO '{(part / 'p00000_x.parquet').as_posix()}' (FORMAT PARQUET)")


def _rows(path: Path) -> list[dict]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def test_end_to_end(mod, tmp_path):
    _write_partition(tmp_path, [
        _place("a", "Shree Cafe", ["+919000000021", "0261 2345678"], state="GJ", postcode="395 007",
               websites=["https://shreecafe.in", "https://instagram.com/shreecafe"]),
        # Same mobile + same name (other case / spacing): a duplicate, lower confidence -> dropped.
        _place("b", "shree  cafe", ["09000000021"], state="Gujarat", confidence=0.5),
        # Same mobile, different name: kept.
        _place("c", "Shree Sweets", ["+91 90000 00021"], address="Ring Road, Surat 395002"),
        _place("d", "Landline Only", ["0755 2551234"], state="MP", city="Bhopal"),
        _place("e", "Foreign", ["+1 415 555 0100"]),
        _place("f", "No Phone", []),
        _place("g", "Two Mobiles", ["90000 00019 / 9000000023"], state="Maharashtra", city="Pune"),
    ])
    stats = mod.run(tmp_path, release="2026-10-21.0", memory_limit="512MB", min_free_mb=0, threads=1)

    folder = tmp_path / "india"
    parts = sorted(folder.glob("IN_mobile_places_part*.csv"))
    assert [p.name for p in parts] == ["IN_mobile_places_part01_of_01.csv"]
    rows = _rows(parts[0])
    by_id = {r["overture_id"]: r for r in rows}
    assert set(by_id) == {"a", "c", "g"}
    assert stats["rows_with_mobile"] == 3
    assert stats["duplicates_removed_same_mobile_and_name"] == 1
    assert stats["landline_only_places_not_exported"] == 1

    a = by_id["a"]
    assert (a["mobile"], a["landlines"], a["state"], a["pincode"], a["pincode_from"]) == \
        ("+919000000021", "+912612345678", "Gujarat", "395007", "postcode")
    assert a["website"] == "https://shreecafe.in" and a["instagram"] == "https://instagram.com/shreecafe"
    assert a["source"] == "Overture Maps Places 2026-10-21.0"
    c = by_id["c"]
    assert (c["pincode"], c["pincode_from"], c["state"], c["state_from"]) == ("395002", "address", "Gujarat", "same city")
    g = by_id["g"]
    assert (g["mobile"], g["other_mobiles"]) == ("+919000000019", "+919000000023")

    summary = _rows(folder / "IN_mobile_summary.csv")
    assert summary[0]["state"] == "ALL INDIA"
    assert (summary[0]["places_total"], summary[0]["with_mobile"], summary[0]["with_mobile_and_website"]) == ("7", "3", "1")
    gj = next(r for r in summary if r["state"] == "Gujarat")
    assert gj["with_mobile"] == "2"

    ready = (folder / "READY.txt").read_text(encoding="utf-8").split()
    assert ready == [str(parts[0].resolve())]
    assert not (tmp_path / "_work" / "india_tmp").exists()
