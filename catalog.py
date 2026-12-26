#!/usr/bin/env python3
"""Build and query the public bug bounty program catalog."""

import argparse
from contextlib import closing, contextmanager
import csv
import gzip
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory

from catalog_filters import (  # noqa: F401 - re-exported for callers
    FACETS,
    FILTERS,
    GROUPS,
    PRESETS,
    SORT_FIELDS,
    TAGS,
    Filter,
    date_field,
    expand_preset,
    facet_sql,
    filter_groups,
    filter_options,
    filter_query,
    filter_value,
    list_presets,
    parse_where_clause,
    record_field,
)
from catalog_review import (apply_evidence, compare_snapshots, coverage, domain_counts, metadata,
                            records as read_records, snapshot_order)

DEFAULT_DATABASE = Path(__file__).resolve().parent / 'data' / 'catalog.sqlite3.gz'
DEFAULT_FIELDS = (
    'id', 'name', 'platform', 'program_type', 'status', 'reward_type',
    'reward_currency', 'reward_max', 'evidence_level', 'account_mode',
    'safe_harbor', 'policy_url', 'scope_url',
)
EXTRA_FIELDS = {
    'policy_review_status': 'p.policy_review_status',
    'industry': record_field('industry'),
    'reporting_channel': record_field('reporting.channel'),
    'service_level': record_field('platform_metadata.service_level'),
    'reward_min': record_field('reward.min_amount'),
    'in_scope_count': record_field('scope.in_scope_count'),
    'out_of_scope_count': record_field('scope.out_of_scope_count'),
    'wildcard_scope': f"COALESCE({record_field('scope.in_scope_by_category.domain_pattern')}, 0)",
    'allows_critical': f"CASE WHEN COALESCE({record_field('scope.maximum_severity_caps.critical')}, 0) > 0 THEN 1 ELSE 0 END",
    'disclosure': record_field('policy.disclosure'),
    'response_efficiency': record_field('platform_metadata.response_efficiency_percent'),
    'triage_active': record_field('platform_metadata.triage_active'),
    'policy_published_at': date_field('policy.review.published_at'),
    'policy_reviewed_at': date_field('policy.review.checked_at'),
    'scope_checked_at': date_field('scope.source_checked_at'),
    'first_seen': date_field('history.first_seen'),
}
ALL_SELECT_FIELDS = {
    **{name: f'p.{name}' for name in DEFAULT_FIELDS},
    **EXTRA_FIELDS,
}

SCHEMA = """
CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE program (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    platform TEXT NOT NULL,
    program_type TEXT NOT NULL,
    status TEXT NOT NULL,
    reward_type TEXT NOT NULL,
    reward_currency TEXT,
    reward_max INTEGER,
    evidence_level TEXT NOT NULL,
    policy_review_status TEXT NOT NULL,
    account_mode TEXT NOT NULL,
    safe_harbor TEXT,
    policy_url TEXT NOT NULL,
    scope_url TEXT NOT NULL,
    record TEXT NOT NULL
);
CREATE INDEX program_filter ON program (platform, reward_type, status);
CREATE INDEX program_reward ON program (reward_currency, reward_max);
CREATE INDEX program_name ON program (name COLLATE NOCASE, id);
CREATE INDEX program_evidence ON program (evidence_level, policy_review_status, safe_harbor);
CREATE TABLE tag (
    facet TEXT NOT NULL,
    value TEXT NOT NULL,
    program_id TEXT NOT NULL REFERENCES program(id),
    PRIMARY KEY (facet, value, program_id)
) WITHOUT ROWID;
"""


def cache_dir(override=None):
    if override is not None:
        return Path(override)
    env = os.environ.get('SCOPEFOLD_CACHE_DIR')
    if env:
        return Path(env)
    xdg = os.environ.get('XDG_CACHE_HOME')
    if xdg:
        return Path(xdg) / 'scopefold'
    return Path.home() / '.cache' / 'scopefold'


def _sqlite_cache_kb():
    raw = os.environ.get('SCOPEFOLD_SQLITE_CACHE_KB', '2000')
    try:
        value = int(raw)
        if 256 <= value <= 65536:
            return value
    except ValueError:
        pass
    return 2000


def apply_low_memory_pragmas(conn):
    """Bound SQLite RAM usage so queries stay comfortable on 512 MB devices."""
    cache_kb = _sqlite_cache_kb()
    conn.execute('PRAGMA query_only = ON')
    conn.execute(f'PRAGMA cache_size = -{cache_kb}')
    conn.execute('PRAGMA mmap_size = 0')
    conn.execute('PRAGMA temp_store = FILE')


def _file_digest(path):
    digest = sha256()
    with path.open('rb') as stream:
        while chunk := stream.read(65536):
            digest.update(chunk)
    return digest.hexdigest()


def _cached_unpacked_path(gz_path, cache_root=None):
    """Decompress a .gz snapshot once into a single SHA-256 keyed cache file."""
    target_dir = cache_dir(cache_root)
    digest = _file_digest(gz_path)
    target = target_dir / f'unpacked-{digest[:16]}.sqlite3'
    if target.is_file() and target.stat().st_size > 0:
        return target
    target_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(dir=target_dir, prefix='unpacked-', suffix='.tmp', delete=False) as dest:
            temporary = Path(dest.name)
            with gzip.open(gz_path, 'rb') as raw:
                shutil.copyfileobj(raw, dest, length=65536)
        temporary.replace(target)
        # Keep only one unpacked database in cache to save flash/tmpfs space.
        for old in target_dir.glob('unpacked-*.sqlite3'):
            if old != target:
                old.unlink(missing_ok=True)
        return target
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def field(record, path):
    for part in path:
        record = (record or {}).get(part)
    return record


def build(source, output, previous=None, evidence=None):
    catalog = json.loads(source.read_text(encoding='utf-8'))
    records = catalog.pop('programs')
    if len(records) != catalog['program_count']:
        raise ValueError('Program count does not match the input records.')
    if evidence is not None:
        apply_evidence(records, json.loads(evidence.read_text(encoding='utf-8')))
    when = catalog.get('updated_at') or catalog.get('captured_at')
    old_records = []
    previous_at = None
    history = []
    if previous is not None:
        with open_catalog(previous) as conn:
            old_metadata = metadata(conn)
            old_records = list(read_records(conn))
        previous_at = old_metadata.get('updated_at') or old_metadata.get('captured_at')
        if not when or not previous_at:
            raise ValueError('Both snapshots need a capture timestamp.')
        snapshot_order(when, previous_at)
        history = old_metadata.get('change_history', [])
    events = compare_snapshots(records, old_records, when, previous_at)
    catalog['change_history'] = events + history
    catalog['previous_snapshot_at'] = previous_at
    catalog['source_coverage'] = coverage(records, catalog.get('sources', {}))
    for record in records:
        scope = record['scope']
        scope['unique_domains'], scope['wildcard_entries'] = domain_counts(scope)
        if not record.get('published', {}).get('participation', {}).get('period'):
            record.get('published', {}).pop('participation', None)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as work:
        database = Path(work) / 'catalog.sqlite3'
        packed = Path(work) / 'catalog.sqlite3.gz'
        with closing(sqlite3.connect(database)) as conn:
            conn.execute('PRAGMA foreign_keys = ON')
            conn.executescript(SCHEMA)
            with conn:
                conn.executemany('INSERT INTO metadata VALUES (?, ?)',
                                 ((key, compact(value)) for key, value in catalog.items()))
                for record in records:
                    reward = record['reward']
                    policy = record['policy']
                    conn.execute('INSERT INTO program VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)', (
                        record['id'], record['name'], record['platform'], record['program_type'],
                        record['status'], reward['type'], reward['currency'], reward['max_amount'],
                        record['selection']['evidence_level'], policy['review']['status'],
                        record['test_accounts']['mode'], policy['safe_harbor'],
                        policy['url'], record['scope']['url'], compact(record),
                    ))
                    conn.executemany('INSERT INTO tag VALUES (?, ?, ?)', (
                        (facet, value, record['id'])
                        for facet, path in TAGS.items()
                        for value in sorted(set(field(record, path) or ()))
                    ))
            if conn.execute('PRAGMA integrity_check').fetchone() != ('ok',):
                raise ValueError('SQLite catalog failed its integrity check.')
            conn.execute('VACUUM')
        with database.open('rb') as raw, packed.open('wb') as dest:
            with gzip.GzipFile(filename='', mode='wb', fileobj=dest, mtime=0) as compressed:
                shutil.copyfileobj(raw, compressed, length=65536)
        packed.replace(output)
    print(compact({'programs': len(records), 'compressed_bytes': output.stat().st_size,
                   'file': str(output)}))


@contextmanager
def open_catalog(path, cache_root=None, use_cache=True):
    path = Path(path)
    if path.suffix == '.gz':
        if use_cache:
            try:
                cached = _cached_unpacked_path(path, cache_root)
            except OSError:
                cached = None
            if cached is not None:
                with open_catalog(cached, use_cache=False) as conn:
                    yield conn
                return
        with TemporaryDirectory() as temp:
            unpacked = Path(temp) / 'catalog.sqlite3'
            with gzip.open(path, 'rb') as raw, unpacked.open('wb') as dest:
                shutil.copyfileobj(raw, dest, length=65536)
            with open_catalog(unpacked, use_cache=False) as conn:
                yield conn
        return
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        apply_low_memory_pragmas(conn)
        yield conn


def _name_or_alias_clause(text):
    return (
        '(instr(lower(p.name), lower(?)) > 0 '
        'OR instr(lower(p.id), lower(?)) > 0 '
        "OR EXISTS (SELECT 1 FROM json_each(p.record, '$.history.aliases') AS a "
        'WHERE instr(lower(a.value), lower(?)) > 0))',
        [text, text, text],
    )


def count_matches(conn, filters, where=None):
    conditions, params = filter_query(filters, where=where)
    where_sql = ' AND '.join(conditions) if conditions else '1'
    return conn.execute(f'SELECT count(*) FROM program AS p WHERE {where_sql}', params).fetchone()[0]


def facet_counts(conn, facet, filters=None, where=None, limit=20):
    if not 1 <= limit <= 100:
        raise ValueError('Facet limit must be between 1 and 100.')
    sql_template, facet_params = facet_sql(facet)
    conditions, params = filter_query(filters or {}, where=where)
    where_sql = ' AND '.join(conditions) if conditions else '1'
    rows = conn.execute(
        sql_template.format(where=where_sql),
        [*facet_params, *params, limit],
    ).fetchall()
    return [{'value': row[0], 'count': row[1]} for row in rows]


def _resolve_fields(fields):
    if not fields:
        return list(DEFAULT_FIELDS)
    selected = []
    for name in fields:
        key = name.strip()
        if not key:
            continue
        if key not in ALL_SELECT_FIELDS:
            raise ValueError(f'Unknown output field {key!r}. Allowed: {", ".join(sorted(ALL_SELECT_FIELDS))}')
        if key not in selected:
            selected.append(key)
    if not selected:
        raise ValueError('Select at least one output field.')
    return selected


def search_records(conn, filters=None, where=None, query_text=None, sort='name', desc=False,
                   limit=20, offset=0, fields=None):
    if sort not in SORT_FIELDS:
        raise ValueError(f'Unknown sort field {sort!r}. Allowed: {", ".join(sorted(SORT_FIELDS))}')
    if not 1 <= limit <= 100:
        raise ValueError('Choose a limit between 1 and 100.')
    if offset < 0:
        raise ValueError('Choose a non-negative offset.')
    selected_fields = _resolve_fields(fields)
    conditions, params = filter_query(filters or {}, where=where)
    if query_text:
        name_sql, name_params = _name_or_alias_clause(query_text)
        conditions.append(name_sql)
        params.extend(name_params)
    where_sql = ' AND '.join(conditions) if conditions else '1'
    total = conn.execute(f'SELECT count(*) FROM program AS p WHERE {where_sql}', params).fetchone()[0]
    select_expr = ', '.join(f'{ALL_SELECT_FIELDS[name]} AS "{name}"' for name in selected_fields)
    order_dir = 'DESC' if desc else 'ASC'
    order_expr = SORT_FIELDS[sort]
    rows = conn.execute(
        f'SELECT {select_expr} FROM program AS p WHERE {where_sql} '
        f'ORDER BY {order_expr} IS NULL, {order_expr} {order_dir}, p.id LIMIT ? OFFSET ?',
        [*params, limit, offset],
    )
    next_offset = offset + limit
    return {
        'total': total,
        'next_offset': next_offset if next_offset < total else None,
        'programs': [dict(row) for row in rows],
    }


def search(conn, options):
    filters = {key: getattr(options, key, None) for key in (*FILTERS, *TAGS)}
    filters = {key: value for key, value in filters.items() if value is not None}
    preset = getattr(options, 'preset', None)
    if preset:
        filters = expand_preset(preset, filters)
    if ({'min_bounty', 'max_bounty', 'min_bounty_floor', 'max_bounty_floor'} & filters.keys()
            and 'reward_currency' not in filters):
        filters['reward_currency'] = getattr(options, 'currency', 'USD')
    raw_where = getattr(options, 'where', None) or []
    where = [parse_where_clause(item) for item in raw_where]
    raw_fields = getattr(options, 'fields', None)
    fields = raw_fields.split(',') if isinstance(raw_fields, str) and raw_fields.strip() else None
    return search_records(
        conn,
        filters=filters,
        where=where,
        query_text=getattr(options, 'name', None),
        sort=getattr(options, 'sort', 'name'),
        desc=bool(getattr(options, 'desc', False)),
        limit=options.limit,
        offset=options.offset,
        fields=fields,
    )


def format_output(result, fmt):
    if fmt == 'json':
        return json.dumps(result, ensure_ascii=False, indent=2)
    programs = result.get('programs', [])
    if fmt == 'jsonl':
        return '\n'.join(compact(row) for row in programs)
    if fmt == 'ids':
        return '\n'.join(str(row.get('id', '')) for row in programs)
    if fmt == 'urls':
        return '\n'.join(str(row.get('policy_url') or row.get('scope_url') or '') for row in programs)
    if fmt == 'csv':
        if not programs:
            return ''
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=list(programs[0].keys()))
        writer.writeheader()
        writer.writerows(programs)
        return buffer.getvalue().rstrip('\r\n')
    if fmt == 'table':
        if not programs:
            return 'No matching programs.'
        cols = list(programs[0].keys())
        widths = {col: max(len(col), *(len(str(row.get(col) if row.get(col) is not None else '')) for row in programs))
                  for col in cols}
        widths = {col: min(w, 42) for col, w in widths.items()}
        header = '  '.join(col.ljust(widths[col]) for col in cols)
        lines = [header, '  '.join('-' * widths[col] for col in cols)]
        for row in programs:
            lines.append('  '.join(
                (str(row.get(col) if row.get(col) is not None else ''))[:widths[col]].ljust(widths[col])
                for col in cols
            ))
        lines.append(f"\nShowing {len(programs)} of {result['total']:,}"
                     + (f" (next_offset={result['next_offset']})" if result.get('next_offset') is not None else ''))
        return '\n'.join(lines)
    raise ValueError(f'Unsupported format {fmt!r}')


def bounded(value):
    number = int(value)
    if not 1 <= number <= 100:
        raise argparse.ArgumentTypeError('Choose a limit between 1 and 100.')
    return number


def nonnegative(value):
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError('Choose a non-negative integer.')
    return number


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', type=Path, default=DEFAULT_DATABASE,
                        help='Path to the compressed or unpacked catalog')
    parser.add_argument('--cache-dir', type=Path, default=None,
                        help='Override cache directory for unpacked SQLite snapshot')
    commands = parser.add_subparsers(dest='command', required=True)
    importer = commands.add_parser('build', help='Import an existing program JSON snapshot')
    importer.add_argument('source', type=Path)
    importer.add_argument('--evidence', type=Path, help='Optional reviewed evidence keyed by program ID')
    importer.add_argument('--previous', type=Path, help='Earlier SQLite snapshot for history and identity continuity')
    doctor = commands.add_parser('doctor', help='Check the local catalog and the MCP stdio connection')
    doctor.add_argument('--catalog-only', action='store_true', help='Check SQLite and a sample query')
    doctor.add_argument('--bugcrowd', action='store_true', help='Also verify the optional Bugcrowd connection')
    bugcrowd = commands.add_parser('bugcrowd', help='Manage the optional Bugcrowd connection')
    bugcrowd.add_argument('action', choices=('setup', 'check', 'forget'))
    bugcrowd.add_argument('--submissions', action='store_true', help='Use the separate read-only submissions token')
    commands.add_parser('stats', help='Show snapshot dates, counts and coverage')
    commands.add_parser('sources', help='Show source URLs and provenance')
    commands.add_parser('presets', help='List built-in targeting filter presets')
    flist = commands.add_parser('filters', help='Show the available catalog filters')
    flist.add_argument('--group', choices=sorted(GROUPS), help='Show only filters in one group')
    flist.add_argument('--query', help='Search filter keys and descriptions')
    flist.add_argument('--groups', action='store_true', help='Show filter group summaries')
    show = commands.add_parser('show', help='Read the full catalog record by ID')
    show.add_argument('id')
    facets = commands.add_parser('facets', help='Count distinct values for a facet or filter field')
    facets.add_argument('facet')
    facets.add_argument('--limit', type=bounded, default=20)
    facets.add_argument('--preset', choices=sorted(PRESETS))
    facets.add_argument('--where', action='append', default=[], help='Composable predicate (key=op:value)')
    search_cmd = commands.add_parser('search', help='Return a page of matching program summaries')
    for key, spec in filter_options().items():
        search_cmd.add_argument('--' + key.replace('_', '-'), help=spec['description'])
    search_cmd.add_argument('--preset', choices=sorted(PRESETS), help='Apply a named targeting preset')
    search_cmd.add_argument('--where', action='append', default=[],
                            help='Composable predicate: key=op:value or key:exists/key:missing (repeatable)')
    search_cmd.add_argument('--name', help='Match program name, catalog ID, or alias substring')
    search_cmd.add_argument('--currency', default='USD', help='Payout threshold currency (default: USD)')
    search_cmd.add_argument('--sort', choices=sorted(SORT_FIELDS), default='name')
    search_cmd.add_argument('--desc', action='store_true', help='Sort descending')
    search_cmd.add_argument('--fields', help='Comma-separated output fields')
    search_cmd.add_argument('--format', choices=('json', 'jsonl', 'table', 'csv', 'ids', 'urls'), default='json')
    search_cmd.add_argument('--limit', type=bounded, default=20)
    search_cmd.add_argument('--offset', type=nonnegative, default=0)
    args = parser.parse_args()

    try:
        if args.command == 'filters':
            payload = filter_groups() if args.groups else filter_options(group=args.group, query=args.query)
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return
        if args.command == 'presets':
            print(json.dumps(list_presets(), ensure_ascii=False, indent=2))
            return
        if args.command == 'build':
            build(args.source, args.database, args.previous, args.evidence)
            return
        if args.command == 'bugcrowd':
            from bugcrowd_api import ENV, SUBMISSIONS_ENV, forget_token, setup, verify_connection
            if args.action == 'setup':
                setup(submissions=args.submissions)
            elif args.action == 'check':
                verify_connection(submissions=args.submissions)
                print('Bugcrowd submissions connection verified.' if args.submissions else 'Bugcrowd connection verified.')
            else:
                forget_token(submissions=args.submissions)
                env = SUBMISSIONS_ENV if args.submissions else ENV
                print(f'Saved Bugcrowd token removed. Clear {env} if you supplied it separately.')
            return
        if args.command == 'doctor':
            from scripts.check_mcp import doctor
            doctor(args.database, args.catalog_only)
            if args.bugcrowd:
                from bugcrowd_api import verify_connection
                verify_connection()
                print('Bugcrowd connection verified.')
            return
        with open_catalog(args.database, cache_root=args.cache_dir) as conn:
            if args.command == 'search':
                result = search(conn, args)
                rendered = format_output(result, args.format)
                if rendered:
                    print(rendered)
                return
            if args.command == 'facets':
                preset_filters = expand_preset(args.preset) if args.preset else {}
                where = [parse_where_clause(item) for item in args.where]
                result = {'facet': args.facet, 'values': facet_counts(conn, args.facet, preset_filters, where, args.limit)}
            elif args.command == 'show':
                row = conn.execute('SELECT record FROM program WHERE id = ?', (args.id,)).fetchone()
                if row is None:
                    parser.exit(1, f'Unknown program ID: {args.id}\n')
                result = json.loads(row['record'])
            elif args.command == 'sources':
                result = json.loads(conn.execute("SELECT value FROM metadata WHERE key = 'sources'").fetchone()[0])
            else:
                result = {
                    row['key']: json.loads(row['value'])
                    for row in conn.execute(
                        """SELECT key, value FROM metadata WHERE key IN
                           ('schema_version', 'captured_at', 'updated_at', 'program_count', 'upgrade_coverage', 'facet_counts',
                            'previous_snapshot_at', 'source_coverage')"""
                    )
                }
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()
