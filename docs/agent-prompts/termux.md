# Termux (Android) setup prompt

Copy this block into an agent that is itself running **on Android/Termux**
(for example PentestCode for Android). For the full manual walkthrough see
[Scopefold MCP on Android / Termux](../mcp-setup-termux.md).

```text
Install the read-only Scopefold catalog MCP for me here on Android/Termux.
Carry out the setup using your shell and configuration tools.

Do NOT follow the Linux venv recipe: Termux venv pip bootstrap is broken
and PyPI has no Android wheels for rpds-py/pydantic-core. Instead:

1. Run `pkg update -y` first (a stale index 404s every download), then
   `pkg install -y git python python-pip libexpat python-rpds-py rust
   maturin openssl pkg-config python-cryptography`.
2. Clone https://github.com/modhack2003/scopefold.git into ~/scopefold
   (or reuse the existing checkout) and cd into it.
3. If `python3 -c "import pydantic_core"` fails, build it locally:
   download the pydantic-core sdist tarball directly from the PyPI JSON
   API (pip's metadata step needs the maturin backend, which Termux
   ships as a CLI binary only), then
   `ANDROID_API_LEVEL=28 maturin build --release --interpreter python3.14`
   (use the device's actual `python3.x`) and unpack the built wheel into
   site-packages with zipfile (pip rejects the android_28_arm64_v8a tag).
   Install typing_extensions with pip.
4. Run `python3 -m pip install -r requirements-mcp.txt`, then
   `python3 scripts/check_mcp.py`. It must print the bundled snapshot's
   record count. If `import cryptography` fails with a PyLong_Type
   dlopen error, uninstall pip's cryptography and use the Termux
   package from step 1 (python-cryptography) instead.
   Simplest shortcut for steps 1-4: `sh scripts/setup-termux.sh`.

Register the server as a local MCP named scopefold (or bounty-catalog if
that name is taken) with command:
["/data/data/com.termux/files/usr/bin/python3",
 "/data/data/com.termux/files/home/scopefold/catalog_mcp.py"]
In PentestCode/OpenCode v2 that entry goes under mcp.servers in
~/.config/pentestcode/opencode.json with "disabled": false (or run
`sh scripts/setup-termux.sh --register`, which also restarts the
background service). Preserve other settings. Do not copy absolute
paths from any desktop/box config - they do not exist on Android.

Once registered, discover tools from this client and call catalog_status
with {}. Report the config location, the returned captured_at and
program_count, and any restart I still need. Report the standalone
check and the verified in-client call separately.
```
