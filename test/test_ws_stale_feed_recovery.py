"""Stale-feed auto-recovery in the WebSocket proxy (websocket_proxy/server.py).

Covers the failure observed live on 2026-07-16: the broker WebSocket dies
silently at the daily ~03:00 IST token rollover, the adapter keeps reporting
connected=True, every subscribe "succeeds", and zero ticks flow until an app
restart. _recover_stale_adapter() must tear the zombie down, rebuild with
fresh credentials and replay live subscriptions — with exponential backoff and
a reset once ticks flow again.
"""

import json
import time
from unittest.mock import patch

import pytest

from websocket_proxy.server import WebSocketProxy
from websocket_proxy.session_gate import SessionGate


class FakeAdapter:
    def __init__(self):
        self.connected = True
        self.disconnected = False
        self.initialized_with = None
        self.subscribed = []

    def disconnect(self):
        self.disconnected = True
        self.connected = False

    def initialize(self, broker, user_id):
        self.initialized_with = (broker, user_id)
        return {"status": "success"}

    def connect(self):
        self.connected = True
        return {"status": "success"}

    def subscribe(self, symbol, exchange, mode, depth):
        self.subscribed.append((symbol, exchange, mode, depth))
        return {"status": "success"}

    def clear_auth_cache_for_user(self, user_id):
        pass


@pytest.fixture
def proxy():
    # Build the object without running __init__'s full ZMQ/network setup.
    p = WebSocketProxy.__new__(WebSocketProxy)
    p.last_tick_time = {}
    p._subscription_started_at = {}
    p._disconnected_since = {}
    p._last_stale_warn = {}
    p._stale_tick_warn_seconds = 120
    p._last_stale_check = 0.0
    p._stale_check_interval = 30
    p._stale_recover_seconds = 300
    p._recover_state = {}
    p._last_closed = {}
    p._symbol_stale_seconds = 120
    p._symbol_stale_fraction = 0.5
    p._symbol_stale_min_symbols = 10
    p._majority_stale_since = {}
    p._majority_rebuilds = {}
    p.clients = {}
    p._session_gate = SessionGate(is_open=lambda exchange: True)
    p.last_message_time = {}
    p.broker_adapters = {}
    p.user_broker_mapping = {}
    p.user_mapping = {}
    p.subscriptions = {}
    p.subscription_index = {}
    return p


def wire_user(proxy, user_id="admin", broker="upstox", n_symbols=3):
    zombie = FakeAdapter()
    proxy.broker_adapters[user_id] = zombie
    proxy.user_broker_mapping[user_id] = broker
    client_id = 111
    proxy.user_mapping[client_id] = user_id
    subs = set()
    for i in range(n_symbols):
        subs.add(
            json.dumps(
                {
                    "symbol": f"SYM{i}",
                    "exchange": "NSE",
                    "mode": 2,
                    "depth_level": 5,
                    "broker": broker,
                }
            )
        )
        proxy.subscription_index[(f"SYM{i}", "NSE", 2)] = {client_id}
    proxy.subscriptions[client_id] = subs
    return zombie


def run_stale_check(proxy):
    proxy._last_stale_check = 0.0  # bypass the 30s check interval
    with patch("websocket_proxy.server.create_broker_adapter") as mk, patch(
        "websocket_proxy.broker_factory.cleanup_pools_for_user"
    ) as cleanup:
        fresh = FakeAdapter()
        mk.return_value = fresh
        # _clear_auth_cache_for_user touches DB caches — stub it out.
        with patch.object(WebSocketProxy, "_clear_auth_cache_for_user", lambda self, uid: None):
            proxy._log_stale_adapters()
    return fresh, cleanup


def test_recovers_silent_adapter_and_replays_subscriptions(proxy):
    zombie = wire_user(proxy)
    proxy.last_tick_time["admin"] = time.time() - 400  # silent past the 300s threshold

    fresh, cleanup = run_stale_check(proxy)

    assert zombie.disconnected, "zombie adapter must be torn down"
    assert cleanup.called, "pooled broker connection must be purged"
    assert proxy.broker_adapters["admin"] is fresh, "fresh adapter must replace the zombie"
    assert fresh.initialized_with == ("upstox", "admin")
    assert sorted(fresh.subscribed) == [
        ("SYM0", "NSE", 2, 5),
        ("SYM1", "NSE", 2, 5),
        ("SYM2", "NSE", 2, 5),
    ], "every live subscription must be replayed onto the fresh connection"
    # Stale clock restarted so a still-dead rebuild re-triggers later
    assert time.time() - proxy.last_tick_time["admin"] < 5
    # Backoff armed
    assert proxy._recover_state["admin"]["attempts"] == 1
    assert proxy._recover_state["admin"]["next_allowed"] > time.time()


def test_backoff_blocks_immediate_second_recovery(proxy):
    wire_user(proxy)
    proxy.last_tick_time["admin"] = time.time() - 400
    fresh1, _ = run_stale_check(proxy)

    # Still silent (simulate), but next_allowed is in the future → no new attempt
    proxy.last_tick_time["admin"] = time.time() - 400
    fresh2, _ = run_stale_check(proxy)
    assert proxy.broker_adapters["admin"] is fresh1, "backoff must block an immediate retry"
    assert proxy._recover_state["admin"]["attempts"] == 1

    # Once the window passes, the next attempt runs and the backoff doubles
    proxy._recover_state["admin"]["next_allowed"] = time.time() - 1
    fresh3, _ = run_stale_check(proxy)
    assert proxy.broker_adapters["admin"] is fresh3
    assert proxy._recover_state["admin"]["attempts"] == 2


def test_quiet_feed_below_threshold_is_left_alone(proxy):
    zombie = wire_user(proxy)
    proxy.last_tick_time["admin"] = time.time() - 200  # warn-worthy, below recover threshold

    run_stale_check(proxy)

    assert proxy.broker_adapters["admin"] is zombie, "below the recover threshold: warn only"
    assert not zombie.disconnected
    assert "admin" not in proxy._recover_state


def test_no_subscriptions_means_no_recovery(proxy):
    zombie = wire_user(proxy)
    proxy.subscription_index.clear()  # nobody actually subscribed
    proxy.last_tick_time["admin"] = time.time() - 4000

    run_stale_check(proxy)

    assert proxy.broker_adapters["admin"] is zombie
    assert not zombie.disconnected


def test_failed_rebuild_is_retried_even_without_registered_adapter(proxy):
    wire_user(proxy)
    proxy.last_tick_time["admin"] = time.time() - 400

    # First attempt: create_broker_adapter returns None → rebuild fails outright
    proxy._last_stale_check = 0.0
    with patch("websocket_proxy.server.create_broker_adapter", return_value=None), patch(
        "websocket_proxy.broker_factory.cleanup_pools_for_user"
    ):
        with patch.object(WebSocketProxy, "_clear_auth_cache_for_user", lambda self, uid: None):
            proxy._log_stale_adapters()
    assert "admin" not in proxy.broker_adapters, "failed rebuild leaves no adapter registered"
    assert proxy._recover_state["admin"]["attempts"] == 1

    # Backoff passes → the no-adapter retry path must pick it up
    proxy._recover_state["admin"]["next_allowed"] = time.time() - 1
    fresh, _ = run_stale_check(proxy)
    assert proxy.broker_adapters["admin"] is fresh, "retry loop must rebuild despite missing adapter"
    assert proxy._recover_state["admin"]["attempts"] == 2


def test_disabled_recovery_only_warns(proxy):
    zombie = wire_user(proxy)
    proxy._stale_recover_seconds = 0  # detection-only mode
    proxy.last_tick_time["admin"] = time.time() - 4000

    run_stale_check(proxy)

    assert proxy.broker_adapters["admin"] is zombie
    assert not zombie.disconnected
    assert "admin" not in proxy._recover_state


# --- Fork: rebuilds that keep failing on the same stored login slow down ---


def _fail_rebuild(proxy, login):
    """One failed rebuild (no adapter can be created) while the stored login is `login`."""
    proxy._last_stale_check = 0.0
    with patch("websocket_proxy.server.create_broker_adapter", return_value=None), patch(
        "websocket_proxy.broker_factory.cleanup_pools_for_user"
    ), patch.object(WebSocketProxy, "_clear_auth_cache_for_user", lambda self, uid: None), patch.object(
        WebSocketProxy, "_stored_login_fingerprint", staticmethod(lambda uid: login)
    ):
        proxy._log_stale_adapters()
    proxy._recover_state["admin"]["next_allowed"] = time.time() - 1  # let the next pass retry


def test_repeated_failures_on_one_login_slow_to_the_long_interval(proxy):
    wire_user(proxy)
    proxy.last_tick_time["admin"] = time.time() - 400
    for _ in range(WebSocketProxy.LOGIN_FAILS_BEFORE_SLOWDOWN):
        _fail_rebuild(proxy, "login-A")
    # One more failure on the same login, without the helper's reset, to read the wait it schedules.
    proxy._last_stale_check = 0.0
    with patch("websocket_proxy.server.create_broker_adapter", return_value=None), patch(
        "websocket_proxy.broker_factory.cleanup_pools_for_user"
    ), patch.object(WebSocketProxy, "_clear_auth_cache_for_user", lambda self, uid: None), patch.object(
        WebSocketProxy, "_stored_login_fingerprint", staticmethod(lambda uid: "login-A")
    ):
        before = time.time()
        proxy._log_stale_adapters()
    wait = proxy._recover_state["admin"]["next_allowed"] - before
    assert wait >= WebSocketProxy.SAME_LOGIN_RETRY_SECONDS - 5, "an unchanged failing login waits the long interval"


def test_failures_with_changing_logins_keep_the_short_interval(proxy):
    wire_user(proxy)
    proxy.last_tick_time["admin"] = time.time() - 400
    for i in range(6):
        _fail_rebuild(proxy, f"login-{i}")
    assert proxy._recover_state["admin"]["same_login_fails"] == 0


def test_a_new_login_retries_at_once_despite_the_long_wait(proxy):
    wire_user(proxy)
    proxy.last_tick_time["admin"] = time.time() - 400
    for _ in range(1 + WebSocketProxy.LOGIN_FAILS_BEFORE_SLOWDOWN):
        _fail_rebuild(proxy, "login-A")
    proxy._recover_state["admin"]["next_allowed"] = time.time() + 1500  # deep in the long wait
    with patch.object(WebSocketProxy, "_stored_login_fingerprint", staticmethod(lambda uid: "login-B")):
        fresh, _ = run_stale_check(proxy)
    assert proxy.broker_adapters.get("admin") is fresh, "a new stored login must trigger an immediate rebuild"


def test_an_unchanged_login_does_not_retry_early(proxy):
    wire_user(proxy)
    proxy.last_tick_time["admin"] = time.time() - 400
    for _ in range(1 + WebSocketProxy.LOGIN_FAILS_BEFORE_SLOWDOWN):
        _fail_rebuild(proxy, "login-A")
    proxy._recover_state["admin"]["next_allowed"] = time.time() + 1500
    with patch.object(WebSocketProxy, "_stored_login_fingerprint", staticmethod(lambda uid: "login-A")):
        run_stale_check(proxy)
    assert "admin" not in proxy.broker_adapters, "no rebuild while the same failing login is stored"


def wire_mixed(proxy, nse=12, mcx=4, user_id="admin", broker="upstox"):
    """NSE contracts silent for 10 minutes, MCX contracts ticking now."""
    adapter = FakeAdapter()
    proxy.broker_adapters[user_id] = adapter
    proxy.user_broker_mapping[user_id] = broker
    client_id = 222
    proxy.user_mapping[client_id] = user_id
    now = time.time()
    subs = set()
    for name, exchange, count, last in (("NIFTY", "NFO", nse, now - 600), ("CRUDE", "MCX", mcx, now)):
        for i in range(count):
            symbol = f"{name}{i}"
            subs.add(json.dumps({"symbol": symbol, "exchange": exchange, "mode": 2, "depth_level": 5, "broker": broker}))
            proxy.subscription_index[(symbol, exchange, 2)] = {client_id}
            proxy.last_message_time[(symbol, exchange, 2)] = last
    proxy.subscriptions[client_id] = subs
    proxy.last_tick_time[user_id] = now  # the MCX contracts keep the feed's clock fresh
    proxy._majority_stale_since[user_id] = now - 400  # past the sustain window
    return adapter


def test_contracts_of_a_closed_exchange_do_not_make_the_feed_look_dead(proxy):
    # 9-Dec-2026 17:00: NSE closed, MCX trading, 72% of subscriptions NSE.
    proxy._session_gate = SessionGate(is_open=lambda exchange: exchange == "MCX")
    adapter = wire_mixed(proxy)

    run_stale_check(proxy)

    assert proxy.broker_adapters["admin"] is adapter, "the feed was rebuilt though every open market ticked"
    assert not adapter.disconnected
    assert "admin" not in proxy._recover_state


def test_silent_contracts_of_an_open_exchange_still_rebuild_the_feed(proxy):
    proxy._session_gate = SessionGate(is_open=lambda exchange: exchange in ("NFO", "MCX"))
    adapter = wire_mixed(proxy)

    fresh, _ = run_stale_check(proxy)

    assert adapter.disconnected, "most open-market contracts were silent, so the feed must be rebuilt"
    assert proxy.broker_adapters["admin"] is fresh


def test_the_gate_reads_each_exchange_once_a_minute_and_maps_indices():
    asked = []
    now = [600.0]

    def is_open(exchange):
        asked.append(exchange)
        return exchange == "NSE"

    gate = SessionGate(is_open=is_open, clock=lambda: now[0])
    assert gate.in_session("NSE_INDEX") is True
    assert gate.in_session("nse") is True
    assert gate.in_session("MCX") is False
    assert asked == ["NSE", "MCX"], "each exchange is read once within a minute"
    now[0] = 659.0
    gate.in_session("NSE")
    assert asked == ["NSE", "MCX"]
    now[0] = 660.0
    gate.in_session("NSE")
    assert asked == ["NSE", "MCX", "NSE"], "a new minute reads the calendar again"
    assert gate.in_session("BSE_INDEX") is False
    assert asked[-1] == "BSE"


@pytest.mark.parametrize(("silent", "rebuilt"), [(400, False), (1900, True)])
def test_a_feed_silent_because_the_market_is_closed_is_rebuilt_rarely(proxy, silent, rebuilt):
    # 23-Dec-2026, 00:00 to 03:00: a rebuild every 72 seconds, each answered with a snapshot.
    proxy._session_gate = SessionGate(is_open=lambda exchange: False)
    adapter = wire_user(proxy)
    proxy.last_tick_time["admin"] = time.time() - silent
    run_stale_check(proxy)
    assert adapter.disconnected is rebuilt


def test_silence_before_the_open_does_not_count_at_the_open(proxy):
    is_open = [False]
    proxy._session_gate = SessionGate(is_open=lambda exchange: is_open[0], clock=lambda: 0)
    adapter = wire_user(proxy)
    proxy.last_tick_time["admin"] = time.time() - 1000
    run_stale_check(proxy)
    is_open[0] = True
    proxy._session_gate = SessionGate(is_open=lambda exchange: True)
    run_stale_check(proxy)
    assert not adapter.disconnected
    proxy._last_closed["admin"] = time.time() - 400  # five minutes on, still not one tick
    run_stale_check(proxy)
    assert adapter.disconnected


def test_a_rebuild_that_did_not_help_is_not_repeated_every_three_minutes(proxy):
    # Mostly untraded contracts: each rebuild brings a snapshot tick (which clears
    # the ordinary backoff) and then the same silence.
    adapter = wire_mixed(proxy)
    first, _ = run_stale_check(proxy)
    assert adapter.disconnected and proxy.broker_adapters["admin"] is first

    proxy._recover_state.clear()
    proxy.last_tick_time["admin"] = time.time()
    proxy._majority_stale_since["admin"] = time.time() - 400
    run_stale_check(proxy)
    assert proxy.broker_adapters["admin"] is first, "rebuilt again at once"

    # A feed still dead once the wait is over is rebuilt again.
    count, last = proxy._majority_rebuilds["admin"]
    proxy._majority_rebuilds["admin"] = (count, last - proxy.MAJORITY_WAIT_SECONDS - 1)
    second, _ = run_stale_check(proxy)
    assert proxy.broker_adapters["admin"] is second
    assert proxy._majority_rebuilds["admin"][0] == 2


@pytest.mark.parametrize(
    ("since_last", "count", "expected"), [(301, 1, 2), (900, 1, 2), (901, 1, 1), (601, 2, 3)]
)
def test_majority_rebuilds_count_as_one_run_only_when_close_together(
    proxy, since_last, count, expected
):
    proxy._majority_rebuilds["admin"] = (count, 1000.0)
    proxy._note_majority_rebuild("admin", 1000.0 + since_last)
    assert proxy._majority_rebuilds["admin"][0] == expected


def test_majority_wait_doubles_up_to_an_hour(proxy):
    waits = []
    for count in (1, 2, 3, 4, 5, 9):
        proxy._majority_rebuilds["admin"] = (count, 0.0)
        waits.append(proxy._majority_rebuild_wait("admin", 0.0))
    assert waits == [300, 600, 1200, 2400, 3600, 3600]


def test_a_recent_contract_keeps_its_last_tick_through_the_cleanup(proxy):
    proxy._last_cleanup_time = 0.0
    proxy._cleanup_interval = 300
    proxy._throttle_entry_max_age = 60
    now = time.time()
    proxy.last_message_time = {("A", "NFO", 2): now - 90, ("B", "NFO", 2): now - 200}
    proxy._cleanup_stale_throttle_entries()
    assert list(proxy.last_message_time) == [("A", "NFO", 2)]


def test_a_client_that_left_does_not_hold_the_feed(proxy):
    wire_user(proxy)
    assert not proxy._other_client_holds_feed("admin", "new")
    proxy.clients[111] = object()
    assert proxy._other_client_holds_feed("admin", "new")
    assert not proxy._other_client_holds_feed("admin", 111)
