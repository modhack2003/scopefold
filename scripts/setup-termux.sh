#!/data/data/com.termux/files/usr/bin/bash
# setup-termux.sh — install the Scopefold MCP server on Android/Termux.
#
#   sh scripts/setup-termux.sh            # install deps + verify (prints registration JSON)
#   sh scripts/setup-termux.sh --register # also enable "scopefold" in
#                                         # ~/.config/pentestcode/opencode.json
#
# Why this is not the Linux recipe: Termux has no venv pip bootstrap
# (ensurepip wheels lag the repo Python), PyPI has no Android wheels
# for rpds-py / pydantic-core, and pip's abi3 cryptography wheel can't
# load on Termux Python. This script uses Termux's own prebuilt
# Python packages where they exist and builds pydantic-core locally
# with maturin where they don't. Full walkthrough + troubleshooting:
# docs/mcp-setup-termux.md
set -eu

case "${PREFIX:-}" in
  *com.termux*) ;;
  *) echo "setup-termux.sh: run this inside Termux on Android (see docs/mcp-setup-termux.md for Linux/Windows)." >&2; exit 1 ;;
esac

REGISTER=0
for arg in "$@"; do
  case "$arg" in
    --register) REGISTER=1 ;;
    *) echo "setup-termux.sh: unknown argument: $arg" >&2; exit 2 ;;
  esac
done

export ANDROID_API_LEVEL="${ANDROID_API_LEVEL:-28}"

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

# --- Termux packages -------------------------------------------------------
# pkg update first: a stale apt index 404s every download. python upgrades
# to the repo's current Python (device installs often lag one major);
# libexpat >= 2.11 is required by current pyexpat (XML_SetHashSalt16Bytes);
# python-rpds-py / python-cryptography are Termux's native builds of the
# two Rust extensions PyPI only ships as glibc wheels for.
echo "setup-termux.sh: refreshing package index..."
pkg update -y >/dev/null
echo "setup-termux.sh: installing Termux packages (git, python, rust, maturin, ...) - a few minutes..."
pkg install -y git python python-pip libexpat python-rpds-py \
  rust maturin openssl pkg-config python-cryptography >/dev/null
python3 --version

# --- pydantic-core: build locally (no Android wheel on PyPI) --------------
if python3 -c "import pydantic_core" >/dev/null 2>&1; then
  echo "setup-termux.sh: pydantic_core already importable, skipping build"
else
  echo "setup-termux.sh: building pydantic-core wheel with maturin (several minutes)..."
  WORK="$(mktemp -d)"
  python3 - "$WORK" <<'PYEOF'
import json, sys, urllib.request
work = sys.argv[1]
d = json.load(urllib.request.urlopen("https://pypi.org/pypi/pydantic-core/json", timeout=60))
sdist = [u for u in d["urls"] if u["packagetype"] == "sdist"][0]
open(work + "/url.txt", "w").write(sdist["url"])
open(work + "/file.txt", "w").write(sdist["url"].split("/")[-1])
print("pydantic-core", d["info"]["version"])
PYEOF
  curl -fsSL -o "$WORK/$(cat "$WORK/file.txt")" "$(cat "$WORK/url.txt")"
  tar xzf "$WORK/$(cat "$WORK/file.txt")" -C "$WORK"
  SRC="$(find "$WORK" -maxdepth 1 -type d -name 'pydantic_core-*' | head -n1)"
  PYVER="python3.$(python3 -c 'import sys; print(sys.version_info.minor)')"
  (cd "$SRC" && maturin build --release --interpreter "$PYVER" >/dev/null)
  python3 - "$SRC" <<'PYEOF'
import glob, sys, sysconfig, zipfile
whl = glob.glob(sys.argv[1] + "/target/wheels/*.whl")[0]
zipfile.ZipFile(whl).extractall(sysconfig.get_paths()["purelib"])
print("installed from wheel:", whl)
PYEOF
  rm -rf "$WORK"
  python3 -c "import pydantic_core" || {
    echo "setup-termux.sh: pydantic_core still not importable after wheel build" >&2; exit 1; }
fi

# --- remaining dependencies (pure-Python wheels + prebuilt natives) -------
echo "setup-termux.sh: installing MCP dependencies..."
python3 -m pip install typing_extensions >/dev/null
python3 -m pip install -r requirements-mcp.txt
python3 -c "import cryptography" >/dev/null 2>&1 || {
  echo "setup-termux.sh: cryptography import fails - reinstall the native build: pkg install -y python-cryptography" >&2; exit 1; }

echo "setup-termux.sh: verifying stdio handshake..."
python3 scripts/check_mcp.py

PY_BIN="$(command -v python3)"
SERVER="$REPO_DIR/catalog_mcp.py"
echo
echo "=== registration for PentestCode / OpenCode v2 (merge into ~/.config/pentestcode/opencode.json) ==="
cat <<EOF
{
  "mcp": {
    "servers": {
      "scopefold": {
        "type": "local",
        "command": ["$PY_BIN", "$SERVER"],
        "disabled": false
      }
    }
  }
}
EOF

if [ "$REGISTER" = 1 ]; then
  mkdir -p "$HOME/.config/pentestcode"
  PY_BIN="$PY_BIN" SERVER="$SERVER" python3 - <<'PYEOF'
import json, os
p = os.path.expanduser("~/.config/pentestcode/opencode.json")
d = {}
if os.path.exists(p):
    d = json.load(open(p, encoding="utf-8"))
d.setdefault("mcp", {}).setdefault("servers", {})["scopefold"] = {
    "type": "local",
    "command": [os.environ["PY_BIN"], os.environ["SERVER"]],
    "disabled": False,
}
json.dump(d, open(p, "w", encoding="utf-8"), indent=2)
print("registered scopefold in", p)
PYEOF
  pkill -f "usr/bin/pentestcode serve" 2>/dev/null || true
  echo "restarted pentestcode background service (if it was running)"
fi

echo "setup-termux.sh: done. In your client, call catalog_status to verify."
