# Compare programs with catalog filters

The CLI, MCP server, and web explorer share **133 declarative filters** across 8 groups, **10 targeting presets**, and **composable `where` predicates** (`=`, `!=`, `>=`, `<=`, `in`, `not_in`, `contains`, `not_contains`, `prefix`, `exists`, `missing`, `any_of`, `all_of`, `none_of`).

## CLI

```sh
python3 catalog.py filters --groups
python3 catalog.py filters --group scope
python3 catalog.py filters --query wildcard
python3 catalog.py presets
python3 catalog.py facets safe_harbor --preset wildcard-friendly
```

Filter with flags, presets, or repeatable `--where` clauses, and stream results in `json`, `jsonl`, `table`, `csv`, `ids`, or `urls`:

```sh
python3 catalog.py search --preset api-critical --format table --limit 10
python3 catalog.py search --platform bugcrowd --has-wildcard-scope true --allows-critical true --sort max_bounty --desc --format urls
python3 catalog.py search --where platform=in:hackerone,bugcrowd --where exclude_policy_rule=all_of:automated_requests_restricted --format jsonl
```

## Filter groups

| Group | What it covers |
| --- | --- |
| `identity` | Platform, exclusions, program type, status, industry, reporting channel, triage service level, name/ID prefix & substring, aliases, linked sources, merged rows, owner portal |
| `reward` | Reward type, exclusions, official confirmation, swag, bounty splitting, min/max payout bounds, currency, floor/ceiling amounts, conflict flags, notes, bounty-eligible & report-only counts |
| `scope` | Categories, exclusions, summary status, row counts, domain/wildcard counts, per-category minimums (`web`, `api`, `mobile`, `source_code`, `desktop`, `hardware`, `network`, `ai`, `iot`, `smart_contract`, `domain_pattern`), `has_wildcard_scope`, `has_android_app`, `has_ios_app`, `has_windows_app`, `has_cidr_or_ip`, `has_executable`, monetary scope table, in/out ratio, raw source types, out-of-scope categories |
| `severity` | `allows_critical`, `min_critical_assets`, `allows_high`, `has_medium_cap_assets`, `has_low_or_none_cap_assets` |
| `policy` | Evidence, review status, safe harbor, disclosure, exclusions for `policy_rule`/`policy_topic`, summaries, reviewed sections, rules/terms/defaults URLs, structured restrictions, human review flag |
| `operations` | Account mode & documentation, active triage, min/max response efficiency, participation period/count, policy mentions accounts, account summary/evidence/guide URL, engagement end date |
| `freshness` | `listed_after`, `first_seen_after`, `initial_baseline`, `launch_after`, policy review/publish/last-seen dates, scope check dates, `max_policy_age_days`, `max_scope_age_days` |
| `geography` | Language, country, technology tags and exclusions, `has_country_hint`, `has_language`, policy/scope URL substring, policy URL domain |

- Filters combine with AND. Missing values stay unknown and are excluded when filtering on the field.
- Boolean filters accept `true` or `false`. Dates use `YYYY-MM-DD`.
- Bounty bounds (`min_bounty`, `max_bounty`, `min_bounty_floor`, `max_bounty_floor`) default to `USD` unless `reward_currency` is set.
- `max_participants` requires `participation_period`.

## Built-in presets

Use `python3 catalog.py presets` or MCP `catalog_presets`:

- `web-bounty-fast`, `wildcard-friendly`, `api-critical`, `android-paid`, `ios-paid`, `automation-allowed`, `safe-harbor-bounty`, `small-scope-starter`, `high-payout-usd`, `source-code-review`.

## MCP

Discover groups or search filters instead of loading all definitions at once:

```json
{ "group": "scope", "query": "wildcard" }
```

Count with filters, presets, or composable `where` predicates:

```json
{
  "preset": "wildcard-friendly",
  "where": [
    { "field": "platform", "op": "in", "value": ["hackerone", "bugcrowd"] },
    { "field": "policy_rule", "op": "none_of", "value": ["automated_requests_restricted"] }
  ]
}
```
