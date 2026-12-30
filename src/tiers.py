"""Tiers de fuente y calibración determinista del score, posterior al LLM.

El LLM juzga relevancia, no autoridad: antes de esto una nota de TechRadar y un
comunicado de un laboratorio llegaban igual a 100/100. Aquí se decide cuánto
puede puntuar como máximo cada pieza según quién la firma y si se pudo verificar.

  Tier 0    MOLOCH.SH: datos propios medidos                          sin techo
  Tier 1    fuente primaria (labs, evaluadores, cuentas oficiales)    sin techo
            con relevancia < 80 según el LLM                          84
  Tier 2    medios técnicos, análisis de referencia, directivos       85
  Tier 3    prensa generalista y agregadores                          74
  Sin verificar, sea cual sea el tier                                 55

El tier de cada fuente se declara en feeds/feeds.yaml (`tier`).
"""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from src.evidence import UNVERIFIED, is_recap_article, source_url

FEEDS = Path(__file__).resolve().parent.parent / "feeds" / "feeds.yaml"

TIER_CEILING = {0: 100, 1: 100, 2: 85, 3: 74}
UNVERIFIED_CEILING = 55
RECAP_CEILING = 70
# Ser fuente primaria no basta: un anuncio propio poco relevante queda por debajo
# de un buen análisis de tier 2. El tier 0 está exento.
MINOR_PRIMARY_CEILING = 84
MINOR_PRIMARY_BELOW = 80

# De 92 para arriba solo entra lo excepcional: fuente primaria, hecho atribuido
# o confirmado (no una hipótesis) y relevancia casi máxima según el LLM.
EXCEPTIONAL_FROM = 92
EXCEPTIONAL_MIN_LLM = 90
# Máximo aritmético de la fórmula: 0,85·100 + 0,15·100 + 12 de recencia. El tramo
# 92-112 se comprime en 92-100 para que lo excepcional no empate siempre a 100.
RAW_MAX = 112

# Una fuente sin tier declarado no puede colarse arriba.
DEFAULT_TIER = 3
# Nombres con tier decidido que no figuran tal cual en feeds.yaml.
EXTRA_TIERS = {"metr": 1, "hacker news": 2}


@lru_cache(maxsize=1)
def _configured() -> dict[str, tuple[int, tuple[str, ...]]]:
    cfg = yaml.safe_load(FEEDS.read_text(encoding="utf-8")) or {}
    out = {}
    for source in cfg.get("sources", []):
        tier = source.get("tier", DEFAULT_TIER)
        hosts = tuple(str(h).lower() for h in source.get("official_hosts") or [])
        out[source["name"].casefold()] = (tier if tier in TIER_CEILING else DEFAULT_TIER, hosts)
    return out


def source_tier(item: dict) -> int:
    """Tier de la fuente. Lo que manda es la configuración, no la URL ni el LLM.

    Única excepción: las búsquedas de Google News que mezclan la web de un lab
    con prensa ajena (DeepSeek, Zhipu, MiniMax). Ahí solo es primario lo que
    enlaza a los dominios oficiales declarados en `official_hosts`.
    """
    name = " ".join((item.get("source") or "").split()).casefold()
    tier, hosts = _configured().get(name, (EXTRA_TIERS.get(name, DEFAULT_TIER), ()))
    if hosts:
        host = (urlsplit(source_url(item)).hostname or "").lower()
        if any(host == h or host.endswith("." + h) for h in hosts):
            return 1
    return tier


def is_unverified(item: dict) -> bool:
    """La pieza lleva el aviso de que la fuente no permite verificar la conclusión."""
    if item.get("evidence_kind") == "unverified":
        return True
    texts = [item.get(k) or "" for k in ("so_what", "so_what_en", "why")]
    return any(notice.rstrip(".") in text for notice in UNVERIFIED for text in texts)


def is_exceptional(item: dict, tier: int) -> bool:
    return (tier <= 1 and item.get("evidence_kind") in {"confirmed", "reported"}
            and (item.get("llm_score") or 0) >= EXCEPTIONAL_MIN_LLM)


def calibrate(raw: float, item: dict) -> tuple[int, list[str]]:
    """Aplica los techos a la puntuación sin recortar. Devuelve (score, notas)."""
    tier = source_tier(item)
    score, notes = max(0.0, float(raw)), []

    def cap(limit: int, name: str) -> None:
        nonlocal score
        if score > limit:
            score = limit
            notes.append(f"{name}({limit})")

    if tier <= 1 and score > EXCEPTIONAL_FROM and is_exceptional(item, tier):
        span = (min(score, RAW_MAX) - EXCEPTIONAL_FROM) / (RAW_MAX - EXCEPTIONAL_FROM)
        score = EXCEPTIONAL_FROM + span * (100 - EXCEPTIONAL_FROM)
        notes.append("exceptional")
    elif tier <= 1:
        cap(EXCEPTIONAL_FROM - 1, "not_exceptional_cap")
    else:
        cap(TIER_CEILING[tier], f"tier{tier}_cap")
    if tier == 1 and item.get("llm_score") is not None and item["llm_score"] < MINOR_PRIMARY_BELOW:
        cap(MINOR_PRIMARY_CEILING, "minor_primary_cap")
    if is_recap_article(item):
        cap(RECAP_CEILING, "recap_cap")
    if is_unverified(item):
        cap(UNVERIFIED_CEILING, "unverified_cap")
    return int(round(score)), notes


_REASON = re.compile(r"recency\((\d+)\)-noise\((\d+)\)")


def _stored_raw(item: dict) -> float:
    """Puntuación sin recortar de una pieza guardada antes de existir los tiers."""
    parts = _REASON.search(item.get("ranking_reason") or "")
    llm, adjusted = item.get("llm_score"), item.get("adjusted_score")
    if parts and isinstance(llm, (int, float)) and isinstance(adjusted, (int, float)):
        return 0.85 * llm + 0.15 * adjusted + int(parts[1]) - int(parts[2])
    try:
        return float(item.get("final_score", item.get("score")) or 0)
    except (TypeError, ValueError):
        return 0.0


def recalibrate_snapshot(snapshot: dict) -> dict:
    """Copia de una edición antigua con la escala actual. El JSON no se toca.

    El semanal y el pulso comparan ediciones entre sí: mezclar días con y sin
    techos haría que toda edición nueva pareciera floja durante un mes.
    """
    items = snapshot.get("items")
    if not isinstance(items, list):
        return snapshot
    out, changed = [], False
    for it in items:
        if not isinstance(it, dict) or not it.get("source") or "source_tier" in it:
            out.append(it)
            continue
        raw = _stored_raw(it)
        score, _ = calibrate(raw, it)
        new = {**it, "source_tier": source_tier(it), "raw_score": round(raw, 1), "final_score": score, "score": score}
        if new.get("layer") == "signal" and is_unverified(new):
            new["layer"] = "context"
        out.append(new)
        changed = True
    if not changed:
        return snapshot
    scores = [it["score"] for it in out if isinstance(it, dict) and isinstance(it.get("score"), (int, float))]
    return {**snapshot, "items": out, "score_avg": round(sum(scores) / len(scores), 2) if scores else 0}
