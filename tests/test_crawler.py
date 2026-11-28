import contextlib
import datetime
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'crawler'))
import storage
import crawl_fanza as crawler
import update_rankings as updater
import api_server as api
import aggregator


def nodes(count=100):
    return [{'id': f'work{i}', 'rank': i, 'content': {'title': f'Work {i}', 'packageImage': {}, 'actresses': []}}
            for i in range(1, count + 1)]


def payload(month='2026-04', fetched='2026-05-01T03:00:00+08:00', count=100):
    return {'month': month, 'fetched_at': fetched,
            'items': [{'rank': i, 'name': f'Work {i}', 'code': f'work{i}', 'url': f'https://example.test/{i}'}
                      for i in range(1, count + 1)]}


class IsolatedData(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.raw = root / 'data/raw'
        self.raw.mkdir(parents=True)
        self.seeds = root / 'seed/raw'
        self.seeds.mkdir(parents=True)
        for module, name, value in [
            (storage, 'DATA_DIR', root / 'data'), (storage, 'RAW_DIR', self.raw),
            (storage, 'SEED_DATA_DIR', root / 'seed'), (storage, 'SEED_RAW_DIR', self.seeds),
            (crawler, 'RAW_DIR', self.raw), (crawler, 'FANZA_COVER_DIR', root / 'data/covers/fanza'),
            (api, 'RAW_DIR', self.raw), (api, 'RANKING_FILE', root / 'data/ranking.json'),
            (aggregator, 'RAW_DIR', self.raw), (aggregator, 'RANKING_FILE', root / 'data/ranking.json'),
        ]:
            p = patch.object(module, name, value)
            p.start()
            self.addCleanup(p.stop)

    def seed(self, data):
        path = self.raw / f'{data["month"]}.json'
        path.write_text(json.dumps(data))
        return path


class StorageTests(IsolatedData):
    def test_partial_snapshot_never_becomes_complete_by_aging(self):
        d = storage.mark_month_payload(payload(fetched='2026-04-30T22:00:00+08:00'))
        self.assertFalse(d['complete_month'])
        self.assertNotIn('completed_at', d)
        self.assertTrue(storage.mark_month_payload(payload())['complete_month'])
        self.assertFalse(storage.mark_month_payload(payload(count=10))['complete_month'])

    def test_month_validation_rejects_paths_and_invalid_calendar_values(self):
        for value in ('2026-00', '2026-13', '0000-01', '../raw', '2026-01/../../', 12):
            self.assertEqual(storage.normalize_month(value), '')
        self.assertEqual(storage.normalize_month('2026-4'), '2026-04')
        with self.assertRaises(ValueError):
            storage.month_paths('../bad')

    def test_empty_new_snapshot_cannot_destroy_saved_ranking(self):
        self.seed(payload())
        saved = storage.write_month_payload(payload(count=0), prefer_new=True)
        self.assertEqual(len(saved['items']), 100)
        self.assertTrue(saved['complete_month'])

    def test_read_is_stable_and_seed_uses_newer_snapshot(self):
        path = self.seed(payload())
        storage.read_month_payload('2026-04')
        original = path.read_bytes()
        original_mtime = path.stat().st_mtime_ns
        storage.read_month_payload('2026-04')
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(path.stat().st_mtime_ns, original_mtime)
        newer = payload(fetched='2026-05-02T03:00:00+08:00')
        (self.seeds / path.name).write_text(json.dumps(newer))
        self.assertEqual(storage.read_month_payload('2026-04')['fetched_at'], newer['fetched_at'])

    def test_atomic_files_remain_readable_and_failed_write_keeps_previous_data(self):
        path = self.raw / '2026-04.json'
        storage.atomic_write_json(path, payload())
        self.assertEqual(path.stat().st_mode & 0o777, 0o644)
        before = path.read_bytes()
        with self.assertRaises(TypeError):
            storage.atomic_write_json(path, {"invalid": {1, 2}})
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual([p.name for p in self.raw.iterdir()], ['2026-04.json'])

    def test_snapshot_for_another_month_is_not_used(self):
        (self.raw / '2026-04.json').write_text(json.dumps(payload(month='2026-03')))
        self.assertIsNone(storage.read_month_payload('2026-04'))
        saved = storage.write_month_payload(payload(), prefer_new=True)
        self.assertEqual(saved['month'], '2026-04')

    def test_corrupt_json_shapes_are_repairable(self):
        for bad in ('[]', 'null', '{"items":{}}', '{"month":"2026-04","items":[null]}'):
            path = self.raw / '2026-04.json'
            path.write_text(bad)
            self.assertIsNone(storage.load_json(path))


class CrawlerTests(IsolatedData):
    def crawl_response(self, response):
        with patch.object(crawler, 'post_graphql', return_value={'data': {'ppvContentRanking': response}}):
            return crawler.crawl_month('2026-04', skip_covers=True)

    def test_success_persists_all_one_hundred_ranks(self):
        result = self.crawl_response({'items': list(reversed(nodes()))})
        self.assertEqual([x['rank'] for x in result['items']], list(range(1, 101)))
        self.assertEqual(len(json.loads((self.raw / '2026-04.json').read_text())['items']), 100)

    def test_skipping_covers_preserves_previous_local_references(self):
        old = payload()
        old['items'][0]['cover'] = '/data/covers/fanza/2026-04/work1.jpg'
        self.seed(old)
        result = self.crawl_response({'items': nodes()})
        self.assertEqual(result['items'][0]['cover'], old['items'][0]['cover'])

    def test_null_empty_and_partial_fail_without_destroying_history(self):
        path = self.seed(payload())
        for response in (None, {'items': []}, {'items': nodes(20)}):
            with self.subTest(response_count=len((response or {}).get('items', []))):
                with self.assertRaises(RuntimeError):
                    self.crawl_response(response)
                self.assertEqual(len(json.loads(path.read_text())['items']), 100)

    def test_duplicate_ids_or_ranks_are_rejected(self):
        for field in ('id', 'rank'):
            items = nodes()
            items[1][field] = items[0][field]
            with self.assertRaises(RuntimeError):
                self.crawl_response({'items': items})
        self.assertFalse((self.raw / '2026-04.json').exists())

    def test_cli_does_not_turn_stale_cache_into_success(self):
        self.seed(payload())
        with patch.object(sys, 'argv', ['crawl_fanza.py', '--month', '2026-04']), \
             patch.object(crawler, 'crawl_month', side_effect=RuntimeError('offline')):
            with self.assertRaisesRegex(RuntimeError, 'offline'):
                crawler.main()

    def test_transient_http_errors_are_retried_but_bad_requests_are_not(self):
        response = contextlib.nullcontext(io.BytesIO(b'{"data":{}}'))
        transient = HTTPError('https://example.test', 503, 'busy', {}, io.BytesIO(b'busy'))
        with patch.object(crawler, 'urlopen', side_effect=[transient, response]) as request, patch.object(crawler.time, 'sleep'):
            self.assertEqual(crawler.post_graphql('query', {}), {'data': {}})
            self.assertEqual(request.call_count, 2)
        bad = HTTPError('https://example.test', 400, 'bad', {}, io.BytesIO(b'bad'))
        with patch.object(crawler, 'urlopen', side_effect=bad) as request:
            with self.assertRaisesRegex(RuntimeError, 'HTTP 400'):
                crawler.post_graphql('query', {})
            self.assertEqual(request.call_count, 1)

    def test_failed_cover_replacement_preserves_old_file(self):
        folder = crawler.FANZA_COVER_DIR / '2026-04'
        folder.mkdir(parents=True)
        path = folder / 'work1.jpg'
        path.write_bytes(b'previous-image')
        with patch.object(crawler, 'urlopen', side_effect=TimeoutError('slow')), patch.object(crawler.time, 'sleep'):
            result = crawler.download_cover('https://example.test/test.jpg', 'work1', '2026-04', force=True)
        self.assertEqual(path.read_bytes(), b'previous-image')
        self.assertTrue(result.endswith('/work1.jpg'))


class UpdateTests(IsolatedData):
    def test_backfill_skips_final_cache_but_refreshes_latest_and_provisional(self):
        self.seed(payload(month='2026-01', fetched='2026-02-01'))
        self.seed(payload(month='2026-02', fetched='2026-02-20'))
        with patch.object(crawler, 'today_shanghai', return_value=datetime.date(2026, 4, 30)), \
             patch.object(updater, 'crawl_month') as crawl, patch.object(updater, 'aggregate') as aggregate:
            self.assertEqual(updater.update(), [])
        self.assertEqual([c.args[0] for c in crawl.call_args_list], ['2026-03', '2026-02'])
        aggregate.assert_called_once()

    def test_failed_month_is_retried_and_other_months_are_saved(self):
        def fake_crawl(month, **kwargs):
            if month == '2026-02':
                raise RuntimeError('offline')
            storage.write_month_payload(payload(month=month, fetched='2026-04-01'))
        with patch.object(crawler, 'today_shanghai', return_value=datetime.date(2026, 4, 1)), \
             patch.object(updater, 'crawl_month', side_effect=fake_crawl) as crawl, patch.object(updater.time, 'sleep'):
            failed = updater.update()
        self.assertEqual(failed, ['2026-02'])
        self.assertEqual(crawl.call_count, 5)
        self.assertTrue((self.raw.parent / 'ranking.json').exists())
        ranking = json.loads((self.raw.parent / 'ranking.json').read_text())
        self.assertEqual(ranking['months_included'], ['2026-01', '2026-03'])

    def test_month_iteration_handles_year_end_and_leap_year(self):
        self.assertEqual(list(updater.months_between('2025-12', '2026-02')), ['2025-12', '2026-01', '2026-02'])
        with patch.object(crawler, 'today_shanghai', return_value=datetime.date(2024, 3, 31)):
            self.assertEqual(crawler.parse_month(None)[2], '2024-02')


class APITests(IsolatedData):
    def test_expired_provisional_month_is_refetched(self):
        path = self.seed(payload(fetched='2026-04-20'))
        self.assertEqual(api.decide_fetch(str(path), False), (True, 'incomplete'))

    def test_empty_cache_is_refetched_and_bad_month_is_rejected(self):
        path = self.seed(payload(count=0))
        self.assertTrue(api.decide_fetch(str(path), False)[0])
        self.assertEqual(api.parse_months('2026-00,2026-13,2026-04,2026-04,../../,'), ['2026-04'])
        self.assertEqual(api.parse_months(''), [])
        self.assertEqual(api.parse_months('9999-01'), [])

    def test_cached_raw_regenerates_missing_or_corrupt_aggregate(self):
        self.seed(payload())
        def run_aggregate(*args, **kwargs):
            with contextlib.redirect_stdout(io.StringIO()):
                aggregator.main()
            return subprocess.CompletedProcess([], 0, '', '')
        for contents in (None, '{broken'):
            if contents is not None:
                api.RANKING_FILE.write_text(contents)
            with patch.object(api.subprocess, 'run', side_effect=run_aggregate):
                result = api.ensure_ranking_months(['2026-04'])
            self.assertTrue(result['ok'])
            self.assertEqual(len(result['ranking']['monthly_entries']), 100)

    def test_failed_refresh_retains_data_but_reports_failure(self):
        self.seed(payload())
        process = subprocess.CompletedProcess([], 1, '', 'upstream offline')
        with patch.object(api.subprocess, 'run', return_value=process), patch.object(api.time, 'sleep'):
            result = api.ensure_ranking_months(['2026-04'], force=True)
        self.assertFalse(result['ok'])
        self.assertEqual(result['crawled'], [])
        self.assertEqual(result['restored_from_seed'], ['2026-04'])
        self.assertIn('upstream offline', result['failed'][0]['error'])


if __name__ == '__main__':
    unittest.main()
