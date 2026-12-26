"""Declarative catalog filter registry, composable operators, and targeting presets.

One FilterSpec definition drives SQLite filtering, CLI flags/where clauses,
MCP discovery/validation, and grouped static explorer metadata.
Pure Python standard library (3.9+).
"""

from datetime import date, datetime, timedelta, timezone
import re
from typing import NamedTuple


class Filter(NamedTuple):
    expression: str
    operator: str
    kind: str
    help: str
    group: str = 'general'
    # Optional metadata for tag/json-array/derived evaluation in SQL & explorer.
    source_kind: str = 'expr'  # 'expr', 'tag', 'json_array', 'json_keys'
    source_key: str = ''


def record_field(path):
    return f"json_extract(p.record, '$.{path}')"


def date_field(path):
    return f"substr({record_field(path)}, 1, 10)"


def _has_text(path):
    expr = record_field(path)
    return f"(CASE WHEN typeof({expr}) = 'text' AND length(trim({expr})) > 0 THEN 1 ELSE 0 END)"


def _has_array(path):
    expr = record_field(path)
    return f"(CASE WHEN json_type(p.record, '$.{path}') = 'array' AND json_array_length({expr}) > 0 THEN 1 ELSE 0 END)"


def _has_object(path):
    expr = record_field(path)
    return f"(CASE WHEN json_type(p.record, '$.{path}') = 'object' AND {expr} != '{{}}' THEN 1 ELSE 0 END)"


def _int_or_zero(path):
    return f"COALESCE({record_field(path)}, 0)"


def _url_host(expr):
    # Extract lowercase hostname from https://host/path without Python UDFs.
    no_scheme = f"substr(lower({expr}), instr(lower({expr}), '://') + 3)"
    return (
        f"CASE WHEN instr({expr}, '://') > 0 THEN "
        f"CASE WHEN instr({no_scheme}, '/') > 0 "
        f"THEN substr({no_scheme}, 1, instr({no_scheme}, '/') - 1) "
        f"ELSE {no_scheme} END ELSE NULL END"
    )


def _age_days_expr(path):
    # Approximate calendar age in days using SQLite julianday('now').
    d = date_field(path)
    return (
        f"CASE WHEN length({d}) = 10 THEN "
        f"CAST(max(0, julianday('now') - julianday({d})) AS INTEGER) END"
    )


def _safe_expr_tag_exists(facet, negate=False):
    prefix = 'NOT ' if negate else ''
    return f'{prefix}EXISTS (SELECT 1 FROM tag AS t WHERE t.program_id = p.id AND t.facet = ? AND t.value = ?)'


def _json_array_exists(path, negate=False):
    prefix = 'NOT ' if negate else ''
    return (
        f"{prefix}EXISTS (SELECT 1 FROM json_each(p.record, '$.{path}') AS je "
        f"WHERE lower(CAST(je.value AS TEXT)) = lower(?))"
    )


def _json_keys_exists(path, negate=False):
    prefix = 'NOT ' if negate else ''
    return (
        f"{prefix}EXISTS (SELECT 1 FROM json_each(p.record, '$.{path}') AS je "
        f"WHERE lower(je.key) = lower(?) AND je.value > 0)"
    )


FACETS = {
    'platform': 'platform',
    'program_type': 'program_type',
    'status': 'status',
    'reward': 'reward_type',
    'evidence': 'evidence_level',
    'policy_review': 'policy_review_status',
    'account': 'account_mode',
    'safe_harbor': 'safe_harbor',
}

# Indexed tag facets stored in the `tag` table.
TAGS = {
    'scope': ('scope', 'categories'),
    'technology': ('published', 'technologies'),
    'policy_rule': ('policy', 'rule_signals'),
    'policy_topic': ('policy', 'topics_to_review'),
    'language': ('policy', 'languages'),
    'publisher_country': ('publisher_country_hints',),
}

GROUPS = {
    'identity': 'Identity, platform, and provenance',
    'reward': 'Reward, bounty bounds, and eligibility',
    'scope': 'Scope surface, categories, and asset types',
    'severity': 'Maximum severity caps',
    'policy': 'Policy, legal terms, safe harbor, and disclosure',
    'operations': 'Test accounts, triage, and participation',
    'freshness': 'Dates, freshness, and catalog history',
    'geography': 'Geography, language, technology, and URLs',
}

# Legacy + expanded declarative filters (125+ unique keys across 8 groups).
FILTERS = {
    # --- Group A: Identity, Platform & Provenance (15) ---
    'platform': Filter('p.platform', '=', 'text', 'Match the catalog platform', 'identity'),
    'exclude_platform': Filter('p.platform', '!=', 'text', 'Exclude a catalog platform', 'identity'),
    'program_type': Filter('p.program_type', '=', 'text', 'Match the catalog program type', 'identity'),
    'status': Filter('p.status', '=', 'text', 'Match the catalog status', 'identity'),
    'industry': Filter(record_field('industry'), '=', 'text', 'Published industry label', 'identity'),
    'reporting_channel': Filter(record_field('reporting.channel'), '=', 'text', 'Reporting channel label', 'identity'),
    'service_level': Filter(record_field('platform_metadata.service_level'), '=', 'text', 'Platform triage service level (e.g. Platform, Priority Triage, P1 24/7)', 'identity'),
    'name_contains': Filter('lower(p.name)', 'contains', 'text', 'Program name contains text (case-insensitive)', 'identity'),
    'name_prefix': Filter('lower(p.name)', 'prefix', 'text', 'Program name starts with text (case-insensitive)', 'identity'),
    'id_prefix': Filter('lower(p.id)', 'prefix', 'text', 'Catalog ID starts with prefix (case-insensitive)', 'identity'),
    'has_alias': Filter(_has_array('history.aliases'), '=', 'bool', 'Program has reconciled historical ID aliases', 'identity'),
    'source': Filter('', 'in_list', 'text', 'Program links to a specific catalog source key', 'identity', 'json_array', 'sources'),
    'exclude_source': Filter('', 'not_in_list', 'text', 'Exclude programs linked to a catalog source key', 'identity', 'json_array', 'sources'),
    'min_sources': Filter("COALESCE(json_array_length(p.record, '$.sources'), 0)", '>=', 'integer', 'Minimum number of linked catalog sources', 'identity'),
    'min_merged_rows': Filter(record_field('directory_rows_merged'), '>=', 'integer', 'Minimum merged directory rows', 'identity'),
    'has_owner_portal': Filter(_has_text('policy.program_portal_url'), '=', 'bool', 'Program has a dedicated owner portal URL', 'identity'),

    # --- Group B: Reward, Bounty & Eligibility (16) ---
    'reward': Filter('p.reward_type', '=', 'text', 'Match the catalog reward type', 'reward'),
    'exclude_reward': Filter('p.reward_type', '!=', 'text', 'Exclude a catalog reward type', 'reward'),
    'official_reward': Filter(record_field('selection.reward_confirmed_by_official_listing_or_policy'), '=', 'bool', 'Monetary reward indicated by an official source', 'reward'),
    'offers_swag': Filter(record_field('platform_metadata.offers_swag'), '=', 'bool', 'Published swag indicator', 'reward'),
    'bounty_splitting': Filter(record_field('platform_metadata.allows_bounty_splitting'), '=', 'bool', 'Published bounty splitting indicator', 'reward'),
    'min_bounty': Filter('p.reward_max', '>=', 'integer', 'Minimum listed maximum payout in the selected currency', 'reward'),
    'max_bounty': Filter('p.reward_max', '<=', 'integer', 'Maximum listed maximum payout in the selected currency', 'reward'),
    'reward_currency': Filter('p.reward_currency', '=', 'currency', 'Listed three-letter payout currency', 'reward'),
    'min_bounty_floor': Filter(record_field('reward.min_amount'), '>=', 'integer', 'Minimum listed floor/low payout amount', 'reward'),
    'max_bounty_floor': Filter(record_field('reward.min_amount'), '<=', 'integer', 'Maximum listed floor/low payout amount', 'reward'),
    'min_advertised_ceiling': Filter(record_field('reward.advertised_ceiling_amount'), '>=', 'integer', 'Minimum advertised bonus/ceiling payout amount', 'reward'),
    'has_bounty_range': Filter(
        f"(CASE WHEN {record_field('reward.min_amount')} IS NOT NULL AND p.reward_max IS NOT NULL THEN 1 ELSE 0 END)",
        '=', 'bool', 'Both minimum and maximum payout bounds are listed', 'reward'),
    'has_reward_conflict': Filter(
        f"(CASE WHEN p.reward_type = 'conflicting' OR {_has_array('reward.source_observations')} = 1 THEN 1 ELSE 0 END)",
        '=', 'bool', 'Reward type conflicts across directory sources', 'reward'),
    'has_reward_notes': Filter(_has_text('reward.notes'), '=', 'bool', 'Program includes reward bonus or payout notes', 'reward'),
    'min_bounty_eligible_assets': Filter(record_field('scope.bounty_eligible_in_scope_count'), '>=', 'integer', 'Minimum bounty-eligible in-scope assets', 'reward'),
    'max_report_only_assets': Filter(record_field('scope.report_only_in_scope_count'), '<=', 'integer', 'Maximum report-only (non-bounty) in-scope assets', 'reward'),

    # --- Group C: Scope Surface, Categories & Asset Types (37) ---
    'scope_summary_status': Filter(record_field('scope.summary_status'), '=', 'text', 'Scope summary evidence status', 'scope'),
    'min_scope_entries': Filter(record_field('scope.in_scope_count'), '>=', 'integer', 'Minimum number of published in-scope rows', 'scope'),
    'max_scope_entries': Filter(record_field('scope.in_scope_count'), '<=', 'integer', 'Maximum number of published in-scope rows', 'scope'),
    'min_excluded_entries': Filter(record_field('scope.out_of_scope_count'), '>=', 'integer', 'Minimum number of published out-of-scope rows', 'scope'),
    'max_excluded_entries': Filter(record_field('scope.out_of_scope_count'), '<=', 'integer', 'Maximum number of published out-of-scope rows', 'scope'),
    'min_domains': Filter(record_field('scope.unique_domains'), '>=', 'integer', 'Minimum explicit in-scope hostnames (complete captures)', 'scope'),
    'max_domains': Filter(record_field('scope.unique_domains'), '<=', 'integer', 'Maximum explicit in-scope hostnames (complete captures)', 'scope'),
    'min_wildcards': Filter(record_field('scope.wildcard_entries'), '>=', 'integer', 'Minimum explicit wildcard entries (complete captures)', 'scope'),
    'max_wildcards': Filter(record_field('scope.wildcard_entries'), '<=', 'integer', 'Maximum explicit wildcard entries (complete captures)', 'scope'),
    'in_scope_web_min': Filter(record_field('scope.in_scope_by_category.web'), '>=', 'integer', 'Minimum in-scope web assets', 'scope'),
    'in_scope_api_min': Filter(record_field('scope.in_scope_by_category.api'), '>=', 'integer', 'Minimum in-scope API assets', 'scope'),
    'in_scope_mobile_min': Filter(record_field('scope.in_scope_by_category.mobile'), '>=', 'integer', 'Minimum in-scope mobile assets', 'scope'),
    'in_scope_source_code_min': Filter(record_field('scope.in_scope_by_category.source_code'), '>=', 'integer', 'Minimum in-scope source code repositories', 'scope'),
    'in_scope_desktop_min': Filter(record_field('scope.in_scope_by_category.desktop'), '>=', 'integer', 'Minimum in-scope desktop assets', 'scope'),
    'in_scope_hardware_min': Filter(record_field('scope.in_scope_by_category.hardware'), '>=', 'integer', 'Minimum in-scope hardware assets', 'scope'),
    'in_scope_network_min': Filter(record_field('scope.in_scope_by_category.network'), '>=', 'integer', 'Minimum in-scope network assets', 'scope'),
    'in_scope_ai_min': Filter(record_field('scope.in_scope_by_category.ai'), '>=', 'integer', 'Minimum in-scope AI/model assets', 'scope'),
    'in_scope_iot_min': Filter(record_field('scope.in_scope_by_category.iot'), '>=', 'integer', 'Minimum in-scope IoT assets', 'scope'),
    'in_scope_smart_contract_min': Filter(record_field('scope.in_scope_by_category.smart_contract'), '>=', 'integer', 'Minimum in-scope smart contract assets', 'scope'),
    'in_scope_domain_pattern_min': Filter(record_field('scope.in_scope_by_category.domain_pattern'), '>=', 'integer', 'Minimum in-scope wildcard/domain-pattern rows', 'scope'),
    'in_scope_other_min': Filter(record_field('scope.in_scope_by_category.other'), '>=', 'integer', 'Minimum in-scope other assets', 'scope'),
    'min_in_scope_groups': Filter(record_field('scope.in_scope_group_count'), '>=', 'integer', 'Minimum published in-scope groups', 'scope'),
    'min_out_of_scope_groups': Filter(record_field('scope.out_of_scope_group_count'), '>=', 'integer', 'Minimum published out-of-scope groups', 'scope'),
    'has_wildcard_scope': Filter(
        f"(CASE WHEN {_int_or_zero('scope.in_scope_by_category.domain_pattern')} > 0 "
        f"OR {_int_or_zero('scope.in_scope_by_source_type.wildcard')} > 0 THEN 1 ELSE 0 END)",
        '=', 'bool', 'Structured scope includes at least one wildcard/domain pattern', 'scope'),
    'has_android_app': Filter(
        f"(CASE WHEN {_int_or_zero('scope.in_scope_by_source_type.google_play_app_id')} > 0 "
        f"OR {_int_or_zero('scope.in_scope_by_source_type.android')} > 0 "
        f"OR {_int_or_zero('scope.in_scope_by_source_type.other_apk')} > 0 THEN 1 ELSE 0 END)",
        '=', 'bool', 'In-scope Android app (Play Store, Android, or APK)', 'scope'),
    'has_ios_app': Filter(
        f"(CASE WHEN {_int_or_zero('scope.in_scope_by_source_type.apple_store_app_id')} > 0 "
        f"OR {_int_or_zero('scope.in_scope_by_source_type.ios')} > 0 "
        f"OR {_int_or_zero('scope.in_scope_by_source_type.testflight')} > 0 "
        f"OR {_int_or_zero('scope.in_scope_by_source_type.other_ipa')} > 0 THEN 1 ELSE 0 END)",
        '=', 'bool', 'In-scope iOS app (App Store, iOS, TestFlight, or IPA)', 'scope'),
    'has_windows_app': Filter(
        f"(CASE WHEN {_int_or_zero('scope.in_scope_by_source_type.windows_app_store_app_id')} > 0 THEN 1 ELSE 0 END)",
        '=', 'bool', 'In-scope Windows Store app', 'scope'),
    'has_cidr_or_ip': Filter(
        f"(CASE WHEN {_int_or_zero('scope.in_scope_by_source_type.cidr')} > 0 "
        f"OR {_int_or_zero('scope.in_scope_by_source_type.ip_address')} > 0 THEN 1 ELSE 0 END)",
        '=', 'bool', 'In-scope CIDR range or IP address', 'scope'),
    'has_executable': Filter(
        f"(CASE WHEN {_int_or_zero('scope.in_scope_by_source_type.downloadable_executables')} > 0 THEN 1 ELSE 0 END)",
        '=', 'bool', 'In-scope downloadable executable binary', 'scope'),
    'has_monetary_scope_table': Filter(
        f"(CASE WHEN {_int_or_zero('scope.in_scope_groups_with_monetary_table')} > 0 THEN 1 ELSE 0 END)",
        '=', 'bool', 'At least one scope group publishes a monetary payout table', 'scope'),
    'has_owner_scope_url': Filter(_has_text('scope.owner_scope_url'), '=', 'bool', 'Dedicated owner-published scope URL is recorded', 'scope'),
    'has_scope_summary': Filter(_has_text('scope.summary'), '=', 'bool', 'Written scope summary is present', 'scope'),
    'zero_out_of_scope': Filter(
        f"(CASE WHEN {record_field('scope.out_of_scope_count')} = 0 THEN 1 ELSE 0 END)",
        '=', 'bool', 'Structured scope lists zero out-of-scope rows', 'scope'),
    'scope_in_to_out_ratio_min': Filter(
        f"(CASE WHEN {record_field('scope.in_scope_count')} IS NOT NULL AND {record_field('scope.out_of_scope_count')} IS NOT NULL "
        f"THEN CAST({record_field('scope.in_scope_count')} AS REAL) / "
        f"max(1, {record_field('scope.out_of_scope_count')}) END)",
        '>=', 'integer', 'Minimum ratio of in-scope rows to out-of-scope rows', 'scope'),
    'exclude_scope': Filter('', 'not_in_list', 'text', 'Exclude programs carrying a scope category tag', 'scope', 'tag', 'scope'),
    'source_type': Filter('', 'in_list', 'text', 'In-scope raw source asset type (e.g. wildcard, cidr, api, google_play_app_id)', 'scope', 'json_keys', 'scope.in_scope_by_source_type'),
    'exclude_source_type': Filter('', 'not_in_list', 'text', 'Exclude programs with a raw in-scope source asset type', 'scope', 'json_keys', 'scope.in_scope_by_source_type'),
    'out_of_scope_category': Filter('', 'in_list', 'text', 'Has out-of-scope rows in this category (e.g. web, domain_pattern, mobile)', 'scope', 'json_keys', 'scope.out_of_scope_by_category'),

    # --- Group D: Maximum Severity Caps (5) ---
    'allows_critical': Filter(
        f"(CASE WHEN {_int_or_zero('scope.maximum_severity_caps.critical')} > 0 THEN 1 ELSE 0 END)",
        '=', 'bool', 'At least one in-scope asset allows critical severity', 'severity'),
    'min_critical_assets': Filter(record_field('scope.maximum_severity_caps.critical'), '>=', 'integer', 'Minimum in-scope assets capped at critical severity', 'severity'),
    'allows_high': Filter(
        f"(CASE WHEN {_int_or_zero('scope.maximum_severity_caps.high')} > 0 THEN 1 ELSE 0 END)",
        '=', 'bool', 'At least one in-scope asset allows high severity cap', 'severity'),
    'has_medium_cap_assets': Filter(
        f"(CASE WHEN {_int_or_zero('scope.maximum_severity_caps.medium')} > 0 THEN 1 ELSE 0 END)",
        '=', 'bool', 'Has assets capped at medium severity', 'severity'),
    'has_low_or_none_cap_assets': Filter(
        f"(CASE WHEN {_int_or_zero('scope.maximum_severity_caps.low')} > 0 "
        f"OR {_int_or_zero('scope.maximum_severity_caps.none')} > 0 THEN 1 ELSE 0 END)",
        '=', 'bool', 'Has assets capped at low or none severity', 'severity'),

    # --- Group E: Policy, Legal, Safe Harbor & Disclosure (19) ---
    'evidence': Filter('p.evidence_level', '=', 'text', 'Match the catalog evidence level', 'policy'),
    'policy_review': Filter('p.policy_review_status', '=', 'text', 'Match the catalog policy review status', 'policy'),
    'safe_harbor': Filter('p.safe_harbor', '=', 'text', 'Match the catalog safe harbor status', 'policy'),
    'has_safe_harbor': Filter(
        "(CASE WHEN p.safe_harbor IN ('full', 'partial', 'stated') THEN 1 ELSE 0 END)",
        '=', 'bool', 'Program states full, partial, or stated safe harbor', 'policy'),
    'full_safe_harbor_only': Filter(
        "(CASE WHEN p.safe_harbor = 'full' THEN 1 ELSE 0 END)",
        '=', 'bool', 'Program explicitly records full safe harbor', 'policy'),
    'disclosure': Filter(record_field('policy.disclosure'), '=', 'text', 'Disclosure policy label', 'policy'),
    'allows_disclosure': Filter(
        f"(CASE WHEN {record_field('policy.disclosure')} IN ('coordinated', 'permitted_under_policy', 'discretionary') THEN 1 ELSE 0 END)",
        '=', 'bool', 'Policy permits coordinated, discretionary, or policy-governed disclosure', 'policy'),
    'exclude_policy_rule': Filter('', 'not_in_list', 'text', 'Exclude programs carrying a policy rule signal (e.g. automated_requests_restricted)', 'policy', 'tag', 'policy_rule'),
    'exclude_policy_topic': Filter('', 'not_in_list', 'text', 'Exclude programs flagging a policy topic to review', 'policy', 'tag', 'policy_topic'),
    'has_policy_rule': Filter(
        "EXISTS (SELECT 1 FROM tag AS t WHERE t.program_id = p.id AND t.facet = 'policy_rule')",
        '=', 'bool', 'At least one policy rule signal is recorded', 'policy'),
    'has_policy_summary': Filter(_has_text('policy.summary'), '=', 'bool', 'Written policy summary is recorded', 'policy'),
    'has_policy_sections': Filter(_has_array('policy.sections'), '=', 'bool', 'Reviewed policy section excerpts are attached', 'policy'),
    'has_rules_url': Filter(
        f"(CASE WHEN {_has_text('policy.rules_url')} = 1 OR {_has_text('policy.rules_directory_url')} = 1 THEN 1 ELSE 0 END)",
        '=', 'bool', 'Dedicated rules or rules directory URL is recorded', 'policy'),
    'has_terms_url': Filter(_has_text('policy.terms_url'), '=', 'bool', 'Dedicated legal terms URL is recorded', 'policy'),
    'has_restriction': Filter(_has_array('policy.restrictions'), '=', 'bool', 'Structured policy restrictions list is present', 'policy'),
    'restriction': Filter('', 'in_list', 'text', 'Match a specific entry in policy.restrictions', 'policy', 'json_array', 'policy.restrictions'),
    'has_scope_restriction': Filter(_has_array('policy.scope_specific_restrictions'), '=', 'bool', 'Scope-specific testing restrictions are present', 'policy'),
    'requires_human_review': Filter(record_field('selection.requires_human_review'), '=', 'bool', 'Record requires human review before testing', 'policy'),
    'has_platform_defaults_url': Filter(_has_text('policy.platform_defaults_url'), '=', 'bool', 'Platform default policy reference URL is recorded', 'policy'),

    # --- Group F: Test Accounts, Triage & Operations (12) ---
    'account': Filter('p.account_mode', '=', 'text', 'Match the catalog account mode', 'operations'),
    'account_documented': Filter(record_field('selection.account_access_documented'), '=', 'bool', 'Documented account access method', 'operations'),
    'triage_active': Filter(record_field('platform_metadata.triage_active'), '=', 'bool', 'Published active triage indicator', 'operations'),
    'min_response_efficiency': Filter(record_field('platform_metadata.response_efficiency_percent'), '>=', 'percent', 'Minimum published response efficiency percentage', 'operations'),
    'max_response_efficiency': Filter(record_field('platform_metadata.response_efficiency_percent'), '<=', 'percent', 'Maximum published response efficiency percentage', 'operations'),
    'max_participants': Filter(record_field('published.participation.count'), '<=', 'integer', 'Maximum published participant count in the selected period', 'operations'),
    'participation_period': Filter(record_field('published.participation.period'), '=', 'text', 'Published measurement period', 'operations'),
    'policy_mentions_accounts': Filter(record_field('test_accounts.policy_mentions_accounts'), '=', 'bool', 'Policy explicitly mentions test accounts', 'operations'),
    'has_account_summary': Filter(_has_text('test_accounts.summary'), '=', 'bool', 'Test account summary text is recorded', 'operations'),
    'has_account_evidence': Filter(_has_text('test_accounts.evidence'), '=', 'bool', 'Test account evidence source is recorded', 'operations'),
    'has_platform_guide_url': Filter(_has_text('test_accounts.platform_guide_url'), '=', 'bool', 'Platform test-account guide URL is recorded', 'operations'),
    'has_end_date': Filter(_has_text('platform_metadata.ends_at'), '=', 'bool', 'Engagement lists an explicit end timestamp', 'operations'),

    # --- Group G: Freshness, Dates & Change History (13) ---
    'listed_after': Filter(
        "CASE WHEN json_extract(p.record, '$.history.initial_baseline') = 0 "
        f"THEN {date_field('history.first_seen')} END",
        '>=', 'date', 'First observed after the initial baseline, on or after this date', 'freshness'),
    'first_seen_after': Filter(date_field('history.first_seen'), '>=', 'date', 'First recorded in catalog (including baseline) on or after date', 'freshness'),
    'initial_baseline': Filter(record_field('history.initial_baseline'), '=', 'bool', 'Record belongs to the initial catalog baseline', 'freshness'),
    'launch_after': Filter(date_field('published.launch_date'), '>=', 'date', 'Owner-reported launch date', 'freshness'),
    'policy_reviewed_after': Filter(date_field('policy.review.checked_at'), '>=', 'date', 'Policy checked on or after this date', 'freshness'),
    'policy_reviewed_before': Filter(date_field('policy.review.checked_at'), '<=', 'date', 'Policy checked on or before this date', 'freshness'),
    'policy_published_after': Filter(date_field('policy.review.published_at'), '>=', 'date', 'Policy published on or after this date', 'freshness'),
    'policy_published_before': Filter(date_field('policy.review.published_at'), '<=', 'date', 'Policy published on or before this date', 'freshness'),
    'scope_checked_after': Filter(date_field('scope.source_checked_at'), '>=', 'date', 'Scope source checked on or after this date', 'freshness'),
    'scope_checked_before': Filter(date_field('scope.source_checked_at'), '<=', 'date', 'Scope source checked on or before this date', 'freshness'),
    'policy_last_seen_after': Filter(date_field('policy.last_seen_by_public_index'), '>=', 'date', 'Policy last seen by public index on or after this date', 'freshness'),
    'max_policy_age_days': Filter(_age_days_expr('policy.review.checked_at'), '<=', 'integer', 'Maximum days since policy review check', 'freshness'),
    'max_scope_age_days': Filter(_age_days_expr('scope.source_checked_at'), '<=', 'integer', 'Maximum days since structured scope check', 'freshness'),

    # --- Group H: Geography, Language, Technology & URLs (8 + 6 TAGS = 14) ---
    'exclude_language': Filter('', 'not_in_list', 'text', 'Exclude programs carrying a policy language tag', 'geography', 'tag', 'language'),
    'exclude_country': Filter('', 'not_in_list', 'text', 'Exclude programs carrying a publisher country hint (ISO code)', 'geography', 'tag', 'publisher_country'),
    'exclude_technology': Filter('', 'not_in_list', 'text', 'Exclude programs carrying a technology tag', 'geography', 'tag', 'technology'),
    'has_country_hint': Filter(_has_array('publisher_country_hints'), '=', 'bool', 'At least one publisher country hint is recorded', 'geography'),
    'has_language': Filter(_has_array('policy.languages'), '=', 'bool', 'At least one policy language is recorded', 'geography'),
    'policy_url_contains': Filter(f"lower(p.policy_url)", 'contains', 'text', 'Policy URL contains text (case-insensitive)', 'geography'),
    'scope_url_contains': Filter(f"lower(p.scope_url)", 'contains', 'text', 'Scope URL contains text (case-insensitive)', 'geography'),
    'url_domain': Filter(_url_host('p.policy_url'), 'contains', 'text', 'Policy URL host contains domain/TLD substring', 'geography'),
}

# Add tag group mapping cleanly for filter_options().
TAG_GROUPS = {
    'scope': 'scope',
    'technology': 'geography',
    'policy_rule': 'policy',
    'policy_topic': 'policy',
    'language': 'geography',
    'publisher_country': 'geography',
}

# Ready-to-use targeting presets for CLI (--preset) and MCP.
PRESETS = {
    'web-bounty-fast': {
        'description': 'Open monetary bug bounties with web scope, active triage, and >=90% response efficiency.',
        'filters': {'status': 'open', 'reward': 'monetary', 'scope': 'web', 'triage_active': True, 'min_response_efficiency': 90},
    },
    'wildcard-friendly': {
        'description': 'Open programs with structured wildcard/domain-pattern scope entries.',
        'filters': {'status': 'open', 'has_wildcard_scope': True, 'reward': 'monetary'},
    },
    'api-critical': {
        'description': 'Open programs with API scope that allow critical severity reports.',
        'filters': {'status': 'open', 'in_scope_api_min': 1, 'allows_critical': True},
    },
    'android-paid': {
        'description': 'Open monetary programs with an in-scope Android app (Play Store, Android, or APK).',
        'filters': {'status': 'open', 'reward': 'monetary', 'has_android_app': True},
    },
    'ios-paid': {
        'description': 'Open monetary programs with an in-scope iOS app (App Store, iOS, TestFlight, or IPA).',
        'filters': {'status': 'open', 'reward': 'monetary', 'has_ios_app': True},
    },
    'automation-allowed': {
        'description': 'Open programs with reviewed policy that do not flag automated_requests_restricted.',
        'filters': {'status': 'open', 'evidence': 'official_policy_available', 'exclude_policy_rule': 'automated_requests_restricted'},
    },
    'safe-harbor-bounty': {
        'description': 'Open monetary bug bounties with full safe harbor and coordinated/permitted disclosure.',
        'filters': {'status': 'open', 'reward': 'monetary', 'full_safe_harbor_only': True, 'allows_disclosure': True},
    },
    'small-scope-starter': {
        'description': 'Open monetary programs with 1-10 in-scope entries and active triage.',
        'filters': {'status': 'open', 'reward': 'monetary', 'min_scope_entries': 1, 'max_scope_entries': 10, 'triage_active': True},
    },
    'high-payout-usd': {
        'description': 'Open USD bug bounties listing a maximum payout of at least $10,000.',
        'filters': {'status': 'open', 'reward': 'monetary', 'reward_currency': 'USD', 'min_bounty': 10000},
    },
    'source-code-review': {
        'description': 'Open programs with in-scope source code repositories.',
        'filters': {'status': 'open', 'in_scope_source_code_min': 1},
    },
}

# Allowed sort keys for catalog.py search and MCP catalog_search.
SORT_FIELDS = {
    'name': 'p.name COLLATE NOCASE',
    'id': 'p.id',
    'max_bounty': 'p.reward_max',
    'min_bounty': record_field('reward.min_amount'),
    'scope_count': record_field('scope.in_scope_count'),
    'out_of_scope_count': record_field('scope.out_of_scope_count'),
    'response_efficiency': record_field('platform_metadata.response_efficiency_percent'),
    'policy_published': date_field('policy.review.published_at'),
    'policy_reviewed': date_field('policy.review.checked_at'),
    'scope_checked': date_field('scope.source_checked_at'),
    'first_seen': date_field('history.first_seen'),
}

# Safe operators allowed in composable `where` predicates: {field, op, value}.
WHERE_OPERATORS = {
    '=', '!=', '>=', '<=', 'in', 'not_in', 'contains', 'not_contains',
    'prefix', 'exists', 'missing', 'any_of', 'all_of', 'none_of',
}

# Expressions exported for static explorer index (avoiding redundant heavy expressions).
EXPLORER_EXCLUDED_FILTERS = {'has_alias'}


def _normalize_text(value, kind='text'):
    if not isinstance(value, str) or not value.strip() or len(value) > 200:
        raise ValueError('Expected text up to 200 characters')
    value = value.strip()
    if kind == 'date':
        if len(value) != 10 or date.fromisoformat(value).isoformat() != value:
            raise ValueError('Expected YYYY-MM-DD')
    elif kind == 'currency':
        if len(value) != 3 or not value.isascii() or not value.isalpha():
            raise ValueError('Expected a three-letter currency code')
        value = value.upper()
    return value


def filter_value(value, kind):
    if kind == 'bool':
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.lower() in {'true', 'false'}:
            return value.lower() == 'true'
        raise ValueError('Expected true or false')
    if kind in {'integer', 'percent'}:
        if type(value) is int or (isinstance(value, str) and value.isascii() and value.isdecimal()):
            number = int(value)
            limit = 100 if kind == 'percent' else 2**63 - 1
            if 0 <= number <= limit:
                return number
        raise ValueError(f'Expected an integer from 0 to {100 if kind == "percent" else 2**63 - 1}')
    return _normalize_text(value, kind)


def _escape_like(text):
    return text.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')


def filter_options(group=None, query=None, offset=0, limit=None):
    options = {
        key: {
            'type': spec.kind,
            'operator': spec.operator,
            'group': spec.group,
            'description': spec.help,
        }
        for key, spec in FILTERS.items()
    }
    options.update({
        key: {
            'type': 'text',
            'operator': 'in_list',
            'group': TAG_GROUPS.get(key, 'general'),
            'description': f'Catalog {key.replace("_", " ")} tag (exact match)',
        }
        for key in TAGS
    })
    if group is not None:
        if group not in GROUPS:
            raise ValueError(f'Unknown filter group {group!r}')
        options = {k: v for k, v in options.items() if v['group'] == group}
    if query:
        term = query.strip().lower()
        options = {
            k: v for k, v in options.items()
            if term in k.lower() or term in v['description'].lower() or term in v['group'].lower()
        }
    if limit is not None:
        items = list(options.items())[offset:offset + limit]
        return dict(items)
    if offset:
        return dict(list(options.items())[offset:])
    return options


def filter_groups():
    all_opts = filter_options()
    result = {}
    for key, label in GROUPS.items():
        keys = [name for name, spec in all_opts.items() if spec['group'] == key]
        result[key] = {'description': label, 'count': len(keys), 'filters': keys}
    return result


def list_presets():
    return {name: {'description': spec['description'], 'filters': dict(spec['filters'])}
            for name, spec in PRESETS.items()}


def expand_preset(preset_name, overrides=None):
    if preset_name not in PRESETS:
        raise ValueError(f'Unknown preset {preset_name!r}. Valid presets: {", ".join(sorted(PRESETS))}')
    combined = dict(PRESETS[preset_name]['filters'])
    if overrides:
        combined.update(overrides)
    return combined


def _compile_list_match(key, spec, value, negate=False):
    if key in TAGS:
        param_value = value.upper() if key == 'publisher_country' else value
        return _safe_expr_tag_exists(key, negate), [key, param_value]
    if spec.source_kind == 'tag':
        param_value = value.upper() if spec.source_key == 'publisher_country' else value
        return _safe_expr_tag_exists(spec.source_key, negate), [spec.source_key, param_value]
    if spec.source_kind == 'json_array':
        return _json_array_exists(spec.source_key, negate), [value]
    if spec.source_kind == 'json_keys':
        return _json_keys_exists(spec.source_key, negate), [value]
    raise ValueError(f'Filter {key!r} does not support list matching')


def _compile_single_filter(key, value):
    spec = FILTERS.get(key)
    if spec is None and key not in TAGS:
        raise ValueError(f'Unknown catalog filter {key!r}')
    if key in TAGS:
        cleaned = filter_value(value, 'text')
        return _compile_list_match(key, None, cleaned, negate=False)
    if spec.operator == 'in_list':
        cleaned = filter_value(value, spec.kind)
        return _compile_list_match(key, spec, cleaned, negate=False)
    if spec.operator == 'not_in_list':
        cleaned = filter_value(value, spec.kind)
        return _compile_list_match(key, spec, cleaned, negate=True)
    cleaned = filter_value(value, spec.kind)
    if spec.operator == 'contains':
        return f'instr({spec.expression}, lower(?)) > 0', [cleaned.lower()]
    if spec.operator == 'prefix':
        return f"{spec.expression} LIKE ? ESCAPE '\\'", [_escape_like(cleaned.lower()) + '%']
    if spec.operator == '!=':
        return f'({spec.expression} IS NOT NULL AND {spec.expression} != ?)', [cleaned]
    return f'{spec.expression} {spec.operator} ?', [cleaned]


def _value_as_list(value, kind):
    if isinstance(value, (list, tuple)):
        if not value or len(value) > 50:
            raise ValueError('Expected a list of 1 to 50 values')
        return [filter_value(item, kind) for item in value]
    if isinstance(value, str):
        parts = [part.strip() for part in value.split(',') if part.strip()]
        if not parts or len(parts) > 50:
            raise ValueError('Expected 1 to 50 comma-separated values')
        return [filter_value(part, kind) for part in parts]
    raise ValueError('Expected a list or comma-separated string')


def parse_where_clause(text):
    """Parse CLI `--where key=op:value` or `--where key:exists` syntax."""
    if not isinstance(text, str) or ':' not in text and '=' not in text:
        raise ValueError(f'Invalid --where clause {text!r}. Use key=op:value (e.g. platform=in:hackerone,bugcrowd).')
    match = re.fullmatch(r'([a-z][a-z0-9_]*)(?:=([a-z_!=<>]+):(.*)|:(exists|missing))', text.strip())
    if not match:
        raise ValueError(f'Invalid --where clause {text!r}. Use key=op:value or key:exists/key:missing.')
    field_name, op, raw_value, presence_op = match.groups()
    if presence_op:
        return {'field': field_name, 'op': presence_op}
    return {'field': field_name, 'op': op, 'value': raw_value}


def compile_where(clauses):
    """Compile validated composable predicates into parameterized SQL."""
    conditions = []
    params = []
    for clause in clauses:
        if not isinstance(clause, dict):
            raise ValueError('Each where predicate must be an object with field and op.')
        key = clause.get('field')
        op = clause.get('op')
        if not isinstance(key, str) or (key not in FILTERS and key not in TAGS):
            raise ValueError(f'Unknown filter field {key!r} in where predicate.')
        if op not in WHERE_OPERATORS:
            raise ValueError(f'Unsupported operator {op!r}. Allowed: {", ".join(sorted(WHERE_OPERATORS))}')
        spec = FILTERS.get(key)
        is_list_field = key in TAGS or (spec is not None and spec.source_kind != 'expr')
        expr = spec.expression if spec is not None else ''
        kind = spec.kind if spec is not None else 'text'

        if op in {'exists', 'missing'}:
            if is_list_field:
                if key in TAGS:
                    cond = "EXISTS (SELECT 1 FROM tag AS t WHERE t.program_id = p.id AND t.facet = ?)"
                    conditions.append(cond if op == 'exists' else f'NOT {cond}')
                    params.append(key)
                elif spec.source_kind == 'tag':
                    cond = "EXISTS (SELECT 1 FROM tag AS t WHERE t.program_id = p.id AND t.facet = ?)"
                    conditions.append(cond if op == 'exists' else f'NOT {cond}')
                    params.append(spec.source_key)
                elif spec.source_kind == 'json_array':
                    conditions.append(f"{_has_array(spec.source_key)} = ?")
                    params.append(1 if op == 'exists' else 0)
                else:
                    conditions.append(f"{_has_object(spec.source_key)} = ?")
                    params.append(1 if op == 'exists' else 0)
            else:
                conditions.append(f'({expr} IS {"NOT NULL" if op == "exists" else "NULL"})')
            continue

        if 'value' not in clause:
            raise ValueError(f'Predicate for {key!r} with operator {op!r} requires a value.')
        raw = clause['value']

        if op in {'any_of', 'all_of', 'none_of'}:
            if not is_list_field:
                raise ValueError(f'Operator {op!r} only applies to list/tag fields, not {key!r}.')
            values = _value_as_list(raw, 'text')
            sub_clauses = []
            for item in values:
                sql, sub_params = _compile_list_match(key, spec, item, negate=(op == 'none_of'))
                sub_clauses.append(sql)
                params.extend(sub_params)
            joiner = ' OR ' if op == 'any_of' else ' AND '
            conditions.append(f'({joiner.join(sub_clauses)})')
        elif op in {'in', 'not_in'}:
            if is_list_field:
                values = _value_as_list(raw, 'text')
                sub_clauses = []
                for item in values:
                    sql, sub_params = _compile_list_match(key, spec, item, negate=(op == 'not_in'))
                    sub_clauses.append(sql)
                    params.extend(sub_params)
                joiner = ' OR ' if op == 'in' else ' AND '
                conditions.append(f'({joiner.join(sub_clauses)})')
            else:
                values = _value_as_list(raw, kind)
                placeholders = ', '.join('?' for _ in values)
                if op == 'in':
                    conditions.append(f'{expr} IN ({placeholders})')
                else:
                    conditions.append(f'({expr} IS NOT NULL AND {expr} NOT IN ({placeholders}))')
                params.extend(values)
        elif op in {'contains', 'not_contains', 'prefix'}:
            if is_list_field:
                raise ValueError(f'Operator {op!r} requires a scalar text field, not {key!r}.')
            cleaned = filter_value(raw, 'text').lower()
            if op == 'prefix':
                conditions.append(f"lower({expr}) LIKE ? ESCAPE '\\'")
                params.append(_escape_like(cleaned) + '%')
            elif op == 'contains':
                conditions.append(f'instr(lower({expr}), ?) > 0')
                params.append(cleaned)
            else:
                conditions.append(f'({expr} IS NOT NULL AND instr(lower({expr}), ?) = 0)')
                params.append(cleaned)
        else:
            if is_list_field:
                if op not in {'=', '!='}:
                    raise ValueError(f'Operator {op!r} is not valid for list/tag field {key!r}.')
                cleaned = filter_value(raw, 'text')
                sql, sub_params = _compile_list_match(key, spec, cleaned, negate=(op == '!='))
                conditions.append(sql)
                params.extend(sub_params)
            else:
                cleaned = filter_value(raw, kind)
                if op == '!=':
                    conditions.append(f'({expr} IS NOT NULL AND {expr} != ?)')
                else:
                    conditions.append(f'{expr} {op} ?')
                params.append(cleaned)
    return conditions, params


def filter_query(filters, where=None):
    conditions = []
    params = []
    for key, value in filters.items():
        sql, sub_params = _compile_single_filter(key, value)
        conditions.append(sql)
        params.extend(sub_params)
    if where:
        w_conds, w_params = compile_where(where)
        conditions.extend(w_conds)
        params.extend(w_params)
    if 'max_participants' in filters and 'participation_period' not in filters:
        raise ValueError('A max_participants filter requires participation_period.')
    if ({'min_bounty', 'max_bounty', 'min_bounty_floor', 'max_bounty_floor'} & filters.keys()
            and 'reward_currency' not in filters):
        conditions.append('p.reward_currency = ?')
        params.append('USD')
    return conditions, params


def facet_sql(facet):
    """Return a SQL query yielding (value, count) for aggregate planning without exposing records."""
    if facet in FACETS:
        col = f'p.{FACETS[facet]}'
        return f'SELECT COALESCE({col}, \'unknown\'), count(*) FROM program AS p WHERE {{where}} GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT ?', []
    if facet in TAGS:
        return (
            'SELECT t.value, count(DISTINCT p.id) FROM program AS p '
            'JOIN tag AS t ON t.program_id = p.id AND t.facet = ? '
            'WHERE {where} GROUP BY t.value ORDER BY 2 DESC, 1 LIMIT ?',
            [facet],
        )
    spec = FILTERS.get(facet)
    if spec is None:
        raise ValueError(f'Unknown facet {facet!r}.')
    if spec.source_kind == 'json_array':
        return (
            f"SELECT CAST(je.value AS TEXT), count(DISTINCT p.id) FROM program AS p, "
            f"json_each(p.record, '$.{spec.source_key}') AS je "
            f"WHERE {{where}} GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT ?",
            [],
        )
    if spec.source_kind == 'json_keys':
        return (
            f"SELECT je.key, count(DISTINCT p.id) FROM program AS p, "
            f"json_each(p.record, '$.{spec.source_key}') AS je "
            f"WHERE je.value > 0 AND {{where}} GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT ?",
            [],
        )
    return (
        f'SELECT COALESCE(CAST({spec.expression} AS TEXT), \'unknown\'), count(*) '
        f'FROM program AS p WHERE {{where}} GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT ?',
        [],
    )
