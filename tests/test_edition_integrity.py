from html import unescape
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from src import llm_rank, main, market
from src.render import render_index


DATA = Path(__file__).resolve().parents[1] / "docs/data"


def edition():
    return json.loads((DATA / "2026-11-28.json").read_text())


class BatchIntegrityTests(unittest.TestCase):
    def test_missing_ids_are_retried_and_never_cached_as_a_healthy_analysis(self):
        rows = [{"title": f"Source article {i}", "link": f"https://example.org/{i}"} for i in range(3)]
        verdict = dict(id=1, verdict="noise", relevance=10, theme="other", evidence_kind="reported",
                       evidence_quote="", source_title_es="Original", headline_es="Titular", so_what="")
        partial = json.dumps({"briefing": {}, "results": [verdict]})
        full = json.dumps({"briefing": {}, "results": [dict(verdict, id=i) for i in (3, 2, 1)]})
        with TemporaryDirectory() as temp, patch.object(llm_rank, "client") as client, \
                patch.object(main, "should_use_gemini_today", return_value=True), patch.dict("os.environ", {"FORCE_GEMINI_REFRESH": "0"}):
            cache, done = Path(temp) / "cache", Path(temp) / "done"
            generate = client.models.generate_content
            generate.return_value.text = partial
            self.assertEqual(main.generate_llm_data(rows, cache, done), ({}, []))
            self.assertEqual(generate.call_count, 3)
            self.assertFalse(cache.exists() or done.exists())

            generate.side_effect = [Mock(text=partial), Mock(text=full)]
            results, _ = main.generate_llm_data(rows, cache, done)
            self.assertEqual(set(results), {1, 2, 3})
            stored = json.loads(cache.read_text())
            stored["results_map"].pop("2")
            cache.write_text(json.dumps(stored))
            generate.side_effect = [Mock(text=full)]
            with patch.dict("os.environ", {"FORCE_GEMINI": "0"}):
                results, _ = main.generate_llm_data(rows, cache, done)
            self.assertEqual({int(k) for k in results}, {1, 2, 3})


class EditorialIntegrityTests(unittest.TestCase):
    def test_customer_outcome_uses_attribution_and_literal_metric(self):
        item = next(it for it in edition()["items"] if it["source"] == "OpenAI")
        result = dict(evidence_kind="confirmed", evidence_quote=item["summary"],
                      source_title_es="Richpanel ayuda a automatizar el 50% del soporte en 30 días")
        from src.evidence import qualify_item
        item.update(title_es=result["source_title_es"], title_en=item["title"])
        qualify_item(item, result)
        self.assertEqual(item["evidence_kind"], "reported")
        self.assertIn("50%", item["evidence"]["quote"])
        self.assertIn("30", item["evidence"]["quote"])

    def test_an_invented_percentage_cannot_escape_in_either_headline_or_translation(self):
        from src.evidence import qualify_item
        original = "OpenAI releases new tools for teams"
        for quote in (original, "Invented quotation"):
            item = dict(title=original, url="https://openai.com/news/tools", source="OpenAI",
                        title_es="Mejora del 99%", title_en="A 99% gain", so_what="")
            qualify_item(item, dict(evidence_kind="confirmed", evidence_quote=quote, source_title_es="Mejora del 99%"))
            self.assertNotIn("99%", item["title_es"] + item["title_en"])
            self.assertIn(original, item["title_en"])

    def test_editorial_exposes_only_the_thesis_own_verifiable_references(self):
        s = edition()
        refs = s["briefing"]["evidence"]["thesis"]
        valid = list(refs)
        refs.extend([valid[0], dict(valid[0], quote="Invented quotation"), dict(valid[0], url="")])
        html = render_index(s["items"], briefing=s["briefing"], snapshot=s, market={})
        rail = html.split('<aside class="rail">', 1)[1].split("</aside>", 1)[0]
        details = re.search(r'<details class="thesis-sources">(.*?)</details>', rail, re.S)
        self.assertIsNotNone(details)
        self.assertEqual([unescape(url) for url in re.findall(r'href="([^"]+)"', details[1])], [r["url"] for r in valid])
        self.assertEqual([unescape(q) for q in re.findall(r"<blockquote>(.*?)</blockquote>", details[1], re.S)], [r["quote"] for r in valid])
        self.assertIn("Hipótesis", rail)
        self.assertIn("Hypothesis", rail)
        keys = re.findall(r'<li><div>(.*?)</div></li>', rail, re.S)
        for i, key in enumerate(keys):
            self.assertEqual([unescape(url) for url in re.findall(r'href="([^"]+)"', key)],
                             [r["url"] for r in s["briefing"]["evidence"][f"signals.{i}"]])
        self.assertEqual(len(keys), 3)

    def test_legacy_briefing_renders_without_sources_control(self):
        s = edition()
        s["briefing"].pop("evidence")
        html = render_index(s["items"], briefing=s["briefing"], snapshot=s, market={})
        self.assertNotIn('<details class="thesis-sources">', html)


class MarketIntegrityTests(unittest.TestCase):
    def test_yahoo_requires_comparable_closes_for_daily_change(self):
        for closes, meta, price, change in [
            ([], {"regularMarketPrice": 100}, 100, None),
            ([], {"chartPreviousClose": 80}, None, None),
            ([120], {"chartPreviousClose": 80}, 120, None),
            ([120], {"previousClose": 100}, 120, 20),
            ([100, None, 120], {}, 120, None),
            ([100, 100], {}, 100, 0),
            ([120, 90], {}, 90, -25),
        ]:
            with self.subTest(closes=closes, meta=meta):
                response = Mock(status_code=200)
                response.json.return_value = {"chart": {"result": [{"meta": meta, "indicators": {"quote": [{"close": closes}]}}]}}
                with patch.object(market.requests, "get", return_value=response):
                    q = market._fetch_yahoo_quote("TEST")
                if price is None:
                    self.assertIsNone(q)
                else:
                    self.assertEqual((q["price"], q["change_pct"]), (price, change))

    def test_crypto_fallback_uses_timestamps_for_the_24_hour_change(self):
        hour = 3_600_000
        for samples, change in [([[0, 10], [hour, 12]], None),
                                ([[0, 8], [24 * hour, 10]], 25)]:
            response = Mock(status_code=200)
            response.json.return_value = {"prices": samples}
            with self.subTest(samples=samples), patch.object(market.requests, "get", return_value=response):
                self.assertEqual(market._fetch_coingecko("bitcoin")["change_pct"], change)

    def test_price_survives_without_a_daily_percentage_in_both_feeds(self):
        from src.newtab_market import publish_market
        with patch.object(market, "_fetch_yahoo_quote", return_value={"price": 100, "change_pct": None}):
            overview = market.get_market_overview()
        with TemporaryDirectory() as temp:
            path = Path(temp) / "market.json"
            self.assertTrue(publish_market(overview, path=path))
            clean = json.loads(path.read_text())
        for group in ("macro", "companies"):
            for data in (overview, clean):
                self.assertTrue(data[group][0]["available"])
                self.assertIn("100", data[group][0]["price_str"])
                self.assertEqual(data[group][0]["change_str"], "")
