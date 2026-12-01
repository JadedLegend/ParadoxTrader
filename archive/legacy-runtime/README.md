# The older runtime, kept but not used

Moved here on 2026-12-01. Nothing here runs, ships to the server, or is tested. Nothing was deleted.

- `main.py`, `start.sh`, `api/app.py`: the old command line, launcher and wide-open API.
- `core/runtime/agent_loop.py`, `scheduler.py`: the old way agents woke.
- `core/trading/alpaca.py`, `council.py`: the old path that **could place orders**.
- `scripts/build_ui_fixtures.py`: made the preview sample data from the old wake menu. That sample data is now fixed.
- `tests/`: the tests of the above. Six of them (`memory_metadata`, `orientation`, `usage_integration`, `bootstrap`,
  `ui_fixtures`, `lineage_boundaries`) are whole copies; their live cases still run from the main `tests/` folder.

Still in the main tree although the live app does not use them: the mock broker and paper lifecycle (for paper trading), the
forum and messages stores, the market data readers in `data/feeds/`, and helpers those need.
