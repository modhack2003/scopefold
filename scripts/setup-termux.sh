#!/usr/bin/env sh
# setup-termux.sh — install and verify Scopefold MCP on Android/Termux.
#
#   sh scripts/setup-termux.sh                 # fast zero-dependency install + verify (512 MB RAM safe)
#   sh scripts/setup-termux.sh --register      # also register "scopefold" in PentestCode config
#   sh scripts/setup-termux.sh --enable-search # include --enable-search in printed/registered config
#   sh scripts/setup-termux.sh --offline       # include --offline in printed/registered config
#
# Scopefold's MCP server now uses Python's standard library only (zero pip
# packages, no Rust, no maturin, no pydantic-core build). Works on 512 MB RAM
# devices in seconds. Full guide: docs/mcp-setup-termux.md
set -eu

case "${PREFIX:-}" in
  *com.termux*) ;;
  *) echo "setup-termux.sh: run this inside Termux on Android (see docs/mcp-setup.md for Linux/macOS/Windows)." >&2; exit 1 ;;
esac

REGISTER=0
ENABLE_SEARCH=0
OFFLINE=0
for arg in "$@"; do
  case "$arg" in
    --register) REGISTER=1 ;;
    --enable-search) ENABLE_SEARCH=1 ;;
    --offline) OFFLINE=1 ;;
    *) echo "setup-termux.sh: unknown argument: $arg" >&2; exit 2 ;;
  esac
done

# --- locate (or clone) the repo ------------------------------------------
if [ -f "./catalog_mcp.py" ]; then
  REPO_DIR="$(pwd)"
else
  REPO_DIR="$HOME/scopefold"
  if [ -d "$REPO_DIR/.git" ]; then
    git -C "$REPO_DIR" pull --ff-only >/dev/null 2>&1 || true
  else
    pkg install -y git >/dev/null 2>&1 || true
    git clone --depth 1 https://github.com/modhack2003/scopefold.git "$REPO_DIR"
  fi
fi
cd "$REPO_DIR"
echo "setup-termux.sh: repo at $REPO_DIR"

# --- minimal Termux packages (no Rust/maturin/pip required) ---------------
if ! command -v python3 >/dev/null 2>&1; then
  echo "setup-termux.sh: refreshing package index and installing python..."
  pkg update -y >/dev/null
  pkg install -y git python >/dev/null
fi
python3 --version

echo "setup-termux.sh: verifying zero-dependency stdio handshake..."
python3 scripts/check_mcp.py
if [ "$ENABLE_SEARCH" = 1 ]; then
  python3 scripts/check_mcp.py --enable-search
fi

PY_BIN="$(command -v python3)"
SERVER="$REPO_DIR/catalog_mcp.py"
CMD_JSON="$(PY_BIN="$PY_BIN" SERVER="$SERVER" ENABLE_SEARCH="$ENABLE_SEARCH" OFFLINE="$OFFLINE" python3 - <<'PYEOF'
import json, os
cmd = [os.environ["PY_BIN"], os.environ["SERVER"]]
if os.environ["OFFLINE"] == "1":
    cmd.append("--offline")
if os.environ["ENABLE_SEARCH"] == "1":
    cmd.append("--enable-search")
print(json.dumps(cmd))
PYEOF
)"

echo
echo "=== registration for PentestCode / OpenCode v2 (merge into ~/.config/pentestcode/opencode.json) ==="
cat <<EOF
{
  "mcp": {
    "servers": {
      "scopefold": {
        "type": "local",
        "command": $CMD_JSON,
        "disabled": false
      }
    }
  }
}
EOF

echo
echo "=== registration for mcpServers clients (Claude / Cline / Antigravity / Cursor / Gemini CLI) ==="
PY_BIN="$PY_BIN" SERVER="$SERVER" ENABLE_SEARCH="$ENABLE_SEARCH" OFFLINE="$OFFLINE" python3 - <<'PYEOF'
import json, os
args = [os.environ["SERVER"]]
if os.environ["OFFLINE"] == "1":
    args.append("--offline")
if os.environ["ENABLE_SEARCH"] == "1":
    args.append("--enable-search")
print(json.dumps({"mcpServers": {"bounty-catalog": {"command": os.environ["PY_BIN"], "args": args}}}, indent=2))
PYEOF

if [ "$REGISTER" = 1 ]; then
  mkdir -p "$HOME/.config/pentestcode"
  CMD_JSON="$CMD_JSON" python3 - <<'PYEOF'
import json, os
p = os.path.expanduser("~/.config/pentestcode/opencode.json")
d = {}
if os.path.exists(p):
    with open(p, encoding="utf-8") as fh:
        d = json.load(fh)
d.setdefault("mcp", {}).setdefault("servers", {})["scopefold"] = {
    "type": "local",
    "command": json.loads(os.environ["CMD_JSON"]),
    "disabled": False,
}
with open(p, "w", encoding="utf-8") as fh:
    json.dump(d, fh, indent=2)
print("registered scopefold in", p)
PYEOF
  pkill -f "usr/bin/pentestcode serve" 2>/dev/null || true
  echo "restarted pentestcode background service (if it was running)"
fi

echo "setup-termux.sh: done. In your client, call catalog_status to verify."
