"""How the OI Flow record is written: many rows per statement, and the writer
keeping the database open.

On the 9-Dec-2026 record (640 MB) one minute of NIFTY's 234 contracts took
1.1 to 1.5 s through executemany, 6.8 s at worst, for each of seven
underlyings every minute; one statement for the batch took 54 ms. Opening and
closing the file took 35 ms a time and checkpointed it on the last close;
with the writer's connection held open, 1.8 ms.
"""

import subprocess
import sys
from datetime import date, datetime

import pytest

import database.oi_flow_db as db


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("OI_FLOW_DATABASE_PATH", str(tmp_path / "oi_flow.duckdb"))
    db.init_oi_flow_database()
    yield
    db.release_writer()


def _row(strike, minute, oi):
    return {
        "trade_date": date(2026, 12, 9),
        "sample_time": datetime(2026, 12, 9, 10, minute),
        "underlying": "NIFTY",
        "exchange": "NFO",
        "expiry": "15DEC26",
        "strike": float(strike),
        "side": "CE",
        "symbol": f"NIFTY15DEC26{strike}CE",
        "oi": oi,
        "ltp": 10.0,
        "volume": 100,
        "spot": 25950.0,
        "lot_size": 65,
        "source": "live",
    }


def _stored():
    with db.get_connection() as conn:
        return conn.execute(
            "SELECT symbol, minute(sample_time), oi FROM oi_flow_samples ORDER BY 1, 2"
        ).fetchall()


def test_a_batch_longer_than_one_statement_is_stored_whole(monkeypatch):
    monkeypatch.setattr(db, "INSERT_CHUNK_ROWS", 3)
    rows = [_row(25000 + 50 * i, 15, 1000 + i) for i in range(7)]
    assert db.insert_samples(rows) == 7
    assert [oi for _, _, oi in _stored()] == [1000, 1001, 1002, 1003, 1004, 1005, 1006]


def test_a_key_given_twice_or_already_held_keeps_its_first_row(monkeypatch):
    monkeypatch.setattr(db, "INSERT_CHUNK_ROWS", 2)
    db.insert_samples([_row(25000, 15, 500)])
    db.insert_samples([_row(25000, 15, 999), _row(25050, 15, 1), _row(25050, 15, 2)])
    assert _stored() == [("NIFTY15DEC2625000CE", 15, 500), ("NIFTY15DEC2625050CE", 15, 1)]


def test_a_minute_is_written_in_one_statement_not_row_by_row(monkeypatch):
    calls = {"execute": 0, "executemany": 0}
    real = db.get_connection

    class Counting:
        def __init__(self, conn):
            self.conn = conn

        def execute(self, *args):
            calls["execute"] += 1
            return self.conn.execute(*args)

        def executemany(self, *args):
            calls["executemany"] += 1
            return self.conn.executemany(*args)

        def __getattr__(self, name):
            return getattr(self.conn, name)

    from contextlib import contextmanager

    @contextmanager
    def counting():
        with real() as conn:
            yield Counting(conn)

    monkeypatch.setattr(db, "get_connection", counting)
    db.insert_samples([_row(25000 + 50 * i, 15, i) for i in range(234)])
    assert calls == {"execute": 1, "executemany": 0}


def _other_process_opens(path):
    probe = "import duckdb, sys; duckdb.connect(sys.argv[1]).close(); print('opened')"
    return subprocess.run(
        [sys.executable, "-c", probe, path], capture_output=True, text=True, timeout=60
    ).stdout.strip()


def test_the_writer_holds_the_record_open_until_it_lets_go():
    path = db.get_db_path()
    assert _other_process_opens(path) == "opened"
    assert db.claim_writer()
    assert db._held is not None and db._held[0] == path
    # The price of holding it: nothing outside this process can open the file,
    # which is why tools outside OpenAlgo read a copy.
    assert _other_process_opens(path) == ""
    db.release_writer()
    assert db._held is None
    assert _other_process_opens(path) == "opened"
