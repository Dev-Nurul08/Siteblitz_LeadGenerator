"""scripts/contact_groups.py on a small SQLite copy, and alembic revision 005 up and down. No network, no real data."""

import csv
import hashlib
import importlib.util
import json
import sqlite3
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

import backend.app.models  # noqa: F401  (registers every table on Base.metadata)
from backend.app.database import Base
from backend.app.models.business import Business, BusinessLocation
from backend.app.models.contact_group import BusinessContactGroup
from backend.app.models.intelligence import ContactLog

REPO = Path(__file__).resolve().parents[3]


def load_script():
    spec = importlib.util.spec_from_file_location("contact_groups_script", REPO / "scripts" / "contact_groups.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def num(i: int) -> str:
    return f"+91 76{i:03d} 48251"


ROWS = [  # id, name, phone, email, website -> expected group
    (1, "Sweet Home", num(1), "hello@sweethome.test", None, 3),
    (2, "Sweet Home", num(1), None, None, None),                                 # duplicate of 1
    (3, "Beta Books", None, "b@betabooks.test", None, 2),
    (4, "Gamma Gym", num(4), None, "https://instagram.com/gamma.test", 1),
    (5, "Delta Decor", None, None, "https://facebook.com/delta.test", 4),
    (6, "Epsilon Eats", "9" * 10, "x@gamil.com", None, 0),
    (7, "Zeta Zone", num(7), "z@zeta.test", None, 0),                            # do-not-contact file
    (8, "Eta Electricals", num(8), None, None, 0),                               # do-not-contact log
]


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "leads.db"
    engine = create_engine(f"sqlite:///{path.as_posix()}")
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(Business.__table__.insert(), [
            {"id": bid, "name": name, "normalized_name": name.lower(), "phone": phone, "email": email,
             "website_url": site} for bid, name, phone, email, site, _ in ROWS])
        conn.execute(BusinessLocation.__table__.insert(), [
            {"business_id": bid, "city": "Surat", "is_primary": True} for bid, *_ in ROWS])
        conn.execute(ContactLog.__table__.insert(), [
            {"business_id": 8, "channel": "phone", "outcome": "do_not_contact"}])
    engine.dispose()
    return path


@pytest.fixture
def dnc(tmp_path):
    path = tmp_path / "do-not-contact.txt"
    path.write_text("# test list\n" + num(7) + "  # asked on a call\n", encoding="utf-8")
    return path


def source_digest(path: Path) -> str:
    con = sqlite3.connect(path)
    try:
        rows = [con.execute(f"SELECT * FROM {t} ORDER BY id").fetchall()
                for t in ("businesses", "business_locations", "contact_logs")]
    finally:
        con.close()
    return hashlib.sha256(repr(rows).encode()).hexdigest()


def test_end_to_end_groups_csv_and_table(db, dnc, tmp_path, capsys):
    script = load_script()
    before = source_digest(db)
    out = tmp_path / "out"
    assert script.main(["--db", str(db), "--out", str(out), "--dnc-file", str(dnc), "--write-table"]) == 0

    with (out / "structured.csv").open(encoding="utf-8-sig", newline="") as fh:
        rows = {int(r["id"]): r for r in csv.DictReader(fh)}
    expected = {bid: group for bid, *_, group in ROWS if group is not None}
    assert {bid: int(r["group"]) for bid, r in rows.items()} == expected
    assert rows[1]["member_ids"] == "1 | 2" and rows[1]["duplicates_merged"] == "1"
    assert rows[4]["socials"] == "instagram=https://instagram.com/gamma.test"     # kept for groups 1-3
    assert rows[7]["phones"] == "" and rows[7]["emails"] == "" and "do_not_contact" in rows[7]["states"]
    assert rows[8]["phones"] == "" and rows[8]["phone_state"] == "do_not_contact"
    assert rows[6]["unusable_emails"] == "x@gamil.com (typo_domain)"

    counts = json.loads((out / "counts.json").read_text(encoding="utf-8"))
    assert counts["unique_businesses"] == 7 == counts["groups_sum"] == counts["csv_rows"]
    assert counts["groups"] == {"0": 3, "1": 1, "2": 1, "3": 1, "4": 1}
    assert counts["business_states"]["do_not_contact"] == 2
    assert "equal: **yes**" in (out / "COUNTS.md").read_text(encoding="utf-8")

    con = sqlite3.connect(db)
    try:
        table = {r[0]: r[1:] for r in con.execute(
            "SELECT business_id, unique_business_id, is_primary, contact_group FROM business_contact_groups")}
    finally:
        con.close()
    assert len(table) == len(ROWS)
    assert table[2] == (1, 0, 3) and table[1] == (1, 1, 3)
    assert source_digest(db) == before                                         # source tables untouched

    printed = capsys.readouterr().out
    assert "48251" not in printed and "@" not in printed and "Sweet" not in printed   # counts only


def test_rerun_replaces_rows(db, dnc, tmp_path):
    script = load_script()
    args = ["--db", str(db), "--out", str(tmp_path / "out"), "--dnc-file", str(dnc), "--write-table"]
    assert script.main(args) == 0 and script.main(args) == 0
    con = sqlite3.connect(db)
    try:
        assert con.execute("SELECT count(*) FROM business_contact_groups").fetchone()[0] == len(ROWS)
    finally:
        con.close()


def test_out_inside_repo_is_refused(db, dnc):
    out = REPO / "contact_groups_out_test"
    assert load_script().main(["--db", str(db), "--out", str(out), "--dnc-file", str(dnc)]) == 2
    assert not out.exists()


def test_missing_or_bad_dnc_file_stops_before_writing(db, tmp_path):
    script = load_script()
    out = tmp_path / "out"
    assert script.main(["--db", str(db), "--out", str(out), "--dnc-file", str(tmp_path / "none.txt")]) == 2
    bad = tmp_path / "bad.txt"
    bad.write_text(num(7) + " 2024\n", encoding="utf-8")                      # a year after the number
    assert script.main(["--db", str(db), "--out", str(out), "--dnc-file", str(bad)]) == 2
    assert not out.exists()


def test_write_table_needs_the_migration(db, dnc, tmp_path):
    con = sqlite3.connect(db)
    con.execute("DROP TABLE business_contact_groups")
    con.commit()
    con.close()
    out = tmp_path / "out"
    assert load_script().main(["--db", str(db), "--out", str(out), "--dnc-file", str(dnc), "--write-table"]) == 2
    assert not out.exists()


def test_migration_005_upgrade_and_downgrade(tmp_path):
    path = tmp_path / "migrate.db"
    engine = create_engine(f"sqlite:///{path.as_posix()}")
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.exec_driver_sql("DROP TABLE business_contact_groups")
    cfg = Config()   # no ini file: env.py then leaves the test run's logging alone
    cfg.set_main_option("script_location", str(REPO / "backend" / "alembic"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{path.as_posix()}")
    command.stamp(cfg, "004_lead_radar_strategy")
    command.upgrade(cfg, "005_contact_groups")
    tables = set(inspect(engine).get_table_names())
    assert "business_contact_groups" in tables
    migrated = {c["name"] for c in inspect(engine).get_columns("business_contact_groups")}
    assert migrated == set(BusinessContactGroup.__table__.columns.keys())
    command.downgrade(cfg, "004_lead_radar_strategy")
    after = set(inspect(engine).get_table_names())
    assert after == tables - {"business_contact_groups"}                      # nothing else dropped
    engine.dispose()
