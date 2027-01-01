# What this fork changes in OpenAlgo's own files

This fork adds features to [OpenAlgo](https://github.com/marketcalls/openalgo)
and takes its updates. A file of our own never conflicts with an update; a
change to one of OpenAlgo's files can. So:

1. A feature lives in files of its own. Pages, databases and background jobs are
   added in `fork_features.py`, never in `app.py`.
2. An official file gets the shortest hook that works, marked `# fork`.
3. A feature has a setting in `.env`, and does nothing when it is off.
4. A feature keeps its data in its own files and never changes the layout of an
   official database.
5. A mistake in OpenAlgo's own code is reported there, not fixed here.
6. A feature uses the market data already held ([DATA.md](DATA.md)) before it
   asks the broker.

Check before a release and before an update:

```bash
uv run python scripts/fork_check.py
```

It names an edited official file missing from this list, a row that no longer
applies, a file of ours that asks the broker for prices without a row in
DATA.md, and what the next update would meet. It changes nothing.

| File | Why | Test |
|---|---|---|
| `app.py` | Four short hooks into `fork_features.py`, the exit hook that must load first, and one start option | `test/test_fork_features.py` |
| `blueprints/historify.py` | Expired F&O downloads and bulk watchlist import | `test_expired_*` |
| `blueprints/oiprofile.py` | Live open interest and several expiries | `test_oi_profile_*` |
| `blueprints/python_strategy.py` | A strategy's process limit on a shared server |  |
| `blueprints/sandbox.py` | 10 Crore starting capital |  |
| `broker/*/streaming/*` | Open interest carried in live ticks | `test_stream_oi.py` |
| `broker/upstox/api/data.py` | Hooks for a budget per Upstox API; retry on a dropped connection, month limits in history, previous close | `test_upstox_*` |
| `broker/upstox/api/margin_api.py` | Names how many positions Upstox prices at once | `test_sandbox_margin_basket.py` |
| `broker/upstox/api/order_api.py` | Retry on a dropped connection |  |
| `broker/upstox/database/master_contract_db.py` | Equity symbols that share a token with debt; a failed download keeps the old contracts | `test_upstox_master_contract.py` |
| `broker/upstox/mapping/margin_data.py` | The margin Upstox blocks, after the hedge benefit. To offer to OpenAlgo | `test_upstox_margin.py` |
| `database/auth_db.py` | Adds missing login columns to an old database; a failure reason that is not text |  |
| `database/historify_db.py` | Expired F&O tables, tick bars, week and month candles. LARGE: move out later |  |
| `database/latency_groups.py` | Our API endpoints on the latency page | `test_latency_groups.py` |
| `database/master_contract_cache_hook.py` | Fewer full memory clean-ups; the recorder reads a new contract list at once | `test_live_option_book.py` |
| `database/sandbox_db.py` | 10 Crore capital option and its migration |  |
| `database/token_db_enhanced.py` | Equity symbols that share a token with debt |  |
| `database/traffic_db.py` | An error that is not text |  |
| `sandbox/*.py` | Margin fallback, NRML and feed resubscribes. LARGE: `order_manager.py` | `test/sandbox` |
| `restx_api/__init__.py` | Our API endpoints |  |
| `restx_api/data_schemas.py` | Second-interval bars and our endpoints' schemas |  |
| `services/expiry_service.py` | Fewer lines in the log |  |
| `services/historify_service.py` | Bulk import and expired data |  |
| `services/history_service.py` | Local option history and the background history pace. LARGE | `test_gthread_rest_history_limiter.py` |
| `services/intervals_service.py` | Second intervals from stored ticks |  |
| `services/margin_service.py` | Reads how many positions a broker prices at once | `test_sandbox_margin_basket.py` |
| `services/market_data_service.py` | A price that is refused is logged once for each symbol | `test_upstox_stream_modes.py` |
| `services/oi_profile_service.py` | OI Profile over several expiries. LARGE | `test_oi_profile_*` |
| `services/option_chain_service.py` | When each contract last traded, and a broker that did not answer said as such |  |
| `services/option_greeks_service.py` | Fewer lines in the log |  |
| `services/option_symbol_service.py` | One lookup for the market read panel |  |
| `services/options_multiorder_service.py` | Sandbox margin of a whole spread is checked before its first leg is sent |  |
| `services/place_order_service.py` | The broker's own reason for a rejected order |  |
| `services/quotes_service.py` | A broker's request limit answered as such |  |
| `websocket_proxy/*.py` | A feed that goes silent repairs itself. LARGE: `server.py` | `test_websocket_unsubscribe_contract.py` |
| `utils/auth_utils.py` | A contract download that fails before 08:00 is tried again then | `test_master_contract_cutoff_refresh.py` |
| `utils/db_sessions.py` | Sessions of our databases |  |
| `utils/device_auth/api_scope_map.py` | Access rules of our API endpoints | `test_device_auth_api_scope_map.py` |
| `utils/env_check.py` | Signal webhooks' secret, when an install gets its first key salt | `test_rotate_pepper_salt.py` |
| `utils/httpx_client.py` | Connection settings for brokers |  |
| `utils/shutdown.py` | A clean stop with our recorders running | `test_graceful_shutdown.py` |
| `upgrade/migrate_all.py` | Our migrations |  |
| `upgrade/rotate_pepper.py` | Signal webhooks' secret, when the keys are changed | `test_rotate_pepper_salt.py` |
| `frontend/src/App.tsx` | Routes of our pages |  |
| `frontend/src/api/oi-profile.ts` | OI Profile over several expiries |  |
| `frontend/src/components/trading/*` | Our panels, chart studies and their settings on /trading | `ChartPane.actions.test.tsx` |
| `frontend/src/hooks/useSocket.ts` | New recorded minutes reach open charts |  |
| `frontend/src/lib/*.ts` | Our tools in the menu; open interest in live data | `MarketDataManager.test.ts` |
| `frontend/src/lib/trading/*` | Our chart studies and delta spread charts | `expressionFeed.test.ts` |
| `frontend/src/pages/*.tsx` | OI Profile, delta spreads on /trading, Owner Lock in Profile, small additions |  |
| `frontend/src/test/setup.ts` | Tests on newer Node.js |  |
| `frontend/src/types/plotly.d.ts` | Types for our charts |  |
| `frontend/package*.json` | Newer versions of a few packages |  |
| `frontend/vite.config.ts` | Development server settings |  |
| `strategies/indicators/.gitignore` | Our chart indicators are kept in git |  |
| `.claude/skills/chart-indicator/*` | Chart indicator skill knows our studies |  |
| `.github/workflows/ci.yml` | Our tests in CI |  |
| `evals/cache/inventory.json` | Our caches in the cache checks: what each holds, its limit and lock | `test_eval_cache.py` |
| `evals/security/*` | Our routes, queries and one encrypted value in the security checks |  |
| `.gitignore` | Our data and private files |  |
| `.sample.env` | Our settings |  |
| `CLAUDE.md` | Our tools |  |
| `docs/*` | Our notes in the changelog and guides |  |
| `pyproject.toml` | Our packages |  |
| `requirements*.txt` | Our packages | `test_requirements_parity.py` |
| `uv.lock` | Our packages |  |
| `scripts/gthread_*_reviewed.txt` | Our code in the reviewed lists |  |
| `test/*` | Tests of the changes above |  |
