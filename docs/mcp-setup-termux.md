# Scopefold MCP on Android / Termux

The catalog MCP (`catalog_mcp.py`, stdio) runs natively on Android
through Termux — the same server, same tools, same snapshot. What
differs is only the install: Termux has no glibc wheels, its venv
bootstrap lags the repo Python, and two Rust extensions
(`rpds-py`, `pydantic-core`, plus pip's `cryptography`) have no
Android wheels on PyPI. This page is the Termux-specific path;
the [Linux/macOS setup](mcp-setup.md#1-install-and-check-it) does
not apply unchanged.

Verified on Android 13 (API 33), aarch64, Python 3.14: server
handshake passes and an agent session reads `catalog_status`
(snapshot + program count) through the client.

## Quick path

From a clone of this repo inside Termux:

```sh
sh scripts/setup-termux.sh            # install + verify, prints registration JSON
sh scripts/setup-termux.sh --register # also enable "scopefold" in PentestCode config
```

Requirements: Termux (GitHub/F-Droid build), Android API >= 28,
~600 MB free while building (rust + maturin), network for the
first install. Budget several minutes — `pydantic-core` compiles
on-device (extensions are not downloadable for Android).

## What the script does, and why

1. **`pkg update` first.** A stale apt index makes every download
   404 (`Failed to fetch ... 404 Not Found`); refresh before
   installing anything.
2. **Align Python with the Termux repo** (`pkg install python`).
   Termux's `python-*` packages are built for the repo's current
   Python (3.14 at time of writing). A device left on 3.12 gets
   postinstall failures like `python3.14: command not found` from
   3.14-built modules. Also install **`libexpat`** current
   (2.11+): older builds lack `XML_SetHashSalt16Bytes`, which
   breaks `pyexpat` — and pip with it.
3. **Native Rust extensions come from Termux, not PyPI:**
   `python-rpds-py` and `python-cryptography` are prebuilt for
   Android. Do not let pip build its own `cryptography`: the
   pip-built abi3 wheel fails to load on Termux Python
   (`cannot locate symbol "PyLong_Type"`).
4. **`pydantic-core` is built locally.** PyPI ships no Android
   wheel, and the sdist's PEP 517 backend (the `maturin` Python
   module) doesn't exist on Termux — the Termux `maturin` package
   is the CLI binary only. So: download the sdist tarball
   directly from the PyPI JSON API, then
   `ANDROID_API_LEVEL=28 maturin build --release -i python3.14`
   (needs `pkg install rust maturin`), and unpack the wheel into
   site-packages by hand — pip rejects the resulting
   `android_28_arm64_v8a` wheel tag against Termux's
   `linux_aarch64` tags.
5. **No venv.** Termux venv creation fails in ensurepip when the
   bootstrap wheels lag the upgraded Python. Dependencies are
   installed into the system Python instead (`pip install -r
   requirements-mcp.txt` after steps 2–4; everything left is
   pure-Python wheels).
6. **Verify**: `python3 scripts/check_mcp.py` prints the bundled
   snapshot record count.

## Register in your client

Use absolute Termux paths. For PentestCode/OpenCode v2, merge into
`~/.config/pentestcode/opencode.json`:

```json
{
  "mcp": {
    "servers": {
      "scopefold": {
        "type": "local",
        "command": [
          "/data/data/com.termux/files/usr/bin/python3",
          "/data/data/com.termux/files/home/scopefold/catalog_mcp.py"
        ],
        "disabled": false
      }
    }
  }
}
```

`scripts/setup-termux.sh --register` writes exactly this (and
restarts a running PentestCode background service so it re-reads
config). For other clients use the same command/args pair in
their `mcpServers` shape — see [mcp-setup.md](mcp-setup.md).

Then ask the client to call `catalog_status`. In PentestCode the
server log confirms: `mcp connected server=scopefold tools=8`.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `404 Not Found` fetching `.deb` packages | stale apt index | `pkg update` first |
| `python3.14: command not found` during pkg install | repo Python ≠ device Python | `pkg install python` to align |
| `XML_SetHashSalt16Bytes` dlopen error (pip dies) | libexpat too old for current pyexpat | `pkg install libexpat` |
| venv creation fails in ensurepip, venv has no pip | bootstrap wheels lag repo Python | skip venv; system-wide pip (script does this) |
| pip: `Failed to build 'rpds-py'` / `'pydantic-core'` | no Android wheels on PyPI | `pkg install python-rpds-py`; build pydantic-core per step 4 |
| `cannot locate symbol "PyLong_Type"` on `import cryptography` | pip-built abi3 wheel on Termux Python | uninstall pip's, `pkg install python-cryptography` |
| pip: wheel `android_28_arm64_v8a` “not supported” | tag mismatch vs Termux `linux_aarch64` | unpack wheel into site-packages manually |
| maturin: `Failed to determine Android API level` | missing env | `export ANDROID_API_LEVEL=28` |

## Notes

- The server unpacks the bundled snapshot to a temp dir and opens
  SQLite read-only; background snapshot refresh works the same on
  Termux (network permitting).
- Copying a desktop/box MCP config to the phone does not carry
  over: absolute paths like `/home/kali/scopefold/.venv/bin/python`
  don't exist on Android. Always re-register with Termux paths
  (step "Register" above) — a copied entry left `disabled` or
  pointing at desktop paths is the usual reason scopefold looks
  “broken” after a config copy.
- Bugcrowd token features work the same once the server runs;
  see [bugcrowd.md](bugcrowd.md).
