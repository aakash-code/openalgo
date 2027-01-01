"""Upstox master contract: the symbol table is swapped whole, and a failure says so.

On 31 December 2026 at 03:35 the live feed asked for 675 contracts while the
table was empty between the delete and the insert, and found none of them. A
download that failed was also recorded as a success, so nothing tried again.

No network and no shared database: the HTTP answer is a fake and the database
is a SQLite file in the test's own directory.
"""

import gzip
import json

import httpx
import pandas as pd
import pytest
from sqlalchemy.exc import IntegrityError

import broker.upstox.database.master_contract_db as mcd
from database.engine_factory import create_db_engine

EXPIRY_MS = 1_800_037_799_000  # 15 January 2027, 23:59:59 IST


def instrument(**fields):
    """One row in the shape of Upstox's complete.json.gz."""
    return {
        "segment": "NSE_EQ",
        "name": "INFOSYS LIMITED",
        "expiry": None,
        "instrument_type": "EQ",
        "instrument_key": "NSE_EQ|INE009A01021",
        "trading_symbol": "INFY",
        "strike_price": None,
        "lot_size": 1,
        "tick_size": 10.0,
        **fields,
    }


CONTRACTS = [
    instrument(),
    instrument(
        segment="NSE_FO",
        name="NIFTY",
        expiry=EXPIRY_MS,
        instrument_type="CE",
        instrument_key="NSE_FO|43964",
        trading_symbol="NIFTY 25000 CE 15 JAN 27",
        strike_price=25000.0,
        lot_size=65,
        tick_size=5.0,
    ),
]


@pytest.fixture
def symtoken_db(tmp_path):
    """Point the module's session at a SQLite file of this test's own."""
    engine = create_db_engine(f"sqlite:///{(tmp_path / 'symtoken.db').as_posix()}")
    mcd.Base.metadata.create_all(engine)
    mcd.db_session.remove()
    mcd.db_session.configure(bind=engine)
    try:
        yield engine
    finally:
        mcd.db_session.remove()
        mcd.db_session.configure(bind=mcd.engine)
        engine.dispose()


@pytest.fixture
def events(monkeypatch):
    sent = []

    class Emitter:
        def emit(self, event, payload):
            sent.append((event, payload["status"]))

    monkeypatch.setattr(mcd, "socketio", Emitter())
    return sent


@pytest.fixture
def upstox_answers(monkeypatch, tmp_path):
    """Answer the download with a status and a body, in a working folder of its own."""
    (tmp_path / "tmp").mkdir()
    monkeypatch.chdir(tmp_path)

    clients = []

    def answer(body, status_code=200):
        # A real client with only the network replaced: the download runs on a
        # background thread, so it must work with no Flask context around it.
        transport = httpx.MockTransport(lambda request: httpx.Response(status_code, content=body))
        clients.append(httpx.Client(transport=transport))
        monkeypatch.setattr(mcd, "get_httpx_client", lambda: clients[-1])

    yield answer
    for client in clients:
        client.close()


def contract_file(rows):
    return gzip.compress(json.dumps(rows).encode())


def stored(engine):
    return sorted(pd.read_sql("SELECT symbol FROM symtoken", engine)["symbol"])


def frame(*symbols):
    return pd.DataFrame(
        [
            {
                "symbol": symbol,
                "brsymbol": symbol or "?",
                "name": "",
                "exchange": "NSE",
                "brexchange": "NSE_EQ",
                "token": f"NSE_EQ|{i}",
                "expiry": None,
                "strike": None,
                "lotsize": 1,
                "instrumenttype": "EQ",
                "tick_size": 0.05,
            }
            for i, symbol in enumerate(symbols)
        ]
    )


def test_a_download_replaces_the_contracts(symtoken_db, events, upstox_answers):
    mcd.replace_symtoken_table(frame("OLDCONTRACT"))
    upstox_answers(contract_file(CONTRACTS))

    mcd.master_contract_download()

    assert stored(symtoken_db) == ["INFY", "NIFTY15JAN2725000CE"]
    assert events == [("master_contract_download", "success")]


@pytest.mark.parametrize(
    ("body", "status_code", "error"),
    [
        (b"busy", 503, httpx.HTTPStatusError),
        (b"<html>not the file</html>", 200, gzip.BadGzipFile),
        (contract_file([]), 200, Exception),
    ],
    ids=["refused", "not the file", "no rows"],
)
def test_a_failed_download_keeps_the_contracts_and_says_so(
    symtoken_db, events, upstox_answers, body, status_code, error
):
    mcd.replace_symtoken_table(frame("SBIN", "TCS"))
    upstox_answers(body, status_code)

    # Raised again: utils/auth_utils records a normal return as a success.
    with pytest.raises(error):
        mcd.master_contract_download()

    assert stored(symtoken_db) == ["SBIN", "TCS"]
    assert events == [("master_contract_download", "error")]


def test_a_failed_insert_keeps_the_contracts(symtoken_db):
    mcd.replace_symtoken_table(frame("SBIN", "TCS"))

    with pytest.raises(IntegrityError):
        mcd.replace_symtoken_table(frame("INFY", None))  # symbol is NOT NULL

    assert stored(symtoken_db) == ["SBIN", "TCS"]


def test_no_reader_meets_an_empty_table_during_the_swap(symtoken_db, monkeypatch):
    """The feed re-subscribes while the download runs, so it reads mid-swap."""
    mcd.replace_symtoken_table(frame("SBIN", "TCS"))
    seen_mid_swap = []
    insert = mcd.db_session.bulk_insert_mappings

    def insert_while_the_feed_reads(*args, **kwargs):
        seen_mid_swap.append(stored(symtoken_db))
        return insert(*args, **kwargs)

    monkeypatch.setattr(mcd.db_session, "bulk_insert_mappings", insert_while_the_feed_reads)
    mcd.replace_symtoken_table(frame("INFY"))

    assert seen_mid_swap == [["SBIN", "TCS"]]
    assert stored(symtoken_db) == ["INFY"]


def test_an_empty_contract_never_replaces_the_table(symtoken_db):
    mcd.replace_symtoken_table(frame("SBIN"))

    with pytest.raises(ValueError, match="no usable rows"):
        mcd.replace_symtoken_table(frame())

    assert stored(symtoken_db) == ["SBIN"]
