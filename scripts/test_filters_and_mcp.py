"""Tests for the 120+ declarative catalog filters, low-RAM cache, and stdlib MCP server."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import catalog
import catalog_filters
import catalog_mcp
from scripts.check_mcp import BASE_TOOLS, SEARCH_TOOLS, StdioClient, payload


class FilterAndCacheTests(unittest.TestCase):
    def test_has_at_least_100_unique_filters_and_groups(self):
        options = catalog_filters.filter_options()
        self.assertGreaterEqual(len(options), 120)
        groups = catalog_filters.filter_groups()
        self.assertEqual(len(groups), 8)
        self.assertEqual(sum(g['count'] for g in groups.values()), len(options))

    def test_every_filter_executes_against_bundled_snapshot(self):
        samples = {
            'bool': True,
            'integer': 1,
            'percent': 50,
            'date': '2026-01-01',
            'currency': 'USD',
            'text': 'web',
        }
        with catalog.open_catalog(catalog.DEFAULT_DATABASE) as conn:
            for key, spec in catalog_filters.filter_options().items():
                if key == 'max_participants':
                    value = {'max_participants': 100, 'participation_period': 'calendar-2026'}
                else:
                    value = {key: samples[spec['type']]}
                total = catalog.count_matches(conn, value)
                self.assertIsInstance(total, int)
                self.assertGreaterEqual(total, 0)

    def test_expected_live_counts_on_bundled_snapshot(self):
        with catalog.open_catalog(catalog.DEFAULT_DATABASE) as conn:
            self.assertEqual(catalog.count_matches(conn, {}), 3886)
            self.assertEqual(catalog.count_matches(conn, {'platform': 'bugcrowd'}), 519)
            self.assertEqual(catalog.count_matches(conn, {'has_wildcard_scope': True}), 218)
            self.assertEqual(catalog.count_matches(conn, {'allows_critical': True}), 428)
            self.assertGreater(catalog.count_matches(conn, {'has_android_app': True}), 150)
            self.assertGreater(catalog.count_matches(conn, {'has_ios_app': True}), 150)
            self.assertGreater(catalog.count_matches(conn, {'service_level': 'Platform'}), 400)
            self.assertGreater(catalog.count_matches(conn, {'policy_last_seen_after': '2026-01-01'}), 1000)

    def test_negation_where_and_presets(self):
        with catalog.open_catalog(catalog.DEFAULT_DATABASE) as conn:
            all_h1 = catalog.count_matches(conn, {'platform': 'hackerone'})
            no_h1 = catalog.count_matches(conn, {'exclude_platform': 'hackerone'})
            self.assertEqual(all_h1 + no_h1, 3886)

            restricted = catalog.count_matches(conn, {'policy_rule': 'automated_requests_restricted'})
            not_restricted = catalog.count_matches(conn, {'exclude_policy_rule': 'automated_requests_restricted'})
            self.assertEqual(restricted + not_restricted, 3886)

            multi = catalog.count_matches(conn, {}, where=[
                catalog_filters.parse_where_clause('platform=in:hackerone,bugcrowd'),
                catalog_filters.parse_where_clause('policy_published_after:exists'),
            ])
            self.assertGreater(multi, 0)

            for preset_name in catalog_filters.PRESETS:
                count = catalog.count_matches(conn, catalog_filters.expand_preset(preset_name))
                self.assertGreaterEqual(count, 0, preset_name)

    def test_sql_injection_and_invalid_inputs_rejected(self):
        with catalog.open_catalog(catalog.DEFAULT_DATABASE) as conn:
            with self.assertRaises(ValueError):
                catalog.count_matches(conn, {'unknown_field': 'x'})
            with self.assertRaises(ValueError):
                catalog.count_matches(conn, {}, where=[{'field': 'platform; DROP TABLE program', 'op': '=', 'value': 'x'}])
            with self.assertRaises(ValueError):
                catalog.count_matches(conn, {}, where=[{'field': 'platform', 'op': 'LIKE', 'value': '%'}])
            with self.assertRaises(ValueError):
                catalog.count_matches(conn, {'max_participants': 10})

    def test_persistent_cache_and_low_memory_pragmas(self):
        with TemporaryDirectory() as tmp:
            cache = Path(tmp) / 'cache'
            with catalog.open_catalog(catalog.DEFAULT_DATABASE, cache_root=cache) as conn:
                self.assertEqual(conn.execute('PRAGMA query_only').fetchone()[0], 1)
                self.assertEqual(conn.execute('PRAGMA mmap_size').fetchone()[0], 0)
                self.assertEqual(conn.execute('PRAGMA cache_size').fetchone()[0], -2000)
                self.assertEqual(conn.execute('PRAGMA temp_store').fetchone()[0], 1)
                self.assertEqual(catalog.count_matches(conn, {}), 3886)
            unpacked = list(cache.glob('unpacked-*.sqlite3'))
            self.assertEqual(len(unpacked), 1)
            first_inode = unpacked[0].stat().st_ino
            # Re-opening reuses the exact cached file instead of re-unpacking.
            with catalog.open_catalog(catalog.DEFAULT_DATABASE, cache_root=cache) as conn:
                self.assertEqual(catalog.count_matches(conn, {}), 3886)
            self.assertEqual(list(cache.glob('unpacked-*.sqlite3'))[0].stat().st_ino, first_inode)

    def test_search_matches_id_and_formats_output(self):
        with catalog.open_catalog(catalog.DEFAULT_DATABASE) as conn:
            res = catalog.search_records(conn, query_text='independent:mozilla-client', fields=['id', 'name', 'policy_url'])
            self.assertEqual(res['total'], 1)
            self.assertEqual(res['programs'][0]['id'], 'independent:mozilla-client')
            self.assertEqual(catalog.format_output(res, 'ids'), 'independent:mozilla-client')
            self.assertTrue(catalog.format_output(res, 'urls').startswith('https://'))
            self.assertEqual(json.loads(catalog.format_output(res, 'jsonl'))['id'], 'independent:mozilla-client')
            self.assertIn('independent:mozilla-client', catalog.format_output(res, 'csv'))
            self.assertIn('independent:mozilla-client', catalog.format_output(res, 'table'))


class StdioMCPTests(unittest.TestCase):
    def test_default_and_search_mcp_modes_over_stdio(self):
        server = Path(__file__).resolve().parents[1] / 'catalog_mcp.py'
        with TemporaryDirectory() as tmp:
            for enable_search, expected in ((False, BASE_TOOLS), (True, BASE_TOOLS | SEARCH_TOOLS)):
                args = [str(server), '--offline', '--cache-dir', tmp]
                if enable_search:
                    args.append('--enable-search')
                with StdioClient('python3', args, tmp) as client:
                    init = client.send('initialize', {'protocolVersion': '2025-06-18'})
                    self.assertEqual(init['protocolVersion'], '2025-06-18')
                    client.send('notifications/initialized', notify=True)
                    tools = {t['name'] for t in client.send('tools/list')['tools']}
                    self.assertEqual(tools, expected)
                    # Malformed JSON returns -32700 and server stays alive.
                    client.proc.stdin.write(b'{bad json\n')
                    client.proc.stdin.flush()
                    err = json.loads(client.proc.stdout.readline().decode('utf-8'))
                    self.assertEqual(err['error']['code'], -32700)
                    # Ping still works after parse error.
                    self.assertEqual(client.send('ping'), {})
                    # Preset + where count works.
                    cnt = payload(client.call_tool('catalog_count', {'preset': 'wildcard-friendly'}))
                    self.assertGreater(cnt['total'], 0)
                    # Facets work.
                    facets = payload(client.call_tool('catalog_facet_counts', {'facet': 'safe_harbor'}))
                    self.assertTrue(facets['values'])
                    # Changes & sources & health work.
                    self.assertIn('events', payload(client.call_tool('catalog_changes')))
                    self.assertIn('sources', payload(client.call_tool('catalog_sources')))
                    health = payload(client.call_tool('catalog_health'))
                    self.assertEqual(health['status'], 'ok')
                    self.assertGreaterEqual(health['filter_count'], 120)
                    if enable_search:
                        res = payload(client.call_tool('catalog_search', {'preset': 'api-critical', 'limit': 2}))
                        self.assertGreater(res['total'], 0)
                        cmp_ids = [row['id'] for row in res['programs']]
                        if len(cmp_ids) == 2:
                            comp = payload(client.call_tool('catalog_compare', {'programs': cmp_ids}))
                            self.assertEqual(len(comp['comparison']), 2)
                        exp = payload(client.call_tool('catalog_export_shortlist', {'preset': 'api-critical', 'format': 'ids', 'limit': 2}))
                        self.assertTrue(exp['data'])


if __name__ == '__main__':
    unittest.main()
