"""The fork's list of edited official files stays complete, and conflicts are read right."""

import pytest

from scripts import fork_check


def test_an_edited_file_without_a_row_is_reported():
    unexplained, unused = fork_check.compare(
        ["app.py", "broker/zebu/plugin.json"], ["broker/*/plugin.json"]
    )
    assert unexplained == ["app.py"]
    assert unused == []


def test_a_row_for_a_file_no_longer_edited_is_reported():
    unexplained, unused = fork_check.compare(["app.py"], ["app.py", "utils/shutdown.py"])
    assert unexplained == []
    assert unused == ["utils/shutdown.py"]


def test_rows_are_read_from_the_table_only():
    text = "Run `app.py`.\n\n| File | Why |\n|---|---|\n| `app.py` | hooks |\n| `a/*.py` | b |\n"
    assert fork_check.listed(text) == ["app.py", "a/*.py"]


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        ("3549d44\n", []),
        ("3549d44\napp.py\nfrontend/dist/index.html\n\nCONFLICT (content): b.py\n", ["app.py"]),
        ("3549d44\n\nAuto-merging app.py\n", []),
    ],
)
def test_only_files_git_could_not_merge_count_as_conflicts(output, expected):
    assert fork_check.conflicts(output) == expected


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        (
            "from services.quotes_service import get_multiquotes\nget_multiquotes([], api_key='k')",
            True,
        ),
        ("import services.history_service as hs\nhs.get_history(symbol='X')", True),
        (
            "from services.minute_collector import session_candles\nsession_candles('X', 'NFO', 1)",
            False,
        ),
        ("# get_history(symbol)\nname = 'get_quotes()'", False),
    ],
)
def test_only_a_call_for_prices_counts_as_asking_the_broker(code, expected):
    assert fork_check.asks_broker(code) is expected
