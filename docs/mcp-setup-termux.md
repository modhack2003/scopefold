# Scopefold MCP on Android / Termux

`catalog_mcp.py` now uses **Python's standard library only** — no `pip` install, no `rust`, no `maturin`, and no `pydantic-core` compilation. It installs in seconds and runs comfortably on **512 MB RAM** Android devices (under 30 MB peak RSS).

## Quick path

From a clone of this repo inside Termux:

```sh
sh scripts/setup-termux.sh                            # verify + print registration JSON
sh scripts/setup-termux.sh --register                 # also enable "scopefold" in PentestCode config
sh scripts/setup-termux.sh --enable-search --register # enable target search/compare/export tools too
```

Requirements: Termux with `python` (3.9+) and `git`. Pass `--offline` if you want to skip background snapshot update checks.

## Register manually

The script prints ready-to-paste JSON for both PentestCode/OpenCode v2 and standard `mcpServers` clients (Claude Code, Cline, Cursor, Antigravity, Gemini CLI):

```json
{
  "mcpServers": {
    "bounty-catalog": {
      "command": "/data/data/com.termux/files/usr/bin/python3",
      "args": ["/data/data/com.termux/files/home/scopefold/catalog_mcp.py", "--offline"]
    }
  }
}
```

## Low-memory environment knobs

- `SCOPEFOLD_CACHE_DIR` (or `XDG_CACHE_HOME`): place the single unpacked `catalog.sqlite3` file outside `/tmp` if desired.
- `SCOPEFOLD_SQLITE_CACHE_KB`: cap SQLite page cache per connection (default `2000`, i.e., ~2 MB).
- `SCOPEFOLD_ENABLE_SEARCH=1`: enable `catalog_search`, `catalog_get_program`, `catalog_compare`, and `catalog_export_shortlist`.
- `SCOPEFOLD_TRUST_PROXY=1`: allow optional Bugcrowd API calls to honor system proxy environment variables.

Verify anytime with:

```sh
python3 scripts/check_mcp.py
python3 scripts/check_mcp.py --enable-search
```
