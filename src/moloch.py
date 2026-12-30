"""Lectura del parte diario de MOLOCH.SH (data/parte.xml), la fuente Tier 0.

Cada ítem del parte trae en su descripción, en este orden: qué ha pasado y su
consecuencia, el motivo por el que entra en el parte, las fechas y la fuente con
su enlace (rss() en scripts/parte.mjs del repo moloch-sh). Aquí se separa.
"""
from __future__ import annotations

import re
from urllib.parse import urlsplit

HOST = "moloch-sh.netlify.app"
SOURCE = "MOLOCH.SH"

_REASON = re.compile(r"\s*Está en el parte porque\s+(.+?)\.(?=\s+(?:Publicado|Detectado) el\s|\s*$)", re.S)
_DETECTED = re.compile(r"[Dd]etectado el (\d{4}-\d{2}-\d{2})")
_PUBLISHED = re.compile(r"Publicado el (\d{4}-\d{2}-\d{2})")
_ORIGIN = re.compile(r"Fuente:\s+(.+?)\s+\((https?://[^\s)]+)\)")
_TAIL = re.compile(r"\s*(?:Está en el parte porque|Publicado el \d|Detectado el \d|Fuente:\s).*", re.S)
AA = {"source": "Artificial Analysis", "url": "https://artificialanalysis.ai"}


def is_moloch(url: str) -> bool:
    try:
        return (urlsplit(url or "").hostname or "").lower() == HOST
    except ValueError:
        return False


def parse_item(item: dict, guid: str, description: str) -> dict:
    """Completa un ítem ya leído por fetch_rss. Si el formato cambia, no se pierde.

    `uid` es la identidad del ítem: los enlaces del parte solo se distinguen por
    el fragmento (#modelos/…), que la deduplicación por URL ignora, y una misma
    ficha protagoniza noticias distintas.
    """
    text = " ".join((description or "").split())
    reason, origin = _REASON.search(text), _ORIGIN.search(text)
    detected, published = _DETECTED.search(text), _PUBLISHED.search(text)
    consequence = _TAIL.sub("", text).strip()
    motive = reason[1].strip() if reason else ""

    out = {**item, "uid": f"moloch:{guid or item.get('title', '')}"}
    out["consecuencia"] = consequence
    out["motivo"] = motive
    out["detected_on"] = detected[1] if detected else ""
    out["event_date"] = published[1] if published else ""
    if consequence:
        # Sin las URLs: la limpieza posterior las borraría dejando «Fuente: Epoch AI (».
        out["summary"] = consequence + (f" Está en el parte porque {motive}." if motive else "")
    related = []
    if origin:
        out["origin"] = {"name": origin[1], "url": origin[2]}
        if not is_moloch(origin[2]):
            related.append({"source": origin[1], "url": origin[2]})
    # Las cifras de Artificial Analysis se publican siempre citadas con enlace.
    if re.search(r"\bAA\b|Artificial Analysis", f"{item.get('title', '')} {text}") \
            and all(r["source"] != AA["source"] for r in related):
        related.append(dict(AA))
    if related:
        out["related"] = related
    return out


def complete_judgement(item: dict, llm: dict) -> dict:
    """Respaldo del juicio del LLM con lo que el parte ya trae.

    El titular del parte es un hecho medido con su fuente. Si el modelo no copia
    una cita literal, se usa ese titular en vez de publicar un dato propio como
    «Sin verificar».
    """
    quote = (llm.get("evidence_quote") or "").strip()
    fields = (item.get("title") or "", item.get("summary") or "")
    out = dict(llm)
    if len(quote) < 12 or not any(quote in f for f in fields):
        out["evidence_quote"], out["evidence_kind"] = fields[0], "reported"
    return out
