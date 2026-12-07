# Connect Bugcrowd

Use the [copy-and-paste setup prompt](agent-prompts/bugcrowd.md) to have your coding agent install and register Scopefold. If Scopefold is already registered, update its checkout and keep the registration. Enter the token in your own terminal on the machine and under the OS account that run the MCP.

## Connect in two steps

1. Open [Bugcrowd API Credentials](https://bugcrowd.com/settings/api_credentials) and create a token with an expiry and only `read:engagement_list`. Bugcrowd requires verified identity and Hacker API access. [Bugcrowd authentication](https://docs.bugcrowd.com/hacker-api/authentication/)
2. From your Scopefold checkout, run the wizard with the venv interpreter. Paste the value exactly as Bugcrowd gives it, including the `Token` prefix, at the hidden prompt.

   **Linux and macOS**

   ```sh
   .venv/bin/python catalog.py bugcrowd setup
   ```

   **Windows PowerShell**

   ```powershell
   .\.venv\Scripts\python.exe catalog.py bugcrowd setup
   ```

The wizard verifies the token before saving it. On Windows it uses the local Windows Credential Manager. On Linux and macOS it uses a file readable only by your OS user under `~/.config/scopefold/`. The MCP reads the credential on demand. For headless setups with an existing secret manager, it also accepts `BUGCROWD_HACKER_API_TOKEN` from the process environment.

## Use the connection

| Task | Command or MCP tool |
| --- | --- |
| Check Bugcrowd | `catalog.py bugcrowd check` or `bugcrowd_connection_status` |
| Check SQLite, stdio, and Bugcrowd together | `catalog.py doctor --bugcrowd` |
| Review a public engagement you specify | `bugcrowd_review_engagement` with the exact Scopefold `program` ID and Bugcrowd `engagement_id` UUID |
| Rotate or remove the token | Run `catalog.py bugcrowd setup` with the replacement, or `catalog.py bugcrowd forget` to remove the saved copy. Revoke the old token in Bugcrowd. |

Scopefold confirms the public brief anonymously and checks the API response matches the same engagement code. Review results include Bugcrowd's current state, safe harbor and scope counts alongside the catalog snapshot. Scope counts describe rows published by each source, which can count different units. Read the official brief for current terms. Bugcrowd requires an engagement UUID for a live detail request. The Scopefold catalog ID is the `bugcrowd:` identifier shown in the explorer profile. [Bugcrowd Hacker API reference](https://docs.bugcrowd.com/hacker-api/latest/)

If Bugcrowd returns `hacker_api_disabled`, the account needs Hacker API access. For `identity_not_verified`, complete Bugcrowd identity verification. For `insufficient_scope`, use a token with `read:engagement_list`. If the public brief cannot be confirmed, use its Bugcrowd page and Scopefold's existing offline policy review. [Bugcrowd error codes](https://docs.bugcrowd.com/hacker-api/authentication/#error-responses)

## Check your submissions

Create a separate token with an expiry and only `read:submissions` in [Bugcrowd API Credentials](https://bugcrowd.com/settings/api_credentials). Bugcrowd identifies your account from the token. The same local MCP registration can use both tokens.

Run these from your Scopefold checkout with the Python interpreter configured for the MCP. Paste the full value into the hidden setup prompt.

```sh
python catalog.py bugcrowd setup --submissions
python catalog.py bugcrowd check --submissions
```

Reload your MCP client's tool list after updating Scopefold. The submission token is stored separately from the engagement token. For headless deployments, use `BUGCROWD_SUBMISSIONS_API_TOKEN` from your local secret manager. To remove the saved copy, use `catalog.py bugcrowd forget --submissions`. Revoke unused tokens in Bugcrowd.

| MCP tool | Input | Returns |
| --- | --- | --- |
| `bugcrowd_list_submissions` | Optional `needs_action: true`, `state`, `limit` and `offset` | A page of submission IDs, states, severity, action needed and latest activity time |
| `bugcrowd_get_submission_status` | A specific `submission_id` UUID | The same status fields for one submission |

Try asking your agent, “Show me the Bugcrowd submissions that need my action.” Scopefold requests submission metadata on demand and returns it to your MCP client. It does not save submission data in SQLite or publish it with the catalog. Submission descriptions, titles and comments are excluded from the MCP response. [Hacker API scopes](https://docs.bugcrowd.com/hacker-api/authentication/#scopes)
