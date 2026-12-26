# Catalog MCP architecture

The MCP server (`catalog_mcp.py`) runs over **local stdio using Python's standard library only** — no `pip` install, no `pydantic-core` or `rpds-py`, no Rust toolchain. It runs on **Python 3.9+**, Linux, macOS, Windows, Android/Termux, Alpine, and **512 MB RAM devices** (measured under 30 MB peak RSS).

```mermaid
flowchart LR
    Host["MCP client"] -->|"stdio JSON-RPC 2.0"| Server["Stdlib Catalog MCP"]
    Server -->|"parameterized low-RAM SQLite (ro)"| DB["Cached SQLite snapshot"]
    Server -->|"counts, facets, policy review"| Host
```

## Tools

### Always-on tools (14)

| Tool | Input | Result |
| --- | --- | --- |
| `catalog_status` | None | Snapshot timestamps, coverage, filter/preset counts |
| `catalog_filter_groups` | None | The 8 filter groups, counts per group, and `where` operators |
| `catalog_filter_options` | Optional `group`, `query`, `limit`, `offset` | Paginated filter definitions (133 filters) |
| `catalog_presets` | None | Built-in targeting presets and expanded filter dicts |
| `catalog_count` | Optional `filters`, `where`, `preset` | Aggregate matching count |
| `catalog_facet_counts` | `facet`, optional `filters`, `where`, `preset`, `limit` | Top value breakdown counts without returning records |
| `catalog_changes` | Optional `since`, `kind`, `limit`, `offset` | Snapshot diff events |
| `catalog_sources` | None | Source URLs and coverage counts |
| `catalog_health` | None | Integrity check, RSS MB, SQLite low-memory PRAGMAs, cache path |
| `review_program_policy` | Exact name/ID, optional `section` (`policy`, `disclosure`, `test_accounts`, `scope`), `offset` | One named program's policy, disclosure, accounts, or scope summary |
| `bugcrowd_connection_status` | None | Optional Hacker API connection status |
| `bugcrowd_review_engagement` | Catalog ID and engagement UUID | Live status, safe harbor, and scope counts beside catalog data |
| `bugcrowd_list_submissions` | Optional `state`, `needs_action`, pagination | Authenticated report status metadata |
| `bugcrowd_get_submission_status` | Exact submission UUID | Status metadata for one submission |

### Opt-in search & shortlist tools (+4 with `--enable-search`)

Pass `--enable-search` (or set `SCOPEFOLD_ENABLE_SEARCH=1`) to expose direct target listing and comparison tools:

| Tool | Input | Result |
| --- | --- | --- |
| `catalog_search` | `filters`, `where`, `preset`, `query`, `sort`, `desc`, `limit`, `offset`, `fields` | Paginated target shortlist |
| `catalog_get_program` | Exact name or catalog ID | Full catalog record + source references |
| `catalog_compare` | 2–3 names or catalog IDs | Side-by-side reward, scope, policy, and triage comparison |
| `catalog_export_shortlist` | `filters`, `where`, `preset`, `query`, `format` (`urls`/`ids`/`jsonl`/`csv`/`table`), `limit` | Ready-to-pipe shortlist export |

## Runtime and low-memory design

- Decompresses `catalog.sqlite3.gz` once into a single SHA-256 keyed cache file under `$SCOPEFOLD_CACHE_DIR` / `$XDG_CACHE_HOME/scopefold` / `~/.cache/scopefold` (removing stale unpacked copies immediately).
- Opens read-only SQLite connections with `query_only = ON`, `cache_size = -2000` (2 MB cap, tunable via `SCOPEFOLD_SQLITE_CACHE_KB`), `mmap_size = 0`, and `temp_store = FILE`.
- Streams snapshot updates in 64 KB chunks; use `--offline` to skip network checks, `--cache-dir PATH` to relocate the cache, or `--database PATH` to pin a snapshot.
- Verifies cleanly with `python3 scripts/check_mcp.py` (stdlib only, no extra packages).
