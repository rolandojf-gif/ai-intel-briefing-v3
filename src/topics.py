"""Agrupación temática del semanal: un hecho o debate, un solo hueco del Top 6.

Determinista y sin LLM. Compara el vocabulario de dos piezas pesando cada
palabra por lo rara que es en la semana: «OpenAI» o «agentes» casi no cuentan;
«Taiwán» o «criptografía», mucho.
"""
from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from datetime import date

from src.config import ENTITY_ALIASES
from src.render import score_value, strip_evidence_prefix
from src.tiers import source_tier

# Umbrales medidos sobre las ediciones de noviembre y diciembre de 2026. El
# parecido exigido baja si las dos piezas nombran al mismo actor, y más si además
# comparten tema. Sin actor común, dos notas bursátiles o dos papers se parecen
# en el vocabulario sin hablar de lo mismo.
SAME_ACTOR_AND_THEME_MIN = 0.12
SAME_ACTOR_MIN = 0.20
NO_ACTOR_MIN = 0.23
# De un día para otro solo se funde el mismo anuncio (el post de X y, a la mañana
# siguiente, el blog): mismo actor, mismo tema y un parecido tres veces mayor. Por
# debajo ya aparecen hechos distintos del mismo asunto, que deben seguir separados.
NEXT_DAY_MIN = 0.35
MIN_SHARED = 3

_FIELDS = ("title", "title_es", "title_en", "so_what", "so_what_en", "summary")
_STEM = 6  # raíz aproximada: une «regulación» y «regulatory», «chatbot» y «chatbots»
_STOP = {
    "para", "como", "sobre", "entre", "desde", "hasta", "este", "esta", "estos", "estas", "pero", "porque",
    "cuando", "donde", "tras", "ante", "cada", "todo", "toda", "todos", "todas", "mismo", "misma", "sino",
    "solo", "segun", "with", "from", "that", "this", "their", "they", "have", "been", "will", "would", "could",
    "about", "into", "than", "then", "them", "what", "when", "which", "while", "where", "more", "most", "only",
    "also", "says", "said", "after", "over", "under", "being", "were", "your", "ours", "other", "some", "such",
    "article", "comments", "points",
}


def vocabulary(item: dict) -> set[str]:
    text = " ".join(strip_evidence_prefix(item.get(k) or "")[:400] for k in _FIELDS)
    plain = unicodedata.normalize("NFKD", text.lower())
    plain = "".join(c for c in plain if not unicodedata.combining(c))
    return {w[:_STEM] for w in re.findall(r"[a-z0-9][a-z0-9.\-]{3,}", plain) if w not in _STOP}


def actors(item: dict) -> set[str]:
    names = (e.strip() for e in item.get("entities") or [] if isinstance(e, str) and e.strip())
    return {ENTITY_ALIASES.get(e, e).casefold() for e in names}


def title_key(item: dict) -> str:
    return re.sub(r"\W+", " ", strip_evidence_prefix(item.get("title") or item.get("title_es") or "").casefold()).strip()


def days_apart(a: dict, b: dict) -> int | None:
    try:
        return abs((date.fromisoformat(a["_date"]) - date.fromisoformat(b["_date"])).days)
    except (KeyError, TypeError, ValueError):
        return None


class Similarity:
    """Parecido entre piezas de un mismo corpus (la semana)."""

    def __init__(self, corpus: list[dict]):
        self.total = max(2, len(corpus))
        self.freq = Counter(w for it in corpus for w in vocabulary(it))

    def _weight(self, words: set[str]) -> float:
        return sum(math.log(self.total / max(1, min(self.freq[w], self.total))) ** 2 for w in words)

    def score(self, a: dict, b: dict) -> float:
        wa, wb = vocabulary(a), vocabulary(b)
        shared = wa & wb
        norm = math.sqrt(self._weight(wa) * self._weight(wb))
        if len(shared) < MIN_SHARED or norm <= 0:
            return 0.0
        return self._weight(shared) / norm

    def same_topic(self, a: dict, b: dict) -> bool:
        key = title_key(a)
        if len(key.split()) >= 4 and key == title_key(b):
            return True  # el mismo titular otro día es la misma historia
        gap = days_apart(a, b)
        if gap is None or gap > 1:
            return False
        same_actor = bool(actors(a) & actors(b))
        same_theme = bool(a.get("strategic_theme")) and a.get("strategic_theme") == b.get("strategic_theme")
        if gap == 1:
            return same_actor and same_theme and self.score(a, b) >= NEXT_DAY_MIN
        needed = NO_ACTOR_MIN
        if same_actor:
            needed = SAME_ACTOR_AND_THEME_MIN if same_theme else SAME_ACTOR_MIN
        return self.score(a, b) >= needed


def merge_topics(items: list[dict], corpus: list[dict]) -> list[dict]:
    """Una ficha por hecho o debate. Firma la fuente de mayor tier.

    La nota es la mejor del grupo, ya con el techo de quien la obtuvo. Las demás fuentes quedan en `other_sources`.
    """
    sim = Similarity(corpus)
    leads: list[dict] = []
    for it in sorted(items, key=lambda x: (source_tier(x), -score_value(x))):
        lead = next((x for x in leads if sim.same_topic(x, it)), None)
        if lead is None:
            leads.append(dict(it))
            continue
        others = list(lead.get("other_sources") or [])
        if it.get("source") and it["source"] != lead.get("source") and it["source"] not in others:
            others.append(it["source"])
        lead["other_sources"] = others
        lead["merged_topics"] = lead.get("merged_topics", 0) + 1
        for key in ("score", "raw_score"):
            lead[key] = max(lead.get(key) or 0, it.get(key) or 0)
        lead["final_score"] = lead["score"]
    return leads
