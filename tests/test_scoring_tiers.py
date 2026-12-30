"""Techos por tier, freno de verificación, parte de MOLOCH.SH y Top 6 semanal.

Las dos muestras de tests/fixtures son el parte.xml real del 2026-12-30 (sus
cuatro primeros ítems) y el mismo canal sin ítems.
"""
import re
import tomllib
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import feedparser
import yaml

from src import fetch, main, moloch, weekly
from src.evidence import UNVERIFIED
from src.tiers import TIER_CEILING, calibrate, is_unverified, recalibrate_snapshot, source_tier
from src.topics import merge_topics

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"
URL = "https://moloch-sh.netlify.app/data/parte.xml"


def read_parte(name="moloch_parte.xml", limit=10):
    feed = feedparser.parse((FIXTURES / name).read_bytes())
    with mock.patch.object(fetch, "_fetch_feed_with_retries", return_value=feed):
        return fetch.fetch_rss(URL, limit=limit, resolve_gn=False)


def ingest(name="moloch_parte.xml"):
    cfg = {"sources": [{"name": "MOLOCH.SH", "tier": 0, "type": "rss", "url": URL, "limit": 10, "cap": 3}]}
    feed = feedparser.parse((FIXTURES / name).read_bytes())
    with mock.patch.object(fetch, "_fetch_feed_with_retries", return_value=feed):
        items, x_layer = main.ingest_feeds(cfg, {"MOLOCH.SH": 3})
    return cfg, items, x_layer


def now_iso(days=0):
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


def candidate(rid, source, title, summary="", **kw):
    return {"_rid": rid, "source": source, "title": title, "summary": summary, "published": now_iso(),
            "url": f"https://example.com/{rid}", "link": f"https://example.com/{rid}",
            "heuristic_score": 100, "adjusted_score": 100, **kw}


def judgement(title, relevance=95, verdict="signal", **kw):
    return {"verdict": verdict, "relevance": relevance, "evidence_kind": "reported", "evidence_quote": title,
            "source_title_es": title, "headline_es": title, "headline_en": title,
            "so_what": "Consecuencia propia.", "so_what_en": "Its own consequence.", "theme": "other", **kw}


class MolochFeedTests(unittest.TestCase):
    def test_every_field_of_the_brief_is_read(self):
        items = read_parte()
        self.assertEqual(len(items), 4)
        price = items[1]
        self.assertEqual(price["title"], "Ant Digital sube un 433 % el precio de Ling 3.1 Flash")
        self.assertTrue(price["consecuencia"].startswith("Ant Digital sube el precio de Ling 3.1 Flash en OpenRouter"))
        self.assertTrue(price["consecuencia"].endswith("0,6 $ por millón de tokens."))
        self.assertEqual(price["motivo"], "el propio laboratorio sube su precio combinado un 433 % (umbral: +50 % o −33 %)")
        self.assertEqual(price["origin"], {"name": "OpenRouter",
                                           "url": "https://openrouter.ai/inclusionai/ling-3.1-flash/providers"})
        self.assertEqual(price["link"], "https://moloch-sh.netlify.app/#modelos/inclusionai/ling-3.1-flash")
        self.assertEqual(price["published"], "2026-12-29T03:54:01+00:00")
        self.assertEqual(price["detected_on"], "2026-12-29")
        self.assertEqual(price["event_date"], "")
        for it in items:
            for field in ("title", "consecuencia", "motivo", "detected_on", "published", "origin", "uid"):
                self.assertTrue(it[field], (field, it["title"]))
            self.assertNotIn("http", it["summary"])

    def test_event_date_and_artificial_analysis_credit(self):
        new_model = read_parte()[3]
        self.assertEqual(new_model["event_date"], "2026-12-25")
        self.assertEqual(new_model["detected_on"], "2026-12-26")
        self.assertIn("Artificial Analysis", [r["source"] for r in new_model["related"]])

    def test_items_sharing_a_page_keep_their_own_identity(self):
        items = read_parte()
        self.assertEqual(items[0]["link"], items[2]["link"])
        self.assertEqual(len({it["uid"] for it in items}), 4)
        self.assertEqual(len({weekly._item_dedup_key(it) for it in items}), 4)
        # Otra noticia de la misma ficha no es una repetición por URL.
        history = {items[2]["uid"]}
        fresh = main.apply_novelty_penalty([dict(items[0], heuristic_score=80)], history, set())
        self.assertFalse(fresh[0]["is_repeat"])

    def test_empty_brief_is_quiet_and_an_outage_is_not(self):
        cfg, items, x_layer = ingest("moloch_parte_vacio.xml")
        self.assertEqual(items, [])
        health = main.build_source_health(["MOLOCH.SH"], items, x_layer, main.quiet_sources(cfg))
        self.assertEqual((health["alive"], health["dead"]), (1, []))

        with mock.patch.object(fetch, "_fetch_feed_with_retries", side_effect=RuntimeError("503")):
            self.assertEqual(fetch.fetch_rss(URL, quiet=True), [])
        health = main.build_source_health(["MOLOCH.SH"], [], x_layer, main.quiet_sources(cfg))
        self.assertEqual(health["dead"], ["MOLOCH.SH"])

    def test_unknown_description_format_does_not_break(self):
        base = {"title": "Titular", "link": "https://moloch-sh.netlify.app/#hoy", "published": None,
                "summary": "Texto libre.", "image_url": ""}
        for text in ("", "Texto libre."):
            it = moloch.parse_item(base, "", text)
            self.assertEqual((it["summary"], it["motivo"]), ("Texto libre.", ""))
            self.assertEqual(it["uid"], "moloch:Titular")

    def _published(self, n_context=0, n_signal=0, **override):
        _, items, _ = ingest()
        it = {**items[0], "_rid": 1, "published": now_iso(), "adjusted_score": 60}
        cands, results = [it], {"1": judgement(it["title"], relevance=5, verdict="noise", **override)}
        for i in range(2, 2 + n_context + n_signal):
            c = candidate(i, "Reuters AI", f"Noticia distinta número {i} sobre el asunto {i * 7}")
            cands.append(c)
            results[str(i)] = judgement(c["title"], verdict="signal" if i < 2 + n_signal else "context")
        return main.apply_llm_results(cands, results)

    def test_noise_verdict_never_drops_it_even_with_context_full(self):
        final = self._published(n_context=8, n_signal=main.MAX_SIGNALS + 2)
        own = [it for it in final if it["source"] == "MOLOCH.SH"]
        self.assertEqual([it["layer"] for it in own], ["context"])
        self.assertEqual(sum(it["layer"] == "context" for it in final), main.MAX_CONTEXT)
        self.assertEqual(own[0]["noise_penalty"], 0)

    def test_missing_quote_falls_back_to_the_headline(self):
        own = self._published(evidence_quote="", evidence_kind="speculation")[0]
        self.assertEqual(own["evidence_kind"], "reported")
        self.assertFalse(is_unverified(own))

    def test_another_outlet_with_a_higher_score_does_not_absorb_it(self):
        _, items, _ = ingest()
        own = {**items[0], "_rid": 1, "published": now_iso(), "adjusted_score": 40}
        other = candidate(2, "The Decoder", "GPT-Ada lidera el índice")
        final = main.apply_llm_results([own, other], {
            "1": judgement(own["title"], relevance=60), "2": judgement(other["title"], same_story_as=1)})
        self.assertEqual([it["source"] for it in final], ["MOLOCH.SH"])
        self.assertIn("The Decoder", final[0]["other_sources"])


class TierTests(unittest.TestCase):
    def test_every_configured_source_declares_its_tier(self):
        sources = yaml.safe_load((ROOT / "feeds/feeds.yaml").read_text(encoding="utf-8"))["sources"]
        self.assertEqual([s["name"] for s in sources if s.get("tier") not in TIER_CEILING], [])
        self.assertEqual([s["name"] for s in sources if s["tier"] == 0], ["MOLOCH.SH"])
        self.assertEqual(sources[0]["url"], URL)

    def test_requested_assignment(self):
        expected = {
            0: ["MOLOCH.SH"],
            1: ["OpenAI", "Anthropic", "DeepMind Blog", "METR", "Epoch AI", "SemiWiki",
                "Simon Willison (AI & LLMs)", "SemiAnalysis", "Hugging Face Blog", "X @OpenAI", "X @AnthropicAI"],
            2: ["Reuters AI", "Bloomberg Tech", "Stratechery", "Interconnects", "Latent Space", "The Decoder",
                "Hacker News (alto voltaje)", "Ars Technica AI", "X @sama", "X @gdb", "X @karpathy"],
            3: ["TechRadar AI", "Yahoo Finance (AI & semis)", "Business Insider Tech", "TechCrunch AI",
                "The Verge AI", "VentureBeat AI", "Fuente desconocida"],
        }
        for tier, names in expected.items():
            for name in names:
                self.assertEqual(source_tier({"source": name}), tier, name)

    def test_mixed_searches_are_primary_only_on_official_hosts(self):
        def tier(url):
            return source_tier({"source": "DeepSeek News", "url": url})
        self.assertEqual(tier("https://api-docs.deepseek.com/news/news261214/"), 1)
        self.assertEqual(tier("https://www.forbes.com/deepseek"), 3)
        self.assertEqual(tier("https://notdeepseek.com/x"), 3)

    def test_hard_ceilings_apply_after_the_llm(self):
        names = {1: "OpenAI", 2: "The Decoder", 3: "TechRadar AI"}
        cands = [candidate(i, name, f"Asunto {i} con titular propio número {i * 11}", primary="models")
                 for i, name in names.items()]
        final = main.apply_llm_results(cands, {str(c["_rid"]): judgement(c["title"], 100) for c in cands})
        scores = {it["source_tier"]: it["final_score"] for it in final}
        self.assertEqual(scores, {1: 100, 2: 85, 3: 74})
        self.assertEqual([it["source_tier"] for it in final], [1, 2, 3])

    def test_ceiling_only_lowers(self):
        self.assertEqual(calibrate(40, {"source": "TechRadar AI"})[0], 40)
        self.assertEqual(calibrate(-5, {"source": "OpenAI"})[0], 0)

    def test_92_and_above_is_for_exceptional_primary_events(self):
        base = {"source": "OpenAI", "evidence_kind": "confirmed", "llm_score": 95}
        self.assertEqual(calibrate(107.75, base)[0], 98)
        self.assertEqual(calibrate(112, {**base, "llm_score": 100})[0], 100)
        self.assertEqual(calibrate(107.75, {**base, "llm_score": 85})[0], 91)
        for kind in ("speculation", "inference", None):
            self.assertEqual(calibrate(107.75, {**base, "evidence_kind": kind})[0], 91)
        for name in ("The Decoder", "TechCrunch AI"):
            self.assertLess(calibrate(112, {**base, "source": name})[0], 92)


    def test_minor_primary_news_stays_below_good_analysis(self):
        minor = {"source": "OpenAI", "evidence_kind": "confirmed", "llm_score": 79}
        self.assertEqual(calibrate(95, minor)[0], 84)
        self.assertEqual(calibrate(60, minor)[0], 60)
        self.assertEqual(calibrate(95, {**minor, "llm_score": 80})[0], 91)
        self.assertEqual(calibrate(95, {**minor, "source": "MOLOCH.SH"})[0], 91)
        self.assertLess(calibrate(95, minor)[0], calibrate(95, {**minor, "source": "The Decoder", "llm_score": 95})[0])


class VerificationBrakeTests(unittest.TestCase):
    def test_unverified_piece_is_capped_and_leaves_the_signals(self):
        good = candidate(1, "Reuters AI", "Un hecho documentado en su titular")
        bad = candidate(2, "OpenAI", "Titular que no sostiene la conclusión")
        results = {"1": judgement(good["title"], 60),
                   "2": judgement(bad["title"], 100, evidence_quote="cita inventada que no está", power_shift="A gana / B pierde")}
        final = {it["source"]: it for it in main.apply_llm_results([good, bad], results)}
        self.assertEqual(final["OpenAI"]["so_what"], UNVERIFIED[0])
        self.assertLessEqual(final["OpenAI"]["final_score"], 55)
        self.assertEqual(final["OpenAI"]["layer"], "context")
        self.assertEqual(final["Reuters AI"]["layer"], "signal")

    def test_notice_counts_even_if_the_headline_was_verified(self):
        """La cita vale para el titular, pero la conclusión trae una cifra que no sale en ella."""
        c = candidate(1, "OpenAI", "OpenAI publica los resultados de su nuevo modelo")
        out = main.apply_llm_results([c], {"1": judgement(
            c["title"], 98, so_what="Abarata la inferencia un 40 %.", so_what_en="Cuts inference cost by 40%.",
            power_shift="OpenAI gana / Google pierde")})[0]
        self.assertEqual(out["evidence_kind"], "reported")
        self.assertIn(UNVERIFIED[0], out["so_what"])
        self.assertLessEqual(out["final_score"], 55)
        self.assertEqual(out["layer"], "context")

    def test_brake_wins_over_every_tier(self):
        for name in ("MOLOCH.SH", "OpenAI", "The Decoder", "TechRadar AI"):
            for mark in ({"evidence_kind": "unverified"}, {"so_what": UNVERIFIED[0]}, {"so_what_en": UNVERIFIED[1]}):
                self.assertEqual(calibrate(112, {"source": name, "llm_score": 100, **mark})[0], 55)


class WeeklyTopicTests(unittest.TestCase):
    """Piezas reales de la semana del 23 al 29 de diciembre de 2026."""

    CHATBOTS_A = {
        "source": "The Decoder", "score": 85, "layer": "signal", "strategic_theme": "frontier_capability",
        "entities": ["OpenAI", "DeepMind", "Anthropic"], "url": "https://the-decoder.com/a",
        "title": "Frontier AI models cave to user pressure in medical questions, study finds",
        "title_es": "Estudio demuestra que los modelos de frontera ceden ante la presión del usuario en sanidad",
        "summary": "A study shows medical chatbots abandon correct answers when users push back.",
    }
    CHATBOTS_B = {
        "source": "TechCrunch AI", "score": 74, "layer": "signal", "strategic_theme": "frontier_capability",
        "entities": ["Study"], "url": "https://techcrunch.com/b",
        "title": "Medical chatbots cave when users push back, study finds",
        "title_es": "Estudio confirma la vulnerabilidad de los chatbots ante la insistencia del usuario en medicina",
        "summary": "Medical chatbots abandon correct answers under user pressure, a new study shows.",
    }

    def filler(self):
        topics = ["subasta eléctrica PJM centros", "Mistral Discovery ciencia abierta", "memoria HBM4E SK Hynix fabricación",
                  "OPV Straive India solicitud", "Vercel código malicioso repositorios", "Toronto moratoria datacenters",
                  "Shanghái subvención tokens microempresas", "WhatsApp antimonopolio agentes India"]
        return [{"source": "Reuters AI", "score": 70 - i, "layer": "signal", "strategic_theme": "other",
                 "title": t, "title_es": t, "url": f"https://example.com/{i}"} for i, t in enumerate(topics)]

    def pick(self, *items):
        snaps = [{"date": "2026-12-27", "items": list(items) + self.filler()}]
        return weekly._pick_weekly_top_signals(snaps, limit=6)

    def test_same_debate_same_day_takes_one_slot_signed_by_the_best_tier(self):
        for pair in ((self.CHATBOTS_A, self.CHATBOTS_B), (self.CHATBOTS_B, self.CHATBOTS_A)):
            top = self.pick(*pair)
            self.assertEqual(len(top), 6)
            self.assertEqual(top[0]["source"], "The Decoder")
            self.assertEqual(top[0]["other_sources"], ["TechCrunch AI"])
            self.assertNotIn("TechCrunch AI", [it["source"] for it in top])

    def test_better_tier_signs_even_with_a_lower_score(self):
        primary = {**self.CHATBOTS_B, "source": "OpenAI", "score": 60}
        top = self.pick(self.CHATBOTS_A, primary)
        self.assertEqual((top[0]["source"], top[0]["score"]), ("OpenAI", 85))

    def test_same_actor_with_different_facts_stays_apart(self):
        a = {"source": "OpenAI", "score": 90, "layer": "signal", "strategic_theme": "frontier_capability",
             "entities": ["OpenAI"], "title": "ChatGPT adds financial analysis and search tools", "url": "https://openai.com/1"}
        b = {**a, "source": "The Decoder", "score": 85, "url": "https://the-decoder.com/2",
             "title": "GPT-6.2 Cyber autonomously exploits router firmware vulnerabilities"}
        self.assertEqual([it["source"] for it in self.pick(a, b)[:2]], ["OpenAI", "The Decoder"])

    def test_similar_pieces_on_different_days_stay_apart_but_the_same_headline_does_not(self):
        later = {**self.CHATBOTS_B, "url": "https://techcrunch.com/c"}
        two_days = [{**self.CHATBOTS_A, "_date": "2026-12-26"}, {**later, "_date": "2026-12-27"}]
        self.assertEqual(len(merge_topics(two_days, self.filler())), 2)
        again = {**self.CHATBOTS_A, "url": "https://the-decoder.com/again"}
        self.assertEqual(len(merge_topics([{**self.CHATBOTS_A, "_date": "1"}, {**again, "_date": "2"}],
                                          self.filler())), 1)

    def test_same_announcement_on_x_and_next_day_on_the_blog_takes_one_slot(self):
        x = {"source": "X @GoogleDeepMind", "score": 91, "layer": "signal", "strategic_theme": "agents_automation",
             "entities": ["DeepMind"], "url": "https://x.com/1", "_date": "2026-12-23",
             "title": "Early assessment of our security oversight agent, a built-in defense for autonomous AI"}
        blog = {**x, "source": "DeepMind Blog", "score": 87, "url": "https://deepmind.google/1", "_date": "2026-12-24",
                "title": "Early assessment of the built-in security oversight agent for AI agents"}
        self.assertEqual(len(merge_topics([x, blog], self.filler())), 1)
        for change in ({"_date": "2026-12-25"}, {"entities": ["OpenAI"]}, {"strategic_theme": "other"},
                       {"title": "Gemini Helium security pricing for autonomous agents"}):
            self.assertEqual(len(merge_topics([x, {**blog, **change}], self.filler())), 2, change)

    def test_unverified_never_fills_a_weekly_slot(self):
        bad = {**self.CHATBOTS_A, "evidence_kind": "unverified", "score": 100}
        snaps = [{"date": "2026-12-27", "items": [bad, self.filler()[0]]}]
        self.assertEqual(len(weekly._pick_weekly_top_signals(snaps, limit=6)), 1)


class LegacyEditionTests(unittest.TestCase):
    def test_old_editions_are_rescaled_in_memory(self):
        old = {"source": "TechRadar AI", "final_score": 100, "score": 100, "llm_score": 88, "adjusted_score": 100,
               "layer": "signal", "evidence_kind": "reported", "ranking_reason": "llm(0.85)+adjusted(0.15)+recency(12)-noise(0)"}
        bad = {**old, "source": "SemiWiki", "final_score": 68, "score": 68, "evidence_kind": "unverified"}
        snap = {"date": "2026-12-27", "score_avg": 84, "items": [old, bad]}
        new = recalibrate_snapshot(snap)
        self.assertEqual([(i["score"], i["layer"]) for i in new["items"]], [(74, "signal"), (55, "context")])
        self.assertEqual(new["score_avg"], 64.5)
        self.assertEqual(new["items"][0]["raw_score"], 101.8)
        self.assertEqual(snap["items"][0]["score"], 100)
        self.assertIs(recalibrate_snapshot(new), new)


class DeployHygieneTests(unittest.TestCase):
    def test_every_page_and_json_is_revalidated(self):
        cfg = tomllib.loads((ROOT / "netlify.toml").read_text(encoding="utf-8"))
        rule = next(h for h in cfg["headers"] if h["for"] == "/*")
        self.assertEqual(rule["values"]["Cache-Control"], "public, max-age=0, must-revalidate")
        for h in cfg["headers"]:
            for value in h["values"].values():
                self.assertFalse(re.search(r"max-age=[1-9]", value))


if __name__ == "__main__":
    unittest.main()
