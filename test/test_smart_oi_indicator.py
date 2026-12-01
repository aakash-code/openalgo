"""Smart OI chart study (strategies/indicators/smart_oi.js): nothing partial is drawn.

Runs the file's own foldBars under Node, so the rule is tested where it lives.
Skipped where Node is not installed.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
STUDY = ROOT / "strategies" / "indicators" / "smart_oi.js"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")

T0 = 1_796_096_700  # 1-Dec-2026 09:15 IST


def fold(bar_minutes: int, body: dict) -> dict:
    times = [T0 + i * bar_minutes * 60 for i in range(6)]
    script = (
        f"import {{ foldBars }} from {json.dumps(STUDY.as_uri())};"
        f"console.log(JSON.stringify(foldBars({json.dumps(times)}, {json.dumps(body)})))"
    )
    out = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=True,
        encoding="utf-8",
    )
    return json.loads(out.stdout.strip().splitlines()[-1])


def body(held):
    n = len(held)
    return {
        "contracts": 4,
        "epochs": [T0 + 60 * k for k in range(n)],
        "call_chg": [100 * (k + 1) for k in range(n)],
        "put_chg": [300 * (k + 1) for k in range(n)],
        "call_vol": [10] * n,
        "put_vol": [20] * n,
        "call_oi": [1000] * n,
        "put_oi": [2000] * n,
        "held": held,
    }


def test_a_minute_missing_a_contract_is_blank_not_a_smaller_total():
    out = fold(1, body([4, 3, 4]))
    assert out["call"][1] is None and out["partial"][1] is True
    assert out["call"][0] == 100 and out["call"][2] == 300
    # The bar after a blank one has no previous total to change from.
    assert out["smart"][2] is None


def test_the_volume_ratio_stays_blank_after_an_incomplete_minute():
    out = fold(1, body([4, 3, 4]))
    assert out["volPcr"][0] == 2.0
    assert out["volPcr"][2] is None


def test_a_bar_takes_its_last_minute_and_the_change_from_the_bar_before():
    out = fold(3, body([4, 4, 4, 4, 4, 4]))
    # Bars of three minutes: last minutes 2 and 5 (0-based).
    assert out["call"][0] == 300 and out["call"][1] == 600
    assert out["smart"][0] == (900 - 300)  # from the previous close, where PE-CE is 0
    assert out["smart"][1] == (1800 - 600) - (900 - 300)
    assert out["callVol"][0] == 30


def run(expr: str):
    script = f"import * as m from {json.dumps(STUDY.as_uri())}; console.log(JSON.stringify({expr}))"
    out = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=True,
        encoding="utf-8",
    )
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_the_live_minute_is_appended_only_when_newer_than_the_record():
    b = {**body([4, 4]), "status": "success"}
    live = {
        "status": "success",
        "epoch": T0 + 120,
        "call_oi": 1,
        "put_oi": 2,
        "call_chg": 900,
        "put_chg": 50,
        "call_vol": 3,
        "put_vol": 4,
        "held": 4,
        "age": 0.4,
    }
    out = run(f"m.withLive({json.dumps(b)}, {json.dumps(live)})")
    assert (
        out["epochs"][-1] == T0 + 120
        and out["call_chg"][-1] == 900
        and out["live_epoch"] == T0 + 120
    )
    stale = {**live, "epoch": T0 + 60}
    assert run(f"m.withLive({json.dumps(b)}, {json.dumps(stale)})")["epochs"] == b["epochs"]
    assert run(f"m.withLive({json.dumps(b)}, {{status: 'incomplete'}})")["epochs"] == b["epochs"]
