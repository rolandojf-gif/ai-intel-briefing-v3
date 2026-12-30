"""Publica NEXUS NEWTAB diariamente sin duplicar análisis de Gemini.

Gemini: todos los días (desde 2026-11-16) reutilizando src.main, así la web y
NEXUS tienen análisis completo a diario. GEMINI_ALTERNATE=1 vuelve al calendario
de días alternos (anclaje 2026-10-10) para reducir el coste a la mitad.
RSS: solo en ejecuciones manuales sin Gemini o en modo alterno; no invoca al LLM.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit, urlunsplit

import yaml

from src.publication import incomplete_outputs, reusable_snapshot

ANCHOR = date(2026, 10, 10)  # día de análisis Gemini existente
DATA = Path('docs/data')
NEWTAB = Path('docs/newtab')
FEEDS = Path('feeds/feeds.yaml')
MAX_RSS_ITEMS = 24
RECENT_HOURS = 72


def gemini_day(day: date) -> bool:
    """Gemini cada día; con GEMINI_ALTERNATE=1, calendario alterno continuo
    (no se reinicia los lunes ni cada mes)."""
    if os.getenv('GEMINI_ALTERNATE', '0').strip() != '1':
        return True
    return (day - ANCHOR).days % 2 == 0


def atomic_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(path)


def _clean_newtab_payload(data: dict) -> dict:
    """Limpia prefijos repetitivos de certeza (Según la fuente ·, Confirmado ·, Inferencia ·) para NEXUS DAILY."""
    from src.render import strip_evidence_prefix
    out = dict(data)
    items = out.get('items')
    if isinstance(items, list):
        cleaned_items = []
        for raw in items:
            if not isinstance(raw, dict):
                cleaned_items.append(raw)
                continue
            it = dict(raw)
            for field in ('title_es', 'title_en', 'so_what', 'so_what_en', 'why', 'power_shift', 'power_shift_en'):
                if isinstance(it.get(field), str) and it[field]:
                    it[field] = strip_evidence_prefix(it[field])
            cleaned_items.append(it)
        out['items'] = cleaned_items
    br = out.get('briefing')
    if isinstance(br, dict):
        cbr = dict(br)
        for field in ('thesis', 'thesis_en'):
            if isinstance(cbr.get(field), str) and cbr[field]:
                cbr[field] = strip_evidence_prefix(cbr[field])
        for field in ('signals', 'signals_en'):
            if isinstance(cbr.get(field), list):
                cbr[field] = [strip_evidence_prefix(s) if isinstance(s, str) else s for s in cbr[field]]
        out['briefing'] = cbr
    return out


def publish(data: dict) -> None:
    # Registro preciso de publicación; cron usa Europe/Madrid, los datos ISO son UTC.
    data = {**_clean_newtab_payload(data), 'generated_at': datetime.now(timezone.utc).isoformat()}
    day = data['date']
    atomic_json(NEWTAB / f'{day}.json', data)
    atomic_json(NEWTAB / 'latest.json', data)
    print(f'NEXUS: {data["edition_type"]} -> {NEWTAB / "latest.json"}')


def publish_analysis(day: date) -> dict:
    path = DATA / f'{day.isoformat()}.json'
    source = json.loads(path.read_text(encoding='utf-8'))
    if source.get('date') != day.isoformat():
        raise ValueError(f'El JSON de análisis no corresponde al {day.isoformat()}')
    source['edition_type'] = 'analysis'
    source['analysis_date'] = source['date']
    publish(source)
    return source


def last_analysis() -> dict | None:
    for path in sorted(DATA.glob('????-??-??.json'), reverse=True):
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
            if data.get('items') and data.get('briefing'):
                return data
        except (OSError, ValueError, TypeError):
            continue
    return None


def url_key(url: str) -> str:
    try:
        parts = urlsplit(url)
        if parts.scheme not in ('http', 'https') or not parts.netloc:
            return ''
        return urlunsplit((parts.scheme.lower(), parts.netloc.lower().removeprefix('www.'), parts.path.rstrip('/'), '', ''))
    except ValueError:
        return ''


def title_key(title: str) -> str:
    return re.sub(r'[^a-z0-9]+', ' ', title.casefold()).strip()[:150]


def previously_seen(day: date, days: int = 5) -> tuple[set[str], set[str]]:
    urls, titles = set(), set()
    for offset in range(1, days + 1):
        stamp = (day - timedelta(days=offset)).isoformat()
        for path in (DATA / f'{stamp}.json', NEWTAB / f'{stamp}.json'):
            try:
                items = json.loads(path.read_text(encoding='utf-8')).get('items', [])
            except (OSError, ValueError, TypeError):
                continue
            for item in items:
                key = item.get('uid') or url_key(item.get('link') or item.get('url') or '')
                if key:
                    urls.add(key)
                key = title_key(item.get('title') or '')
                if key:
                    titles.add(key)
    return urls, titles


def theme_for(item: dict) -> str:
    text = f"{item.get('title', '')} {item.get('summary', '')}".casefold()
    if any(term in text for term in ('agent', 'codex', 'automation', 'mcp', 'cursor')):
        return 'agents_automation'
    if any(term in text for term in ('china', 'chinese', 'huawei', 'deepseek', 'qwen', 'alibaba')):
        return 'china_stack'
    if any(term in text for term in ('chip', 'gpu', 'nvidia', 'datacenter', 'data center', 'tsmc')):
        return 'compute_chips_dc'
    if any(term in text for term in ('pricing', 'price', 'cost', 'revenue', 'capex', 'funding')):
        return 'model_economics'
    if any(term in text for term in ('regulation', 'tariff', 'sanction', 'export control')):
        return 'geopolitics_power'
    return 'frontier_capability'


def select_new(items: list[dict], day: date, *, now: datetime | None = None, seen: tuple[set[str], set[str]] | None = None) -> list[dict]:
    """Novedades con enlaces reales, sin duplicados ni posts antiguos."""
    from src.score import score_item
    from src.tiers import calibrate, source_tier
    from email.utils import parsedate_to_datetime

    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    known_urls, known_titles = seen if seen is not None else previously_seen(day)
    chosen = []
    for item in items:
        url = (item.get('link') or '').strip()
        title = (item.get('title') or '').strip()
        key = item.get('uid') or url_key(url)
        title_id = title_key(title)
        tier = source_tier(item)
        if not (key and title_id) or key in known_urls or title_id in known_titles:
            continue
        published = item.get('published')
        if published:
            try:
                ts = datetime.fromisoformat(str(published).replace('Z', '+00:00'))
            except ValueError:
                try:
                    ts = parsedate_to_datetime(published)
                except (TypeError, ValueError, IndexError):
                    continue
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            elapsed = now - ts.astimezone(timezone.utc)
            if elapsed > timedelta(hours=RECENT_HOURS) or elapsed < -timedelta(hours=6):
                continue
        else:
            # Sin fecha fiable no se puede afirmar que una noticia sea nueva.
            continue
        scored = score_item(title, item.get('summary') or '', item.get('source') or '')
        score = int(scored.get('score') or 0)
        if score < 30 and tier != 0:
            continue
        score, _ = calibrate(score, item)
        chosen.append({
            'title': title,
            'link': url,
            'published': published,
            'summary': item.get('summary') or '',
            'image_url': item.get('image_url') or '',
            'source': item.get('source') or 'RSS',
            'source_tier': tier,
            **{k: item[k] for k in ('uid', 'consecuencia', 'motivo', 'origin', 'related') if k in item},
            'final_score': score,
            'score': score,
            'strategic_theme': theme_for(item),
            'verdict': 'rss',
            'layer': 'rss',
            'analysis_type': 'heuristic',
        })
        known_urls.add(key)
        known_titles.add(title_id)
    chosen.sort(key=lambda it: (it['source_tier'] == 0, it['final_score'], it.get('published') or ''), reverse=True)
    return chosen[:MAX_RSS_ITEMS]


def collect_rss() -> list[dict]:
    from concurrent.futures import ThreadPoolExecutor
    from src.fetch import fetch_rss

    config = yaml.safe_load(FEEDS.read_text(encoding='utf-8'))
    rss_feeds = [
        feed for feed in config.get('sources', [])
        if feed.get('type') == 'rss' and feed.get('url')
    ]
    if not rss_feeds:
        return []

    def _one(feed: dict) -> list[dict]:
        limit = min(int(feed.get('limit') or 8), 12)
        name = feed.get('name') or 'RSS'
        fetched = fetch_rss(feed['url'], limit=limit, quiet=True)
        for item in fetched:
            item['source'] = name
        return fetched

    items = []
    workers = min(8, len(rss_feeds))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for batch in pool.map(_one, rss_feeds):
            items.extend(batch)
    return items


def add_images(items: list[dict]) -> list[dict]:
    """og:image solo para los items elegidos; el ingest ya no lo pide por entrada."""
    from src.fetch import enrich_items_with_images
    return enrich_items_with_images(items)


def publish_rss(day: date) -> bool:
    chosen = select_new(collect_rss(), day)
    if not chosen:
        print('NEXUS: sin novedades RSS verificables; se mantiene la última edición (no se finge una nueva).')
        return False
    chosen = add_images(chosen)
    last = last_analysis()
    analysis_date = last.get('date') if last else None
    previous_thesis = (last or {}).get('briefing', {}).get('thesis') or ''
    result = {
        'date': day.isoformat(),
        'edition_type': 'rss',
        'analysis_date': analysis_date,
        'briefing': {'thesis': previous_thesis, 'signals': [], 'risks': [], 'watch': []},
        'counts': {'rss': len(chosen), 'signal': 0, 'context': 0},
        'items': chosen,
        'x_layer': {'status': 'disabled'},
        'source_health': {},
        'degraded': False,
    }
    publish(result)
    return True


def already_published(day: date, analysis: bool) -> bool:
    stamp = day.isoformat()
    if analysis:
        return bool(reusable_snapshot(DATA / f'{stamp}.json', stamp)) and not incomplete_outputs(DATA.parent, stamp)
    return (NEWTAB / f'{stamp}.json').exists()


def rebuild_analysis(day: date, snapshot: dict) -> None:
    from src.main import write_web_edition
    from src.memory import load_history

    from src.tiers import recalibrate_snapshot

    stamp = day.isoformat()
    snapshot = recalibrate_snapshot(snapshot)
    # El pulso se recalcula con el código actual: un cambio en el gráfico se
    # ve al reconstruir, sin volver a pagar el análisis de Gemini.
    try:
        from src.pulse import HISTORY_EDITIONS, pulse_block
        long_history = load_history(DATA, today=stamp, days=HISTORY_EDITIONS + 10)
        # Solo en memoria: el JSON del análisis no se toca al reintentar.
        snapshot = {**snapshot, 'pulse': pulse_block(long_history, snapshot['items'], stamp)}
    except Exception as exc:  # el pulso es accesorio: nunca frena la publicación
        print(f'NEXUS: no se pudo recalcular el pulso ({exc}); se usa el guardado.')
    history = load_history(DATA, today=stamp, days=10)
    write_web_edition(snapshot['items'], snapshot, history)
    publish_analysis(day)


def run(day: date, mode: str = 'auto') -> None:
    if mode not in ('auto', 'gemini', 'rss'):
        raise ValueError(f'Modo no válido: {mode}')
    scheduled = os.getenv('GITHUB_EVENT_NAME') == 'schedule' or os.getenv('FROM_SCHEDULER') == '1'
    # Ejecución manual: como antes, Gemini por defecto, pero opción sin coste.
    if mode == 'auto' and os.getenv('GITHUB_EVENT_NAME') == 'workflow_dispatch':
        analysis = os.getenv('FORCE_GEMINI', '1').strip() != '0'
    else:
        analysis = gemini_day(day) if mode == 'auto' else mode == 'gemini'
    stamp = day.isoformat()
    retry = mode == 'auto' and scheduled and os.getenv('FORCE_GEMINI_REFRESH') != '1'
    restored = os.getenv('RADAR_SNAPSHOT_RESTORED') == 'true'
    # Reconstruir la web desde el análisis ya guardado (cambios de diseño), sin Gemini.
    if os.getenv('REBUILD_ONLY') == '1':
        snapshot = reusable_snapshot(DATA / f'{stamp}.json', stamp)
        if not snapshot:
            raise RuntimeError(f'No hay análisis guardado del {stamp} que reconstruir.')
        print(f'NEXUS: reconstruyendo la web del {stamp} desde el análisis guardado (sin Gemini).')
        rebuild_analysis(day, snapshot)
        missing = incomplete_outputs(DATA.parent, stamp)
        if missing:
            raise RuntimeError(f'Publicación incompleta del {stamp}: {", ".join(missing)}')
        return
    if retry and not restored and already_published(day, analysis):
        print(f'NEXUS: la edición del {stamp} ya está publicada.')
        return
    if analysis:
        snapshot = reusable_snapshot(DATA / f'{stamp}.json', stamp) if retry else {}
        if snapshot:
            print(f'NEXUS: reconstruyendo la publicación del {stamp} desde el JSON guardado.')
            rebuild_analysis(day, snapshot)
        else:
            print(f'NEXUS: {stamp} edición con Gemini')
            from src.main import main
            main()
            # Los días degradados salen con aviso y quedan fuera del archivo.
            if publish_analysis(day).get('degraded'):
                return
        missing = incomplete_outputs(DATA.parent, stamp)
        if missing:
            raise RuntimeError(f'Publicación incompleta del {stamp}: {", ".join(missing)}')
    else:
        print(f'NEXUS: {day.isoformat()} edición RSS sin Gemini')
        try:
            publish_rss(day)
        finally:
            # Mercado se refresca incluso cuando no hay novedades RSS.
            # Una caída de mercado nunca sustituye la edición anterior.
            from src.newtab_market import refresh_market
            refresh_market()


def main() -> None:
    from src.config import radar_today
    parser = argparse.ArgumentParser()
    parser.add_argument('--mode', choices=['auto', 'gemini', 'rss'], default='auto')
    args = parser.parse_args()
    run(radar_today(), args.mode)


if __name__ == '__main__':
    main()
