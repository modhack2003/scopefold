"""Serve Scopefold catalog & policy tools over MCP stdio using Python stdlib only.

Zero third-party dependencies (no pydantic-core, rpds-py, or Rust build needed).
Runs on Python 3.9+, Termux, Alpine, Linux, macOS, Windows, and 512 MB RAM devices.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory

from bugcrowd_api import BugcrowdError, get_submission, list_submissions, review_engagement, verify_connection
from catalog import (
    DEFAULT_DATABASE,
    ALL_SELECT_FIELDS,
    GROUPS,
    PRESETS,
    SORT_FIELDS,
    _sqlite_cache_kb,
    cache_dir,
    compact,
    count_matches,
    expand_preset,
    facet_counts,
    filter_groups,
    filter_options,
    format_output,
    list_presets,
    open_catalog,
    search_records,
)
from catalog_filters import WHERE_OPERATORS
from catalog_review import project_section

SERVER_NAME = "bounty-catalog"
SERVER_VERSION = "1.2.0"
SUPPORTED_PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
DEFAULT_PROTOCOL = "2025-06-18"
MAX_LINE_BYTES = 2 * 1024 * 1024

READ_ONLY_LOCAL = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}
READ_ONLY_LIVE = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": True,
}


class ToolInputError(ValueError):
    """Raised when an MCP tool call supplies invalid arguments."""


def _require_str(args, name, min_len=1, max_len=200, default=None, optional=False):
    if name not in args or args[name] is None:
        if optional:
            return default
        raise ToolInputError(f"Missing required argument '{name}'.")
    value = args[name]
    if not isinstance(value, str):
        raise ToolInputError(f"Argument '{name}' must be a string.")
    if len(value) < min_len or len(value) > max_len:
        raise ToolInputError(f"Argument '{name}' length must be between {min_len} and {max_len}.")
    return value


def _require_int(args, name, minimum=0, maximum=2147483647, default=0):
    if name not in args or args[name] is None:
        return default
    value = args[name]
    if type(value) is not int or not minimum <= value <= maximum:
        raise ToolInputError(f"Argument '{name}' must be an integer between {minimum} and {maximum}.")
    return value


def _require_bool(args, name, default=False):
    if name not in args or args[name] is None:
        return default
    value = args[name]
    if type(value) is not bool:
        raise ToolInputError(f"Argument '{name}' must be a boolean.")
    return value


def _validate_filters(args, name="filters", max_len=None):
    if name not in args or args[name] is None:
        return {}
    raw = args[name]
    if not isinstance(raw, dict):
        raise ToolInputError(f"Argument '{name}' must be an object.")
    limit = max_len if max_len is not None else len(filter_options())
    if len(raw) > limit:
        raise ToolInputError(f"Too many filters (maximum {limit}).")
    for key, value in raw.items():
        if not isinstance(key, str) or type(value) not in (str, int, bool):
            raise ToolInputError(f"Filter '{key}' must use a string key and string/int/bool value.")
    return raw


def _validate_where(args, name="where"):
    if name not in args or args[name] is None:
        return []
    raw = args[name]
    if not isinstance(raw, list) or len(raw) > 50:
        raise ToolInputError("Argument 'where' must be a list of up to 50 predicate objects.")
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("field"), str) or not isinstance(item.get("op"), str):
            raise ToolInputError("Each 'where' entry needs string 'field' and 'op' properties.")
    return raw


def _check_unknown_keys(args, allowed):
    if not isinstance(args, dict):
        raise ToolInputError("Tool arguments must be a JSON object.")
    extra = set(args.keys()) - set(allowed)
    if extra:
        raise ToolInputError(f"Unexpected argument(s): {', '.join(sorted(extra))}.")


def _process_rss_mb():
    try:
        import resource
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        # macOS reports bytes; Linux/Android report kilobytes.
        divisor = 1024 * 1024 if sys.platform == "darwin" else 1024
        return round(rss / divisor, 2)
    except Exception:
        return None


def _resolve_filters(args):
    preset = _require_str(args, "preset", max_len=64, optional=True)
    filters = _validate_filters(args)
    if preset:
        filters = expand_preset(preset, filters)
    return filters


class StdioMCPServer:
    """Minimal pure-stdlib MCP JSON-RPC 2.0 server over stdio."""

    def __init__(self, name=SERVER_NAME, version=SERVER_VERSION):
        self.name = name
        self.version = version
        self.tools = {}

    def register(self, name, description, input_schema, handler, annotations=READ_ONLY_LOCAL):
        self.tools[name] = {
            "name": name,
            "description": description,
            "inputSchema": input_schema,
            "annotations": dict(annotations),
            "handler": handler,
        }

    def list_tools_payload(self):
        return [
            {
                "name": tool["name"],
                "description": tool["description"],
                "inputSchema": tool["inputSchema"],
                "annotations": tool["annotations"],
            }
            for tool in self.tools.values()
        ]

    def call_tool(self, name, arguments):
        tool = self.tools.get(name)
        if tool is None:
            raise KeyError(name)
        try:
            result = tool["handler"](arguments if arguments is not None else {})
        except (ToolInputError, ValueError) as error:
            return {
                "content": [{"type": "text", "text": str(error)}],
                "isError": True,
            }
        return {
            "content": [{"type": "text", "text": compact(result)}],
            "structuredContent": result,
            "isError": False,
        }

    def handle_message(self, message):
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
        has_id = "id" in message
        req_id = message.get("id")
        method = message.get("method")
        params = message.get("params")

        if not isinstance(method, str):
            if not has_id:
                return None
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32600, "message": "Invalid Request"}}

        if method.startswith("notifications/"):
            return None

        if method == "initialize":
            client_version = params.get("protocolVersion") if isinstance(params, dict) else None
            negotiated = client_version if client_version in SUPPORTED_PROTOCOLS else DEFAULT_PROTOCOL
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": negotiated,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": self.name, "version": self.version},
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": self.list_tools_payload()}}

        if method == "tools/call":
            if not isinstance(params, dict) or not isinstance(params.get("name"), str):
                return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "Invalid params"}}
            try:
                payload = self.call_tool(params["name"], params.get("arguments"))
            except KeyError:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": f"Unknown tool: {params['name']}"},
                }
            return {"jsonrpc": "2.0", "id": req_id, "result": payload}

        if not has_id:
            return None
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}

    def run(self, stdin=None, stdout=None):
        in_stream = stdin if stdin is not None else sys.stdin.buffer
        out_stream = stdout if stdout is not None else sys.stdout.buffer
        while True:
            raw = in_stream.readline(MAX_LINE_BYTES + 1)
            if not raw:
                break
            if len(raw) > MAX_LINE_BYTES:
                err = {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Request too large"}}
                out_stream.write((compact(err) + "\n").encode("utf-8"))
                out_stream.flush()
                # Drain remainder of oversized line so framing recovers cleanly.
                while not raw.endswith(b"\n"):
                    raw = in_stream.readline(MAX_LINE_BYTES)
                    if not raw:
                        return
                continue
            line = raw.strip()
            if not line:
                continue
            try:
                message = json.loads(line.decode("utf-8"))
            except (ValueError, UnicodeError):
                err = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
                out_stream.write((compact(err) + "\n").encode("utf-8"))
                out_stream.flush()
                continue
            response = self.handle_message(message)
            if response is not None:
                out_stream.write((compact(response) + "\n").encode("utf-8"))
                out_stream.flush()


def _schema_obj(properties=None, required=None):
    schema = {"type": "object", "properties": properties or {}, "additionalProperties": False}
    if required:
        schema["required"] = list(required)
    return schema


def _lookup_program(conn, name_or_id):
    rows = conn.execute(
        """
        SELECT record FROM program
        WHERE id = ? COLLATE NOCASE OR name = ? COLLATE NOCASE
            OR EXISTS (SELECT 1 FROM json_each(program.record, '$.history.aliases')
                       WHERE value = ? COLLATE NOCASE)
        ORDER BY id = ? COLLATE NOCASE DESC
        LIMIT 2
        """,
        (name_or_id, name_or_id, name_or_id, name_or_id),
    ).fetchall()
    if not rows:
        return "not_found", None
    first = json.loads(rows[0]["record"])
    if len(rows) > 1 and first["id"].lower() != name_or_id.lower():
        return "ambiguous", None
    return "found", first


def _source_refs(conn, record):
    source_row = conn.execute("SELECT value FROM metadata WHERE key = 'sources'").fetchone()
    source_index = json.loads(source_row["value"]) if source_row else {}
    sources = {}
    for key in record.get("sources", []):
        if key in source_index:
            entry = source_index[key]
            sources[key] = {f: entry[f] for f in ("url", "type", "source_updated_at") if f in entry}
    return sources


def create_server(database: Path, snapshots=None, enable_search: bool = False,
                  cache_root: Path | None = None, offline: bool = False) -> StdioMCPServer:
    def connection():
        if snapshots is not None:
            return snapshots.connection()
        return open_catalog(database, cache_root=cache_root)

    server = StdioMCPServer()

    # --- Live optional Bugcrowd tools (4) ---
    def handle_bc_status(args):
        _check_unknown_keys(args, ())
        try:
            return verify_connection()
        except BugcrowdError as error:
            return {"status": error.code, "message": str(error)}

    def handle_bc_review(args):
        _check_unknown_keys(args, ("program", "engagement_id"))
        program = _require_str(args, "program", 1, 200)
        engagement_id = _require_str(args, "engagement_id", 36, 36)
        with connection() as conn:
            row = conn.execute(
                "SELECT record FROM program WHERE id = ? COLLATE NOCASE AND platform = 'bugcrowd'",
                (program.strip(),),
            ).fetchone()
        if row is None:
            return {"status": "not_found", "message": "Provide an exact Bugcrowd catalog ID."}
        try:
            return review_engagement(json.loads(row["record"]), engagement_id)
        except BugcrowdError as error:
            return {"status": error.code, "message": str(error)}

    def handle_bc_list_subs(args):
        _check_unknown_keys(args, ("limit", "offset", "needs_action", "state"))
        limit = _require_int(args, "limit", 1, 25, default=10)
        offset = _require_int(args, "offset", 0, 2147483647, default=0)
        needs_action = _require_bool(args, "needs_action", default=False)
        state = _require_str(args, "state", 1, 32, optional=True)
        try:
            return list_submissions(limit, offset, needs_action, state)
        except BugcrowdError as error:
            return {"status": error.code, "message": str(error)}

    def handle_bc_get_sub(args):
        _check_unknown_keys(args, ("submission_id",))
        submission_id = _require_str(args, "submission_id", 36, 36)
        try:
            return get_submission(submission_id)
        except BugcrowdError as error:
            return {"status": error.code, "message": str(error)}

    # --- Always-on local read-only catalog tools (10) ---
    def handle_status(args):
        _check_unknown_keys(args, ())
        with connection() as conn:
            rows = conn.execute("""
                SELECT key, value FROM metadata
                WHERE key IN ('schema_version', 'captured_at', 'updated_at',
                              'program_count', 'upgrade_coverage', 'previous_snapshot_at',
                              'source_coverage', 'refresh_sources')
            """)
            result = {row["key"]: json.loads(row["value"]) for row in rows}
            if snapshots is not None:
                result["snapshot_sync"] = snapshots.status(result)
            result["filter_count"] = len(filter_options())
            result["preset_count"] = len(PRESETS)
            result["search_tools_enabled"] = enable_search
            return result

    def handle_filter_groups(args):
        _check_unknown_keys(args, ())
        return {"groups": filter_groups(), "total_filters": len(filter_options()),
                "where_operators": sorted(WHERE_OPERATORS)}

    def handle_filter_options(args):
        _check_unknown_keys(args, ("group", "query", "limit", "offset"))
        group = _require_str(args, "group", 1, 64, optional=True)
        query = _require_str(args, "query", 1, 100, optional=True)
        offset = _require_int(args, "offset", 0, 1000, default=0)
        limit = _require_int(args, "limit", 1, 200, default=None) if args.get("limit") is not None else None
        all_matches = filter_options(group=group, query=query)
        page = filter_options(group=group, query=query, offset=offset, limit=limit)
        next_offset = offset + limit if limit is not None and offset + limit < len(all_matches) else None
        return {
            "total": len(all_matches),
            "next_offset": next_offset,
            "filters": page,
        }

    def handle_presets(args):
        _check_unknown_keys(args, ())
        return {"presets": list_presets()}

    def handle_count(args):
        _check_unknown_keys(args, ("filters", "where", "preset"))
        filters = _resolve_filters(args)
        where = _validate_where(args)
        with connection() as conn:
            return {"total": count_matches(conn, filters, where=where)}

    def handle_facet_counts(args):
        _check_unknown_keys(args, ("facet", "filters", "where", "preset", "limit"))
        facet = _require_str(args, "facet", 1, 64)
        filters = _resolve_filters(args)
        where = _validate_where(args)
        limit = _require_int(args, "limit", 1, 100, default=20)
        with connection() as conn:
            values = facet_counts(conn, facet, filters=filters, where=where, limit=limit)
            return {"facet": facet, "values": values}

    def handle_changes(args):
        _check_unknown_keys(args, ("since", "kind", "limit", "offset"))
        since = _require_str(args, "since", 10, 40, optional=True)
        kind = _require_str(args, "kind", 1, 20, optional=True)
        if kind is not None and kind not in {"added", "updated", "missing"}:
            raise ToolInputError("Argument 'kind' must be added, updated, or missing.")
        limit = _require_int(args, "limit", 1, 100, default=20)
        offset = _require_int(args, "offset", 0, 100000, default=0)
        with connection() as conn:
            row = conn.execute("SELECT value FROM metadata WHERE key = 'change_history'").fetchone()
            events = json.loads(row["value"]) if row else []
        filtered = [
            e for e in events
            if (not since or str(e.get("at", "")) >= since) and (not kind or e.get("kind") == kind)
        ]
        page = filtered[offset:offset + limit]
        next_offset = offset + limit if offset + limit < len(filtered) else None
        return {"total": len(filtered), "next_offset": next_offset, "events": page}

    def handle_sources(args):
        _check_unknown_keys(args, ())
        with connection() as conn:
            row = conn.execute("SELECT value FROM metadata WHERE key = 'sources'").fetchone()
            sources = json.loads(row["value"]) if row else {}
            cov_row = conn.execute("SELECT value FROM metadata WHERE key = 'source_coverage'").fetchone()
            source_coverage = json.loads(cov_row["value"]) if cov_row else {}
        return {"sources": sources, "source_coverage": source_coverage}

    def handle_health(args):
        _check_unknown_keys(args, ())
        with connection() as conn:
            count = conn.execute("SELECT count(*) FROM program").fetchone()[0]
            integrity = conn.execute("PRAGMA quick_check").fetchone()[0]
            cache_size = conn.execute("PRAGMA cache_size").fetchone()[0]
            mmap_size = conn.execute("PRAGMA mmap_size").fetchone()[0]
            temp_store = conn.execute("PRAGMA temp_store").fetchone()[0]
            active_path = snapshots.path if snapshots is not None else database
        size_bytes = active_path.stat().st_size if active_path.is_file() else None
        return {
            "status": "ok" if integrity == "ok" else "degraded",
            "transport": "stdlib-stdio",
            "python_version": sys.version.split()[0],
            "program_count": count,
            "filter_count": len(filter_options()),
            "preset_count": len(PRESETS),
            "rss_mb": _process_rss_mb(),
            "sqlite_cache_kb_target": _sqlite_cache_kb(),
            "sqlite_pragmas": {
                "cache_size": cache_size,
                "mmap_size": mmap_size,
                "temp_store": temp_store,
            },
            "database_bytes": size_bytes,
            "cache_dir": str(cache_dir(cache_root)),
            "offline": offline,
            "search_tools_enabled": enable_search,
        }

    def handle_review_policy(args):
        _check_unknown_keys(args, ("program", "section", "offset"))
        program = _require_str(args, "program", 1, 200)
        section = _require_str(args, "section", 1, 32, optional=True)
        if section is not None and section not in {"policy", "disclosure", "test_accounts", "scope"}:
            raise ToolInputError("Argument 'section' must be policy, disclosure, test_accounts, or scope.")
        offset = _require_int(args, "offset", 0, 10000, default=0)
        name_or_id = program.strip()
        if not name_or_id:
            return {"status": "missing_input", "message": "Provide an exact program name or catalog ID."}
        with connection() as conn:
            status_code, record = _lookup_program(conn, name_or_id)
            if status_code == "not_found":
                return {"status": "not_found"}
            if status_code == "ambiguous":
                return {"status": "ambiguous", "message": "Provide the exact catalog ID."}
            sources = _source_refs(conn, record)

        if section is not None:
            proj_key = "policy" if section == "disclosure" else section
            details = project_section(record, proj_key)
            if section == "disclosure":
                details = {k: details.get(k) for k in ("url", "review", "disclosure", "safe_harbor")}
            elif section == "policy":
                entries = details.pop("sections", [])
                details["section_count"] = len(entries)
                details["excerpt"] = entries[offset] if offset < len(entries) else None
                details["next_offset"] = offset + 1 if offset + 1 < len(entries) else None
            elif section == "scope":
                details["maximum_severity_caps"] = record.get("scope", {}).get("maximum_severity_caps")
                details["bounty_eligible_in_scope_count"] = record.get("scope", {}).get("bounty_eligible_in_scope_count")
                details["report_only_in_scope_count"] = record.get("scope", {}).get("report_only_in_scope_count")
            return {"status": "found", "program_id": record["id"], "section": section,
                    "details": details, "sources": sources}

        policy = record["policy"]
        return {
            "status": "found",
            "program_id": record["id"],
            "program_name": record["name"],
            "platform": record["platform"],
            "listing_status": record["status"],
            "evidence_level": record["selection"].get("evidence_level"),
            "policy": {
                f: policy.get(f)
                for f in ("url", "review", "summary", "disclosure", "safe_harbor",
                          "rule_signals", "rule_summary", "topics_to_review")
            },
            "sources": sources,
        }

    # --- Register always-on tools (14) ---
    server.register(
        "bugcrowd_connection_status",
        "Check the optional Bugcrowd connection. Returns connection status only.",
        _schema_obj(),
        handle_bc_status,
        READ_ONLY_LIVE,
    )
    server.register(
        "bugcrowd_review_engagement",
        "Review a researcher-named public Bugcrowd program by catalog ID and engagement UUID.",
        _schema_obj(
            {
                "program": {"type": "string", "minLength": 1, "maxLength": 200},
                "engagement_id": {"type": "string", "minLength": 36, "maxLength": 36},
            },
            required=("program", "engagement_id"),
        ),
        handle_bc_review,
        READ_ONLY_LIVE,
    )
    server.register(
        "bugcrowd_list_submissions",
        "Read report status metadata. Set needs_action to true for reports awaiting your action.",
        _schema_obj({
            "limit": {"type": "integer", "minimum": 1, "maximum": 25, "default": 10},
            "offset": {"type": "integer", "minimum": 0, "default": 0},
            "needs_action": {"type": "boolean", "default": False},
            "state": {"type": ["string", "null"], "maxLength": 32},
        }),
        handle_bc_list_subs,
        READ_ONLY_LIVE,
    )
    server.register(
        "bugcrowd_get_submission_status",
        "Read status metadata for one report by its exact Bugcrowd submission UUID.",
        _schema_obj(
            {"submission_id": {"type": "string", "minLength": 36, "maxLength": 36}},
            required=("submission_id",),
        ),
        handle_bc_get_sub,
        READ_ONLY_LIVE,
    )
    server.register(
        "catalog_status",
        "Read the date, aggregate coverage, and filter/preset counts of the local catalog snapshot.",
        _schema_obj(),
        handle_status,
        READ_ONLY_LOCAL,
    )
    server.register(
        "catalog_filter_groups",
        "List the 8 filter groups, filter counts per group, and supported composable where operators.",
        _schema_obj(),
        handle_filter_groups,
        READ_ONLY_LOCAL,
    )
    server.register(
        "catalog_filter_options",
        "List catalog filters with optional group/query search and pagination.",
        _schema_obj({
            "group": {"type": "string", "enum": sorted(GROUPS)},
            "query": {"type": "string", "maxLength": 100},
            "limit": {"type": "integer", "minimum": 1, "maximum": 200},
            "offset": {"type": "integer", "minimum": 0},
        }),
        handle_filter_options,
        READ_ONLY_LOCAL,
    )
    server.register(
        "catalog_presets",
        "List built-in targeting filter presets and their expanded filter dictionaries.",
        _schema_obj(),
        handle_presets,
        READ_ONLY_LOCAL,
    )
    server.register(
        "catalog_count",
        "Count matching records for planning using filters, a preset, and/or composable where clauses.",
        _schema_obj({
            "filters": {"type": "object", "additionalProperties": {"type": ["string", "integer", "boolean"]}},
            "where": {
                "type": "array",
                "maxItems": 50,
                "items": {
                    "type": "object",
                    "properties": {
                        "field": {"type": "string"},
                        "op": {"type": "string", "enum": sorted(WHERE_OPERATORS)},
                        "value": {},
                    },
                    "required": ["field", "op"],
                },
            },
            "preset": {"type": "string", "enum": sorted(PRESETS)},
        }),
        handle_count,
        READ_ONLY_LOCAL,
    )
    server.register(
        "catalog_facet_counts",
        "Count top distinct values for a facet or filter field without returning individual records.",
        _schema_obj(
            {
                "facet": {"type": "string", "minLength": 1, "maxLength": 64},
                "filters": {"type": "object", "additionalProperties": {"type": ["string", "integer", "boolean"]}},
                "where": {"type": "array", "maxItems": 50},
                "preset": {"type": "string", "enum": sorted(PRESETS)},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
            },
            required=("facet",),
        ),
        handle_facet_counts,
        READ_ONLY_LOCAL,
    )
    server.register(
        "catalog_changes",
        "List recorded snapshot change events with optional date, kind, and pagination filters.",
        _schema_obj({
            "since": {"type": "string", "minLength": 10, "maxLength": 40},
            "kind": {"type": "string", "enum": ["added", "updated", "missing"]},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
            "offset": {"type": "integer", "minimum": 0, "default": 0},
        }),
        handle_changes,
        READ_ONLY_LOCAL,
    )
    server.register(
        "catalog_sources",
        "Return catalog source definitions, URLs, and coverage counts.",
        _schema_obj(),
        handle_sources,
        READ_ONLY_LOCAL,
    )
    server.register(
        "catalog_health",
        "Check runtime health, SQLite low-memory PRAGMAs, RSS memory usage, cache directory, and integrity.",
        _schema_obj(),
        handle_health,
        READ_ONLY_LOCAL,
    )
    server.register(
        "review_program_policy",
        "Review a named program, optionally requesting policy, disclosure, test_accounts, or scope section.",
        _schema_obj(
            {
                "program": {"type": "string", "minLength": 1, "maxLength": 200},
                "section": {"type": ["string", "null"], "enum": ["policy", "disclosure", "test_accounts", "scope", None]},
                "offset": {"type": "integer", "minimum": 0, "default": 0},
            },
            required=("program",),
        ),
        handle_review_policy,
        READ_ONLY_LOCAL,
    )

    # --- Optional opt-in search/shortlist tools (+4 when --enable-search) ---
    if enable_search:
        def handle_search(args):
            _check_unknown_keys(args, ("filters", "where", "preset", "query", "sort", "desc", "limit", "offset", "fields"))
            filters = _resolve_filters(args)
            where = _validate_where(args)
            query_text = _require_str(args, "query", 1, 200, optional=True)
            sort = _require_str(args, "sort", 1, 40, default="name", optional=True)
            desc = _require_bool(args, "desc", default=False)
            limit = _require_int(args, "limit", 1, 100, default=20)
            offset = _require_int(args, "offset", 0, 100000, default=0)
            fields = args.get("fields")
            if fields is not None:
                if not isinstance(fields, list) or not all(isinstance(f, str) for f in fields):
                    raise ToolInputError("Argument 'fields' must be a list of field names.")
            with connection() as conn:
                return search_records(
                    conn, filters=filters, where=where, query_text=query_text,
                    sort=sort, desc=desc, limit=limit, offset=offset, fields=fields,
                )

        def handle_get_program(args):
            _check_unknown_keys(args, ("program",))
            program = _require_str(args, "program", 1, 200).strip()
            with connection() as conn:
                status_code, record = _lookup_program(conn, program)
                if status_code != "found":
                    return {"status": status_code}
                sources = _source_refs(conn, record)
            return {"status": "found", "program": record, "sources": sources}

        def handle_compare(args):
            _check_unknown_keys(args, ("programs",))
            programs = args.get("programs")
            if not isinstance(programs, list) or not 2 <= len(programs) <= 3 or not all(isinstance(p, str) for p in programs):
                raise ToolInputError("Provide 2 to 3 program names or catalog IDs.")
            results = []
            with connection() as conn:
                for name_or_id in programs:
                    status_code, record = _lookup_program(conn, name_or_id.strip())
                    if status_code != "found":
                        results.append({"query": name_or_id, "status": status_code})
                        continue
                    scope = record.get("scope", {})
                    meta = record.get("platform_metadata", {})
                    results.append({
                        "query": name_or_id,
                        "status": "found",
                        "id": record["id"],
                        "name": record["name"],
                        "platform": record["platform"],
                        "listing_status": record["status"],
                        "evidence_level": record.get("selection", {}).get("evidence_level"),
                        "reward": record.get("reward"),
                        "safe_harbor": record.get("policy", {}).get("safe_harbor"),
                        "disclosure": record.get("policy", {}).get("disclosure"),
                        "account_mode": record.get("test_accounts", {}).get("mode"),
                        "in_scope_count": scope.get("in_scope_count"),
                        "out_of_scope_count": scope.get("out_of_scope_count"),
                        "categories": scope.get("categories"),
                        "maximum_severity_caps": scope.get("maximum_severity_caps"),
                        "triage_active": meta.get("triage_active"),
                        "response_efficiency_percent": meta.get("response_efficiency_percent"),
                        "policy_url": record.get("policy", {}).get("url"),
                        "scope_url": scope.get("url"),
                    })
            return {"comparison": results}

        def handle_export_shortlist(args):
            _check_unknown_keys(args, ("filters", "where", "preset", "query", "format", "limit", "sort", "desc"))
            filters = _resolve_filters(args)
            where = _validate_where(args)
            query_text = _require_str(args, "query", 1, 200, optional=True)
            fmt = _require_str(args, "format", 2, 16, default="urls", optional=True)
            if fmt not in {"jsonl", "csv", "ids", "urls", "table"}:
                raise ToolInputError("Argument 'format' must be jsonl, csv, ids, urls, or table.")
            limit = _require_int(args, "limit", 1, 100, default=25)
            sort = _require_str(args, "sort", 1, 40, default="name", optional=True)
            desc = _require_bool(args, "desc", default=False)
            with connection() as conn:
                result = search_records(
                    conn, filters=filters, where=where, query_text=query_text,
                    sort=sort, desc=desc, limit=limit, offset=0,
                )
            return {"total": result["total"], "format": fmt, "data": format_output(result, fmt)}

        server.register(
            "catalog_search",
            "Search matching catalog programs using 125+ filters, presets, where clauses, and sorting.",
            _schema_obj({
                "filters": {"type": "object", "additionalProperties": {"type": ["string", "integer", "boolean"]}},
                "where": {"type": "array", "maxItems": 50},
                "preset": {"type": "string", "enum": sorted(PRESETS)},
                "query": {"type": "string", "maxLength": 200},
                "sort": {"type": "string", "enum": sorted(SORT_FIELDS)},
                "desc": {"type": "boolean", "default": False},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
                "offset": {"type": "integer", "minimum": 0, "default": 0},
                "fields": {"type": "array", "items": {"type": "string", "enum": sorted(ALL_SELECT_FIELDS)}},
            }),
            handle_search,
            READ_ONLY_LOCAL,
        )
        server.register(
            "catalog_get_program",
            "Read the full catalog record for one exact program name or catalog ID.",
            _schema_obj({"program": {"type": "string", "minLength": 1, "maxLength": 200}}, required=("program",)),
            handle_get_program,
            READ_ONLY_LOCAL,
        )
        server.register(
            "catalog_compare",
            "Compare 2 to 3 named programs side by side across reward, scope, policy, and triage metadata.",
            _schema_obj(
                {"programs": {"type": "array", "minItems": 2, "maxItems": 3, "items": {"type": "string"}}},
                required=("programs",),
            ),
            handle_compare,
            READ_ONLY_LOCAL,
        )
        server.register(
            "catalog_export_shortlist",
            "Export up to 100 matching programs as urls, ids, jsonl, csv, or table text.",
            _schema_obj({
                "filters": {"type": "object", "additionalProperties": {"type": ["string", "integer", "boolean"]}},
                "where": {"type": "array", "maxItems": 50},
                "preset": {"type": "string", "enum": sorted(PRESETS)},
                "query": {"type": "string", "maxLength": 200},
                "format": {"type": "string", "enum": ["jsonl", "csv", "ids", "urls", "table"], "default": "urls"},
                "sort": {"type": "string", "enum": sorted(SORT_FIELDS)},
                "desc": {"type": "boolean", "default": False},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 25},
            }),
            handle_export_shortlist,
            READ_ONLY_LOCAL,
        )

    return server


def serve(database: Path, snapshots=None, enable_search: bool = False,
          cache_root: Path | None = None, offline: bool = False) -> None:
    ctx = snapshots.connection() if snapshots is not None else open_catalog(database, cache_root=cache_root)
    with ctx as conn:
        conn.execute("SELECT id, name, record FROM program LIMIT 1").fetchone()
        conn.execute("SELECT key, value FROM metadata LIMIT 1").fetchone()
    create_server(
        database, snapshots=snapshots, enable_search=enable_search,
        cache_root=cache_root, offline=offline,
    ).run()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, help="Path to a compressed or unpacked SQLite snapshot")
    parser.add_argument("--cache-dir", type=Path, help="Override cache directory for unpacked snapshots")
    parser.add_argument("--offline", action="store_true", help="Skip network checks and use cached or bundled snapshot")
    parser.add_argument("--enable-search", action="store_true",
                        help="Expose opt-in program search, comparison, and shortlist export tools")
    args = parser.parse_args()
    enable_search = args.enable_search or os.environ.get("SCOPEFOLD_ENABLE_SEARCH") == "1"
    database = args.database or DEFAULT_DATABASE
    if args.cache_dir is not None:
        os.environ["SCOPEFOLD_CACHE_DIR"] = str(args.cache_dir)
    try:
        if args.database is None:
            from snapshot_sync import SnapshotManager
            with TemporaryDirectory(prefix="scopefold-snapshot-") as work:
                snapshots = SnapshotManager(database, Path(work), online=not args.offline)
                snapshots.check_if_due()
                serve(database, snapshots=snapshots, enable_search=enable_search,
                      cache_root=args.cache_dir, offline=args.offline)
        else:
            serve(database, enable_search=enable_search,
                  cache_root=args.cache_dir, offline=True)
    except (OSError, sqlite3.Error, ValueError) as error:
        parser.exit(1, f"Cannot open catalog {database}: {error}\n")


if __name__ == "__main__":
    main()
