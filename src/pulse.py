"""Pulso de la carrera y quién la mueve: los dos indicadores propios del radar.

Los dos salen SOLO de los datos del radar (señales publicadas y su relevancia),
no de fuentes externas. Miden intensidad de la conversación, no progreso hacia
la AGI: la interfaz lo dice así.

  - pulse_of      — 0-100: cuánta señal fuerte trae una edición.
  - pulse_block   — pulso de hoy + serie de las últimas ediciones + percentil.
  - movers        — actores con más empuje en las últimas ediciones y tendencia.
"""
from __future__ import annotations

from datetime import date, timedelta

from src.config import ENTITY_ALIASES

# Tope de señales por edición (MAX_SIGNALS en main): 12 señales de 100 = pulso 100.
PULSE_FULL_SIGNALS = 12
HISTORY_EDITIONS = 30   # ventana del percentil ("más intenso que el X %")
# Gráfico de calendario: 8 semanas de historia y 4 de futuro vacío, para que
# "hoy" quede a dos tercios del ancho y no pegado al borde derecho.
CHART_PAST_DAYS = 56
CHART_FUTURE_DAYS = 28
CHART_TICK_DAYS = 14
_MONTHS = {"es": ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"),
           "en": ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")}
# Estado del dia segun donde cae el pulso en su propio historico.
ALERT_FROM = 75       # mas intenso que el 75 % de las ediciones recientes
ACTIVE_FROM = 35
MIN_HISTORY = 10      # con menos ediciones el percentil no significa nada
MOVER_WINDOW = 5      # ediciones recientes (incluida la de hoy)
MAX_MOVERS = 6


def _signals(items: list[dict]) -> list[dict]:
    pool = [it for it in (items or []) if isinstance(it, dict)]
    judged = [it for it in pool if it.get("layer") == "signal"]
    return judged


def _score(it: dict) -> float:
    try:
        return max(0.0, min(100.0, float(it.get("final_score") or it.get("score") or 0)))
    except (TypeError, ValueError):
        return 0.0


def pulse_of(items: list[dict]) -> int:
    """Suma de la relevancia de las señales sobre el máximo posible, en 0-100."""
    total = sum(_score(it) for it in _signals(items))
    return int(round(min(100.0, total / PULSE_FULL_SIGNALS)))


def _day(value) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def pulse_block(history: list[dict], today_items: list[dict], today: str = "") -> dict:
    """Pulso de hoy con contexto: serie reciente y qué parte de ella queda por debajo.

    Las ediciones degradadas no cuentan: no pasaron el filtro y su pulso sería 0
    por un fallo técnico, no porque el día fuera tranquilo.

    La serie cubre las ediciones de las últimas CHART_PAST_DAYS (lo que pinta el
    gráfico); el percentil sigue usando solo las últimas HISTORY_EDITIONS.
    """
    good = [
        {"date": s.get("date", ""), "value": pulse_of(s.get("items") or [])}
        for s in history
        if isinstance(s, dict) and not s.get("degraded")
    ]
    value = pulse_of(today_items)
    past = [p["value"] for p in good[-(HISTORY_EDITIONS - 1):]]
    hotter_than = round(100 * sum(1 for v in past if v < value) / len(past)) if past else None
    end = _day(today)
    if end:
        start = end - timedelta(days=CHART_PAST_DAYS - 1)
        shown = [p for p in good if (_day(p["date"]) or start) >= start]
    else:
        shown = good[-(HISTORY_EDITIONS - 1):]
    return {
        "value": value,
        "series": shown + [{"date": today, "value": value}],
        "hotter_than": hotter_than,
        "editions": len(past),
    }


def _label(d: date, lang: str) -> str:
    m = _MONTHS[lang][d.month - 1]
    return f"{d.day} {m}" if lang == "es" else f"{m} {d.day}"


def pulse_chart(series: list[dict]) -> dict | None:
    """Posiciones (en % del ancho) para pintar la serie sobre un eje de calendario.

    Cada barra cae en su fecha, así que un día sin edición deja su hueco. El eje
    va de la primera barra (como mucho CHART_PAST_DAYS atrás) a CHART_FUTURE_DAYS
    después de hoy. Devuelve None si las fechas no son ISO (snapshots antiguos o
    de prueba): la plantilla pinta entonces las barras seguidas, como antes.
    """
    points = [(p, _day(p.get("date"))) for p in series or [] if isinstance(p, dict)]
    if not points or any(d is None for _, d in points):
        return None
    end = points[-1][1]
    first = max(min(d for _, d in points), end - timedelta(days=CHART_PAST_DAYS - 1))
    span = (end - first).days + 1 + CHART_FUTURE_DAYS
    width = 100.0 / span

    def pos(d: date) -> float:
        return round((d - first).days * width, 3)

    bars = [{"left": pos(d), "width": round(width, 3), "value": p.get("value", 0), "date": d.isoformat(),
             "now": d == end} for p, d in points if d >= first]
    ticks = []
    d = first
    while d <= end + timedelta(days=CHART_FUTURE_DAYS):
        if (end - d).days >= 4 or d >= end + timedelta(days=4):   # que no pisen la etiqueta de hoy
            left = pos(d)
            edge = "start" if left < 4 else "end" if left > 94 else ""
            ticks.append({"left": left, "edge": edge, "es": _label(d, "es"), "en": _label(d, "en")})
        d += timedelta(days=CHART_TICK_DAYS)
    return {
        "bars": bars,
        "ticks": ticks,
        "today": round(pos(end) + width / 2, 3),
        "future": round(pos(end) + width, 3),
        "future_days": CHART_FUTURE_DAYS,
    }


def _entity_weights(snapshots_items: list[list[dict]]) -> dict[str, float]:
    weights: dict[str, float] = {}
    for items in snapshots_items:
        for it in _signals(items):
            seen = set()
            for e in it.get("entities") or []:
                if not isinstance(e, str) or not e.strip():
                    continue
                name = ENTITY_ALIASES.get(e.strip(), e.strip())
                if name.lower() in seen:
                    continue
                seen.add(name.lower())
                weights[name] = weights.get(name, 0.0) + _score(it) / 100.0
    return weights


def movers(history: list[dict], today_items: list[dict]) -> list[dict]:
    """Actores con más peso en las últimas ediciones, con tendencia frente a las anteriores.

    Peso = suma de la relevancia de las señales donde aparece el actor. La
    tendencia compara la ventana reciente con la ventana anterior del mismo tamaño.
    """
    good = [s.get("items") or [] for s in history if isinstance(s, dict) and not s.get("degraded")]
    recent = good[-(MOVER_WINDOW - 1):] + [today_items or []]
    previous = good[-(2 * MOVER_WINDOW - 1):-(MOVER_WINDOW - 1)]
    now, before = _entity_weights(recent), _entity_weights(previous)
    if not now:
        return []
    top = sorted(now.items(), key=lambda kv: (-kv[1], kv[0]))[:MAX_MOVERS]
    peak = top[0][1] or 1.0
    out = []
    for name, w in top:
        prev = before.get(name, 0.0)
        if not previous:
            trend = "flat"
        elif prev == 0:
            trend = "new"
        elif w > prev * 1.2:
            trend = "up"
        elif w < prev * 0.8:
            trend = "down"
        else:
            trend = "flat"
        out.append({"entity": name, "weight": round(w, 2), "share": int(round(100 * w / peak)), "trend": trend})
    return out


def activity_from_pulse(block: dict, fallback: tuple[str, str]) -> tuple[str, str]:
    """Estado del dia alineado con el pulso: ALERTA / ACTIVO / TRANQUILO.

    Antes el estado salia de reglas propias (numero de señales >= 85) y podia
    decir ALERTA el mismo dia que el pulso quedaba por debajo de la media. Ahora
    es la posicion del pulso en su historico: ALERTA = cuartil alto, TRANQUILO =
    por debajo del 35 %. Sin historico suficiente se usa el estado anterior.
    """
    if not block or block.get("hotter_than") is None or block.get("editions", 0) < MIN_HISTORY:
        return fallback
    if block.get("value", 0) == 0:
        return "SIN SEÑAL", "quiet"
    pct = block["hotter_than"]
    if pct >= ALERT_FROM:
        return "ALERTA", "alert"
    if pct >= ACTIVE_FROM:
        return "ACTIVO", "active"
    return "TRANQUILO", "quiet"
