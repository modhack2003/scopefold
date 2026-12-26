"""Discover and exercise the catalog MCP tools over real stdio JSON-RPC (stdlib only)."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

BASE_TOOLS = {
    "catalog_status",
    "catalog_filter_groups",
    "catalog_filter_options",
    "catalog_presets",
    "catalog_count",
    "catalog_facet_counts",
    "catalog_changes",
    "catalog_sources",
    "catalog_health",
    "review_program_policy",
    "bugcrowd_connection_status",
    "bugcrowd_review_engagement",
    "bugcrowd_list_submissions",
    "bugcrowd_get_submission_status",
}
SEARCH_TOOLS = {
    "catalog_search",
    "catalog_get_program",
    "catalog_compare",
    "catalog_export_shortlist",
}
LIVE_TOOLS = {
    "bugcrowd_connection_status",
    "bugcrowd_review_engagement",
    "bugcrowd_list_submissions",
    "bugcrowd_get_submission_status",
}


class StdioClient:
    def __init__(self, command, args, cwd):
        self.proc = subprocess.Popen(
            [command, *args],
            cwd=cwd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.next_id = 0

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        for stream in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            try:
                if stream:
                    stream.close()
            except OSError:
                pass
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)

    def send(self, method, params=None, notify=False):
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        if not notify:
            self.next_id += 1
            msg["id"] = self.next_id
        self.proc.stdin.write((json.dumps(msg) + "\n").encode("utf-8"))
        self.proc.stdin.flush()
        if notify:
            return None
        line = self.proc.stdout.readline()
        if not line:
            stderr = self.proc.stderr.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"MCP server closed stdout unexpectedly. stderr: {stderr}")
        response = json.loads(line.decode("utf-8"))
        if "error" in response:
            raise RuntimeError(f"MCP JSON-RPC error: {response['error']}")
        return response["result"]

    def call_tool(self, name, arguments=None):
        return self.send("tools/call", {"name": name, "arguments": arguments or {}})


def payload(result):
    if result.get("isError"):
        raise RuntimeError(f"MCP tool call failed: {result.get('content')}")
    if result.get("structuredContent") is not None:
        return result["structuredContent"]
    return json.loads(result["content"][0]["text"])


def _run_session(server_python, server, database_path, working_directory, enable_search=False):
    args = [str(server), "--offline", "--database", str(database_path.resolve())]
    if enable_search:
        args.append("--enable-search")
    with StdioClient(server_python, args, working_directory) as client:
        init = client.send("initialize", {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "scopefold-check", "version": "1.0"},
        })
        assert init["serverInfo"]["name"] == "bounty-catalog"
        client.send("notifications/initialized", notify=True)
        assert client.send("ping") == {}

        tools = {tool["name"]: tool for tool in client.send("tools/list")["tools"]}
        expected = BASE_TOOLS | (SEARCH_TOOLS if enable_search else set())
        assert set(tools) == expected, f"Unexpected tool set: {sorted(tools)}"
        assert all(tool["annotations"]["readOnlyHint"] for tool in tools.values())
        assert {name for name, tool in tools.items() if tool["annotations"]["openWorldHint"]} == LIVE_TOOLS

        status = payload(client.call_tool("catalog_status"))
        assert isinstance(status["program_count"], int) and status["program_count"] > 0
        assert status["captured_at"]
        assert status["filter_count"] >= 100
        return status, _verify_calls(client, status, enable_search, database_path)


def _verify_calls(client, status, enable_search, database_path):
    total = payload(client.call_tool("catalog_count", {"filters": {}}))
    assert total["total"] == status["program_count"], "MCP and database counts differ."

    health = payload(client.call_tool("catalog_health"))
    assert health["status"] == "ok" and health["transport"] == "stdlib-stdio"

    groups = payload(client.call_tool("catalog_filter_groups"))
    assert len(groups["groups"]) == 8 and groups["total_filters"] >= 100

    options = payload(client.call_tool("catalog_filter_options", {"group": "severity"}))
    assert options["total"] >= 5 and "allows_critical" in options["filters"]

    presets = payload(client.call_tool("catalog_presets"))
    assert "wildcard-friendly" in presets["presets"]

    matches = payload(client.call_tool("catalog_count", {"filters": {
        "platform": "bugcrowd", "policy_published_after": "2026-01-01",
        "min_scope_entries": 1, "account_documented": False,
    }}))
    assert set(matches) == {"total"} and matches["total"] > 0

    where_match = payload(client.call_tool("catalog_count", {
        "where": [{"field": "platform", "op": "in", "value": ["hackerone", "bugcrowd"]}],
    }))
    assert where_match["total"] > 0

    facets = payload(client.call_tool("catalog_facet_counts", {"facet": "platform", "limit": 5}))
    assert facets["values"] and facets["values"][0]["count"] > 0

    rejected = client.call_tool("catalog_count", {"filters": {"name": "mozilla"}})
    assert rejected["isError"]

    if database_path.name == "catalog.sqlite3.gz":
        policy = payload(client.call_tool("review_program_policy", {
            "program": "independent:mozilla-client",
        }))
        assert policy["status"] == "found"
        assert policy["program_id"] == "independent:mozilla-client"
        assert policy["policy"]["url"].startswith("https://www.mozilla.org/")
        assert policy["sources"]
        assert "scope" not in policy and "test_accounts" not in policy

        account = payload(client.call_tool("review_program_policy", {
            "program": "independent:mozilla-client", "section": "test_accounts",
        }))
        assert account["details"]["mode"] == "unknown"

        scope = payload(client.call_tool("review_program_policy", {
            "program": "independent:mozilla-client", "section": "scope",
        }))
        assert scope["section"] == "scope"

        for text in ("  mozilla client security bug bounty  ", "%", "' OR 1=1 --"):
            result = payload(client.call_tool("review_program_policy", {"program": text}))
            assert result["status"] == ("found" if text.startswith(" ") else "not_found")
        invalid = client.call_tool("review_program_policy", {"program": "x" * 201})
        assert invalid["isError"]

    if enable_search:
        found = payload(client.call_tool("catalog_search", {
            "preset": "wildcard-friendly", "sort": "max_bounty", "desc": True, "limit": 3,
        }))
        assert found["total"] > 0 and len(found["programs"]) <= 3
        first_id = found["programs"][0]["id"]
        full = payload(client.call_tool("catalog_get_program", {"program": first_id}))
        assert full["status"] == "found" and full["program"]["id"] == first_id
        if len(found["programs"]) >= 2:
            cmp_res = payload(client.call_tool("catalog_compare", {
                "programs": [found["programs"][0]["id"], found["programs"][1]["id"]],
            }))
            assert len(cmp_res["comparison"]) == 2
        exported = payload(client.call_tool("catalog_export_shortlist", {
            "preset": "wildcard-friendly", "format": "urls", "limit": 3,
        }))
        assert exported["data"]
    return total["total"]


def check(server_python: str, database=None, enable_search=False) -> None:
    server = Path(__file__).resolve().parents[1] / "catalog_mcp.py"
    database_path = Path(database) if database is not None else server.parent / "data" / "catalog.sqlite3.gz"
    with TemporaryDirectory() as working_directory:
        status, total = _run_session(server_python, server, database_path, working_directory, enable_search)
    mode = "search-enabled" if enable_search else "default"
    print(f"MCP stdio check passed ({mode}). Snapshot contains {total:,} records and {status['filter_count']} filters.")


def doctor(database, catalog_only=False):
    from catalog import count_matches, open_catalog

    if sys.version_info < (3, 9):
        raise ValueError("Use Python 3.9 or newer for Scopefold.")
    print(f"Python {sys.version.split()[0]} · {sys.executable}")
    with open_catalog(database) as conn:
        if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("SQLite integrity check failed. Replace the local snapshot.")
        total = count_matches(conn, {})
        conn.execute("SELECT json_extract(record, '$.id') FROM program LIMIT 1").fetchone()
    print(f"SQLite integrity and sample query passed · {total:,} records")
    if catalog_only:
        return
    try:
        check(sys.executable, database, enable_search=False)
    except Exception as error:
        raise ValueError(f"MCP stdio check failed for {database}. {error!r}") from error


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server-python", default=sys.executable)
    parser.add_argument("--database", type=Path)
    parser.add_argument("--enable-search", action="store_true")
    args = parser.parse_args()
    check(args.server_python, args.database, enable_search=args.enable_search)
