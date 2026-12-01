"""Option Levels keeps finished days on disk, and works a day out again when it changes."""

from datetime import date, datetime

import services.oi_levels_service as L


def test_a_finished_day_is_read_back_and_a_changed_day_is_worked_out_again(tmp_path, monkeypatch):
    monkeypatch.setenv("OI_FLOW_DATABASE_PATH", str(tmp_path / "oi_flow.duckdb"))
    rows = {"n": 100}
    built = []
    monkeypatch.setattr("database.oi_flow_db.day_row_count", lambda u, e, d: rows["n"])
    monkeypatch.setattr(L, "load_day", lambda *a, **k: [])

    def build(inputs):
        built.append(1)
        return {"touches": [{"time": datetime(2026, 11, 30, 9, 19), "kind": "zone", "outcome": "held"}]}

    monkeypatch.setattr(L, "build_levels", build)
    sessions = [{"underlying": "NIFTY", "trade_date": date(2026, 11, 30), "expiry": "01DEC26"}]
    L._past.clear()
    first = L._past_touches("NIFTY", date(2026, 12, 1), sessions)
    L._past.clear()  # a restart: memory gone, disk kept
    second = L._past_touches("NIFTY", date(2026, 12, 1), sessions)
    assert len(built) == 1
    assert second == first and isinstance(second[0]["time"], datetime)
    rows["n"] = 140  # the day was filled or rebuilt since
    L._past.clear()
    L._past_touches("NIFTY", date(2026, 12, 1), sessions)
    assert len(built) == 2
