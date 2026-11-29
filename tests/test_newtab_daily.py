import json
from contextlib import chdir
from datetime import date, datetime, timezone
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from src import newtab_daily as daily


class NewtabDailyTests(unittest.TestCase):
    def test_gemini_runs_every_day_by_default(self):
        import os
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop('GEMINI_ALTERNATE', None)
            for n in range(0, 10):
                self.assertTrue(daily.gemini_day(date(2026, 11, 16 + n)))

    @patch.dict('os.environ', {'GEMINI_ALTERNATE': '1'})
    def test_calendar_does_not_reset_on_month_boundary(self):
        self.assertTrue(daily.gemini_day(date(2026, 10, 10)))
        self.assertFalse(daily.gemini_day(date(2026, 10, 11)))
        self.assertTrue(daily.gemini_day(date(2026, 10, 12)))
        for n in range(1, 50):
            d = daily.ANCHOR.fromordinal(daily.ANCHOR.toordinal() + n)
            self.assertNotEqual(daily.gemini_day(d), daily.gemini_day(d.fromordinal(d.toordinal()-1)))

    def test_rss_filters_duplicates_old_news_and_invalid_links(self):
        now = datetime(2026, 10, 11, 8, tzinfo=timezone.utc)
        base = {'title': 'OpenAI launches new Codex agent API', 'published': '2026-10-11T07:00:00+00:00', 'summary': 'New AI coding agent model API pricing available', 'source': 'OpenAI'}
        items = [
            {**base, 'link': 'https://openai.com/news/codex'},
            {**base, 'link': 'https://openai.com/news/codex?utm_source=copy'},
            {**base, 'link': 'https://openai.com/news/old', 'published': '2026-10-01T07:00:00+00:00'},
            {**base, 'link': 'javascript:alert(1)'},
            {**base, 'title': 'NVIDIA rolls out Blackwell AI GPU datacenter systems', 'link':'https://nvidia.com/news/gpu'},
        ]
        chosen = daily.select_new(items, date(2026,10,11), now=now, seen=(set(),set()))
        self.assertEqual(len(chosen), 2)
        self.assertTrue(all(i['layer']=='rss' and i['analysis_type']=='heuristic' for i in chosen))

    def test_repeated_from_previous_day_is_excluded(self):
        now = datetime(2026, 10, 11, 8, tzinfo=timezone.utc)
        item = {'title': 'Anthropic unveils new agent pricing and API', 'link': 'https://anthropic.com/x', 'published': '2026-10-11T07:00:00Z', 'summary': 'Claude agents API'}
        chosen = daily.select_new([item], date(2026,10,11), now=now, seen=({'https://anthropic.com/x'},set()))
        self.assertEqual(chosen, [])

    def test_rss_does_not_call_gemini_and_labels_previous_thesis(self):
        with tempfile.TemporaryDirectory() as temp:
            data = Path(temp)/'data'; newtab=Path(temp)/'newtab';data.mkdir()
            (data/'2026-10-10.json').write_text(json.dumps({'date':'2026-10-10','items':[{'title':'A'}],'briefing':{'thesis':'Análisis anterior'}}))
            item = {'title': 'New AI agent platform arrives with model API', 'link':'https://news.example/agent', 'published':'2026-10-11T06:00:00Z','source':'RSS'}
            with patch.object(daily,'DATA',data),patch.object(daily,'NEWTAB',newtab), patch.object(daily,'collect_rss',return_value=[item]),patch.object(daily,'select_new',return_value=[{**item,'layer':'rss'}]),patch.object(daily,'add_images',side_effect=lambda items: items):
                daily.run(date(2026,10,11),mode='rss')
            output = json.loads((newtab/'latest.json').read_text())
            self.assertEqual(output['edition_type'],'rss')
            self.assertEqual(output['analysis_date'],'2026-10-10')
            self.assertEqual(output['briefing']['thesis'],'Análisis anterior')
            self.assertEqual(output['counts']['signal'],0)

    def test_publish_records_utc_generation_timestamp(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            with patch.object(daily, 'NEWTAB', path):
                daily.publish({'date': '2026-10-11', 'edition_type': 'rss', 'items': []})
            stored = json.loads((path / 'latest.json').read_text(encoding='utf-8'))
            stamp = datetime.fromisoformat(stored['generated_at'])
            self.assertEqual(stamp.utcoffset().total_seconds(), 0)
            self.assertEqual(stored['date'], '2026-10-11')

    def test_zero_new_does_not_replace_latest(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp); old=path/'latest.json';old.write_text('{"date":"2026-10-10"}')
            with patch.object(daily,'NEWTAB',path),patch.object(daily,'collect_rss',return_value=[]),patch.object(daily,'select_new',return_value=[]):
                self.assertFalse(daily.publish_rss(date(2026,10,11)))
            self.assertEqual(old.read_text(),'{"date":"2026-10-10"}')

    def test_publish_strips_evidence_prefixes_for_nexus_daily(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            payload = {
                'date': '2026-11-22',
                'edition_type': 'analysis',
                'briefing': {
                    'thesis': 'Inferencia · Tesis limpia.',
                    'signals': ['Inferencia · Clave uno.'],
                },
                'items': [{
                    'title_es': 'Según la fuente · Titular limpio',
                    'so_what': 'Inferencia · Bajada limpia.',
                    'evidence_kind': 'reported',
                    'url': 'https://example.org/a',
                }],
            }
            with patch.object(daily, 'NEWTAB', path):
                daily.publish(payload)
            stored = json.loads((path / 'latest.json').read_text(encoding='utf-8'))
            self.assertEqual(stored['items'][0]['title_es'], 'Titular limpio')
            self.assertEqual(stored['items'][0]['so_what'], 'Bajada limpia.')
            self.assertEqual(stored['items'][0]['evidence_kind'], 'reported')
            self.assertEqual(stored['briefing']['thesis'], 'Tesis limpia.')
            self.assertEqual(stored['briefing']['signals'], ['Clave uno.'])


class ScheduledPublicationTests(unittest.TestCase):
    day = date(2026, 11, 28)
    source = Path(__file__).resolve().parents[1] / 'docs'

    def setUp(self):
        workdir = tempfile.TemporaryDirectory()
        self.addCleanup(workdir.cleanup)
        self.enterContext(chdir(workdir.name))
        self.enterContext(patch.dict('os.environ', {'GITHUB_EVENT_NAME': 'schedule'}))
        self.enterContext(patch('src.market.get_market_overview', return_value={}))
        self.generate = self.enterContext(patch('src.main.main', side_effect=AssertionError('Gemini')))
        from src.main import write_web_edition
        data = Path('docs/data')
        data.mkdir(parents=True)
        for stamp in ('2026-11-27', '2026-11-28'):
            shutil.copyfile(self.source / 'data' / f'{stamp}.json', data / f'{stamp}.json')
        snap = json.loads((data / '2026-11-28.json').read_text())
        write_web_edition(snap['items'], snap, [])
        daily.publish_analysis(self.day)

    def test_complete_publication_skips_generation_and_rendering(self):
        with patch('src.archive.write_archive', side_effect=AssertionError('archivo')):
            self.assertTrue(daily.already_published(self.day, True))
            daily.run(self.day)

    def test_repair_from_snapshot_on_netlify_retry(self):
        from src.health_check import main as health
        docs = Path('docs')
        snapshot = docs / 'data/2026-11-28.json'
        original = snapshot.read_bytes()
        (docs / 'index.html').write_bytes((docs / 'd/2026-11-27.html').read_bytes())
        (docs / 'd/2026-11-28.html').unlink()
        index = docs / 'archivo.html'
        index.write_text(index.read_text().replace('href="d/2026-11-28.html"', 'href="#"'))
        weekly = docs / 'weekly.html'
        weekly.write_text(weekly.read_text().replace('→ 2026-11-28', '→ 2026-11-27'))
        (docs / 'newtab/latest.json').write_text('{}')
        self.assertFalse(daily.already_published(self.day, True))
        self.assertEqual(health(self.day.isoformat()), 1)
        with patch.dict('os.environ', {'GITHUB_EVENT_NAME': 'workflow_dispatch', 'FROM_SCHEDULER': '1'}):
            daily.run(self.day)
        self.assertEqual(health(self.day.isoformat()), 0)
        self.assertTrue(daily.already_published(self.day, True))
        self.assertEqual(snapshot.read_bytes(), original)
        self.generate.assert_not_called()

    def test_each_stale_output_is_detected_independently(self):
        for name, marker in [('index.html', 'data-date="2026-11-28"'),
                             ('d/2026-11-28.html', '<span class="here">2026-11-28'),
                             ('archivo.html', 'href="d/2026-11-28.html"'),
                             ('weekly.html', '→ 2026-11-28</b>'),
                             ('newtab/latest.json', '"edition_type": "analysis"'),
                             ('newtab/2026-11-28.json', '"edition_type": "analysis"')]:
            with self.subTest(name=name):
                path = Path('docs') / name
                old = path.read_text()
                self.assertIn(marker, old)
                path.write_text(old.replace(marker, 'stale'))
                self.assertFalse(daily.already_published(self.day, True))
                path.write_text(old)

    def test_failed_repair_propagates_and_can_be_retried(self):
        Path('docs/d/2026-11-28.html').unlink()
        with patch('src.archive.write_archive', side_effect=OSError('disk full')):
            with self.assertRaisesRegex(OSError, 'disk full'):
                daily.run(self.day)
        daily.run(self.day)
        self.assertTrue(daily.already_published(self.day, True))

    def test_degraded_or_wrong_date_snapshot_requires_fresh_analysis(self):
        path = Path('docs/data/2026-11-28.json')
        for fields in ({'degraded': True}, {'date': '2026-11-27'}):
            with self.subTest(fields=fields):
                snap = {'date': self.day.isoformat(), 'items': [{'title': 'A'}], **fields}
                path.write_text(json.dumps(snap))
                with self.assertRaisesRegex(AssertionError, 'Gemini'):
                    daily.run(self.day)

    def test_cached_analysis_replaces_same_date_outputs_even_if_they_look_complete(self):
        with patch.dict('os.environ', {'RADAR_SNAPSHOT_RESTORED': 'true'}), \
             patch.object(daily, 'rebuild_analysis', wraps=daily.rebuild_analysis) as rebuild:
            daily.run(self.day)
        rebuild.assert_called_once()
        self.generate.assert_not_called()

    def test_rebuild_only_reuses_saved_analysis_without_gemini(self):
        with patch.dict('os.environ', {'REBUILD_ONLY': '1', 'GITHUB_EVENT_NAME': 'workflow_dispatch'}), \
             patch.object(daily, 'rebuild_analysis', wraps=daily.rebuild_analysis) as rebuild:
            daily.run(self.day)
        rebuild.assert_called_once()
        self.generate.assert_not_called()
        page = Path('docs/index.html').read_text(encoding='utf-8')
        self.assertIn(f'data-date="{self.day.isoformat()}"', page)

    def test_silent_failure_of_renderer_blocks_publication(self):
        Path('docs/weekly.html').unlink()
        with patch('src.weekly.main'):
            with self.assertRaisesRegex(RuntimeError, 'weekly.html'):
                daily.run(self.day)

    def test_rss_retry_uses_its_dated_edition(self):
        self.assertTrue(daily.already_published(self.day, False))
        Path('docs/newtab/2026-11-28.json').unlink()
        self.assertFalse(daily.already_published(self.day, False))


if __name__ == '__main__':
    unittest.main()
