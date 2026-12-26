<h1>
  <a href="https://modhack2003.github.io/scopefold/">
    <picture>
      <source media="(max-width: 640px) and (prefers-reduced-motion: no-preference)" srcset="https://raw.githubusercontent.com/modhack2003/scopefold/main/assets/scopefold-mobile.gif">
      <source media="(max-width: 640px)" srcset="https://raw.githubusercontent.com/modhack2003/scopefold/main/assets/scopefold-mobile.png">
      <source media="(prefers-reduced-motion: no-preference)" srcset="https://raw.githubusercontent.com/modhack2003/scopefold/main/assets/scopefold-wide.gif">
      <img src="assets/scopefold-cover.svg" width="100%" alt="Scopefold coverage. Each dot represents one of the 3,886 records in the bundled snapshot.">
    </picture>
  </a>
</h1>

**Scopefold** is a searchable catalog of public bug bounty and vulnerability disclosure programs from HackerOne, Bugcrowd, and independent directories.

<p>
  <a href="https://modhack2003.github.io/scopefold/"><img src="assets/link-explore.svg" alt="Explore coverage in WebGL" width="198"></a>
  <a href="docs/catalog-filters.md"><img src="assets/link-filters.svg" alt="Read the catalog filter reference" width="157"></a>
  <a href="#let-your-ai-agent-set-up-the-mcp"><img src="assets/link-mcp.svg" alt="Jump to the MCP setup prompt" width="151"></a>
</p>

[Browse programs](https://modhack2003.github.io/scopefold/explore.html) · [Run offline](#run-your-first-query) · [Source report](https://modhack2003.github.io/scopefold/explore.html#report) · [Recent changes](https://modhack2003.github.io/scopefold/explore.html#changes) · [RSS](https://modhack2003.github.io/scopefold/changes.xml)

Open a program to review its policy, scope evidence, and account instructions. Compare two or three programs side by side, then export a profile or comparison as JSON or Markdown. Your watchlist stays in your browser.

## Let your AI agent set up the MCP

The Model Context Protocol (MCP) server uses **Python 3.9+ and its standard library only** (no `pip` install or Rust toolchain needed — runs on Linux, macOS, Windows, Termux, and 512 MB RAM devices). You can query the catalog without an API token.

Click **Copy** in the upper-right corner of this block, then paste the prompt into your coding agent.

```text
Set up Scopefold's read-only catalog in my current MCP client.
On the host that runs its stdio servers, reuse an existing checkout
or clone https://github.com/modhack2003/scopefold.git

Follow docs/mcp-setup.md and my client's guide in docs/agent-prompts/.
For an unlisted client, use docs/mcp-setup-prompt.md. On Android,
use docs/mcp-setup-termux.md. Skip the optional Bugcrowd connection.

Run scripts/check_mcp.py first. If it passes, register catalog_mcp.py
or reuse its existing entry. Preserve unrelated settings.
Call catalog_status with {} through this client and show program_count,
captured_at, and updated_at if present. Report the local check separately.
If the client call fails, tell me what still needs to be done.
```

[Manual setup for Linux, macOS, and Windows](docs/mcp-setup.md) · [Android / Termux guide](docs/mcp-setup-termux.md)

<details>
<summary><strong>Choose a client-specific prompt</strong></summary>

Each link opens a dedicated prompt with its own Copy button.

| Environment | Setup prompts |
| --- | --- |
| Terminal | [Claude Code](docs/agent-prompts/claude-code.md) · [Codex](docs/agent-prompts/codex.md) · [Gemini CLI](docs/agent-prompts/gemini-cli.md) · [OpenCode](docs/agent-prompts/opencode.md) · [PentestCode](docs/agent-prompts/pentestcode.md) |
| Editors | [Cline](docs/agent-prompts/cline.md) · [Cursor](docs/agent-prompts/cursor.md) · [GitHub Copilot in VS Code](docs/agent-prompts/copilot-vscode.md) · [Google Antigravity](docs/agent-prompts/antigravity.md) |
| Other agents | [Agent Zero](docs/agent-prompts/agent-zero.md) · [ARTEX](docs/agent-prompts/artex.md) · [Decepticon](docs/agent-prompts/decepticon.md) · [Harmas Agent](docs/agent-prompts/harmas.md) · [Hermes Agent](docs/agent-prompts/hermes.md) · [OpenClaw](docs/agent-prompts/openclaw.md) |
| Android | [Termux](docs/agent-prompts/termux.md) |
| Custom client | [General setup and verification](docs/mcp-setup-prompt.md) |

</details>

## Connect a Bugcrowd token

**Optional.** Use the same MCP server to [compare a public Bugcrowd engagement](docs/bugcrowd.md) with its catalog record. To [check your own submissions](docs/bugcrowd.md#check-your-submissions), use a separate read-only token.

Enter tokens only at the hidden prompt in your own terminal. Never paste them into chat.

<details>
<summary><strong>Show the Bugcrowd setup prompt</strong></summary>

```text
Connect Bugcrowd to my Scopefold MCP for public engagement reviews.
Follow docs/agent-prompts/bugcrowd.md in the Scopefold repository
https://github.com/modhack2003/scopefold

Reuse my existing registration if available. If I need a token, give me the
local wizard command and wait for me to run it in my own terminal.
Never request, read, or print my token. Verify the connection from
the CLI and my MCP client and report both results separately.
```

[Full agent prompt](docs/agent-prompts/bugcrowd.md) · [Manual setup](docs/bugcrowd.md#connect-in-two-steps)

</details>

## Run your first query

The command-line tool uses [Python 3.9+](https://www.python.org/downloads/) and its standard library. Once you have the repository, you can query the bundled SQLite snapshot offline.

```sh
git clone https://github.com/modhack2003/scopefold.git
cd scopefold
```

You can also [download the ZIP](https://github.com/modhack2003/scopefold/archive/refs/heads/main.zip) and open the extracted folder containing `catalog.py`. On Windows, replace `python3` with `py -3`.

```sh
python3 catalog.py search --name Mozilla --limit 1
```

The bundled snapshot has two matches. With `--limit 1`, the first result in `programs` is [Mozilla Client Security Bug Bounty](https://modhack2003.github.io/scopefold/explore.html?program=independent%3Amozilla-client#profile) (`independent:mozilla-client`). Pass `next_offset` as `--offset` to read the next page.

| Task | Command |
| --- | --- |
| Read the full record | `python3 catalog.py show independent:mozilla-client` |
| List [available filters](docs/catalog-filters.md) | `python3 catalog.py filters` |
| Check snapshot dates and counts | `python3 catalog.py stats` |
| See where the data came from | `python3 catalog.py sources` |
| Verify SQLite and run a sample query | `python3 catalog.py doctor --catalog-only` |

To use a SQL editor, [download the bundled SQLite snapshot](https://github.com/modhack2003/scopefold/raw/refs/heads/main/data/catalog.sqlite3.gz) and decompress it.

<details>
<summary><strong>How to read the records</strong></summary>

A community listing can lack an owner-reviewed policy. Check the linked policy and scope for current terms. Scope counts measure published rows. Reward bounds use the listed maximum and currency. A missing account method is recorded as `unknown`.

</details>

## How an agent reads the catalog

Your client starts [`catalog_mcp.py`](catalog_mcp.py) over stdio. The server opens the bundled or cached SQLite snapshot read-only. In this example, `catalog_count` returns the number of Bugcrowd listings in the bundled snapshot.

<picture>
  <source media="(max-width: 640px) and (prefers-reduced-motion: no-preference)" srcset="https://raw.githubusercontent.com/modhack2003/scopefold/main/assets/workflow-mobile.gif">
  <source media="(max-width: 640px)" srcset="https://raw.githubusercontent.com/modhack2003/scopefold/main/assets/workflow-mobile.png">
  <source media="(prefers-reduced-motion: no-preference)" srcset="https://raw.githubusercontent.com/modhack2003/scopefold/main/assets/workflow.gif">
  <img src="assets/workflow.png" width="100%" alt="A researcher asks how many Bugcrowd listings there are. The agent calls catalog_count with the Bugcrowd filter. Scopefold queries SQLite read-only and returns a total of 519. The agent reports that count.">
</picture>

<details>
<summary><strong>Questions you can ask your agent</strong></summary>

| Ask the agent | MCP tool | Where the answer comes from |
| --- | --- | --- |
| When was this snapshot taken? | `catalog_status` | SQLite snapshot metadata |
| Which filters can I use? | `catalog_filter_options` | Filter definitions built into the catalog |
| How many listings match these filters? | `catalog_count` | A filtered count in SQLite |
| What policy is recorded for this program? | `review_program_policy` | The record for that exact name or ID, with source references when available |

[All MCP tools and server architecture](docs/mcp-architecture.md)

</details>

<details>
<summary><strong>See the data sources and CLI path</strong></summary>

```mermaid
flowchart TD
    H["HackerOne"] --> DB[("SQLite snapshot")]
    B["Bugcrowd"] --> DB
    I["Independent directories"] --> DB
    DB --> CLI["Python CLI"]
    DB --> MCP["Local MCP server"]
    CLI --> R["Matching records as JSON"]
    MCP --> P["Coverage counts and named policy reviews"]
```

</details>

## Catalog updates

The [refresh workflow](.github/workflows/catalog-refresh.yml) runs every six hours and refreshes directories whose last successful check was at least 48 hours ago. See the [source report](https://modhack2003.github.io/scopefold/explore.html#report) for the latest check times.

The explorer and MCP server can show newer counts than the bundled CLI snapshot. The server checks for updates at startup and on the next catalog read after an hour. It keeps serving the current snapshot while it verifies a download. Add `--offline` to the server arguments to skip update checks, or `--database PATH` to pin a snapshot.

<details>
<summary><strong>Build from a newer JSON snapshot</strong></summary>

```sh
python3 catalog.py --database updated.sqlite3.gz build New_Snapshot.json --previous data/catalog.sqlite3.gz
python3 catalog.py --database updated.sqlite3.gz stats
python3 publish_catalog.py --database updated.sqlite3.gz
```

</details>

[Snapshot maintenance, recovery, and evidence format](docs/snapshot-maintenance.md)
