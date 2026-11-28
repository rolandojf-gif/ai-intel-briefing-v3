from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import math
import re
from pathlib import Path
import requests

CACHE_FILE = Path("docs/data/market_cache.json")
TIMEOUT = 6
USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"

INVESTING_URLS = {
    "sp500": "https://www.investing.com/indices/us-spx-500-futures",
    "s&p futures": "https://www.investing.com/indices/us-spx-500-futures",
    "nasdaq": "https://www.investing.com/indices/nq-100-futures",
    "nasdaq f.": "https://www.investing.com/indices/nq-100-futures",
    "bitcoin": "https://www.investing.com/crypto/bitcoin/btc-usd",
    "ethereum": "https://www.investing.com/crypto/ethereum/eth-usd",
    "vix": "https://www.investing.com/indices/volatility-s-p-500",
    "brent": "https://www.investing.com/commodities/brent-oil",
    "NVDA": "https://www.investing.com/equities/nvidia-corp",
    "AMZN": "https://www.investing.com/equities/amazon-com-inc",
    "MSFT": "https://www.investing.com/equities/microsoft-corp",
    "AAPL": "https://www.investing.com/equities/apple-computer-inc",
    "ANT": "https://www.investing.com/equities/anthropic",
    "SMCI": "https://www.investing.com/equities/super-micro-computer",
    "TSM": "https://www.investing.com/equities/taiwan-semicond.manufacturing-co",
    "GOOGL": "https://www.investing.com/equities/google-inc",
    "ASML": "https://www.investing.com/equities/asml-holding",
    "PLTR": "https://www.investing.com/equities/palantir-technologies-inc",
}


def investing_url(key_or_ticker: str = "", label: str = "") -> str:
    """Devuelve la URL canónica en Investing.com para un índice, cripto o acción."""
    for raw in (key_or_ticker, label):
        s = (raw or "").strip()
        if not s:
            continue
        for candidate in (s, s.upper(), s.lower()):
            if candidate in INVESTING_URLS:
                return INVESTING_URLS[candidate]
    return ""


def _generate_sparkline(points: list[float], positive: bool = True, width: int = 100, height: int = 24) -> str:
    """Sparkline de la serie real. Sin puntos suficientes, nada: no se inventa curva."""
    if not points or len(points) < 2:
        return ""

    min_val, max_val = min(points), max(points)
    val_range = max_val - min_val if max_val != min_val else 1.0

    coords = []
    n = len(points)
    for i, p in enumerate(points):
        x = round((i / (n - 1)) * (width - 4) + 2, 1)
        y = round(height - 4 - ((p - min_val) / val_range) * (height - 8) + 2, 1)
        coords.append(f"{x},{y}")

    # Color por defecto para quien pinte el SVG sin CSS (NEXUS); la web lo
    # ajusta al tema con .spark.pos / .spark.neg.
    color = "#0E9F6E" if positive else "#C81E3A"
    cls = "pos" if positive else "neg"
    polyline = " ".join(coords)
    return f'<svg viewBox="0 0 {width} {height}" class="spark {cls}"><polyline fill="none" stroke="{color}" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" points="{polyline}"/></svg>'


def _finite(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _fetch_yahoo_quote(symbol: str) -> dict | None:
    """Obtiene el valor del ultimo cierre y la variacion diaria real respecto al cierre anterior."""
    try:
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval=1d&range=1mo"
        resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT)
        if resp.status_code != 200:
            return None
        data = resp.json()
        result = data.get("chart", {}).get("result", [{}])[0]
        meta = result.get("meta", {})
        
        quotes = result.get("indicators", {}).get("quote") or [{}]
        closes = quotes[0].get("close") or []
        current = closes[-1] if closes and _finite(closes[-1]) else meta.get("regularMarketPrice")
        if not _finite(current):
            return None
        # chartPreviousClose pertenece al comienzo de la ventana mensual.
        previous = meta.get("previousClose")
        if len(closes) >= 2 and _finite(closes[-1]) and _finite(closes[-2]):
            previous = closes[-2]
        change = (current - previous) / previous * 100 if _finite(previous) and previous > 0 else None
        return {
            "price": current,
            "change_pct": change,
            "sparkline_points": [v for v in closes[-14:] if _finite(v)],
        }
    except Exception:
        return None


def _fetch_coingecko(coin_id: str) -> dict | None:
    """Serie de 7 días de CoinGecko. Fallback si Yahoo no responde para crypto."""
    try:
        url = (
            f"https://api.coingecko.com/api/v3/coins/{coin_id}/market_chart"
            "?vs_currency=usd&days=7"
        )
        resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT)
        if resp.status_code != 200:
            return None
        raw_prices = resp.json().get("prices") or []
        samples = sorted((p[0], p[1]) for p in raw_prices if isinstance(p, list)
                         and len(p) >= 2 and _finite(p[0]) and _finite(p[1]))
        if not samples:
            return None
        stamp, last = samples[-1]
        hour_ms = 3_600_000
        target = stamp - 24 * hour_ms
        comparable = [(abs(ts - target), price) for ts, price in samples
                      if abs(ts - target) <= hour_ms / 2 and price > 0]
        previous = min(comparable)[1] if comparable else None
        change = (last - previous) / previous * 100 if previous is not None else None
        prices = [price for _, price in samples]
        step = max(1, len(prices) // 14)
        spark = prices[::step][:14]
        if spark[-1] != last:
            spark = spark + [last]
        return {
            "price": last,
            "change_pct": change,
            "sparkline_points": spark,
        }
    except Exception:
        return None


def _fetch_crypto(coin_id: str, yahoo_symbol: str) -> dict | None:
    """Yahoo primero (misma serie que el resto del panel); CoinGecko si falla."""
    return _fetch_yahoo_quote(yahoo_symbol) or _fetch_coingecko(coin_id)


def get_market_overview() -> dict:
    """Resumen macro y empresas IA para el panel lateral.

    Cuando una cotizacion no se puede obtener se marca `available: False` y NO se
    inventa un precio. Antes habia constantes de respaldo (NVDA a 128,50 con
    +2,45%) que se pintaban igual que un dato en vivo: el dia que Yahoo fallara,
    la pagina habria mostrado cotizaciones ficticias sin distinguirlas de las
    reales. Un hueco honesto informa; un precio inventado desinforma.
    """
    macro_targets = [
        {"key": "sp500", "label": "S&P Futures", "symbol": "ES=F"},
        {"key": "nasdaq", "label": "NASDAQ F.", "symbol": "NQ=F"},
        {"key": "bitcoin", "label": "Bitcoin", "symbol": "BTC-USD", "coingecko": "bitcoin"},
        {"key": "ethereum", "label": "Ethereum", "symbol": "ETH-USD", "coingecko": "ethereum"},
        {"key": "vix", "label": "VIX", "symbol": "^VIX"},
        {"key": "brent", "label": "Brent", "symbol": "BZ=F"},
    ]

    ai_companies = [
        {"name": "Anthropic (ANT)", "ticker": "ANT", "exchange": "NASDAQ", "logo": "https://www.google.com/s2/favicons?domain=anthropic.com&sz=64"},
        {"name": "NVIDIA Corp.", "ticker": "NVDA", "exchange": "NASDAQ", "logo": "https://www.google.com/s2/favicons?domain=nvidia.com&sz=64"},
        {"name": "Super Micro Comp.", "ticker": "SMCI", "exchange": "NASDAQ", "logo": "https://www.google.com/s2/favicons?domain=supermicro.com&sz=64"},
        {"name": "TSMC Ltd.", "ticker": "TSM", "exchange": "NYSE", "logo": "https://www.google.com/s2/favicons?domain=tsmc.com&sz=64"},
        {"name": "Microsoft Corp.", "ticker": "MSFT", "exchange": "NASDAQ", "logo": "https://www.google.com/s2/favicons?domain=microsoft.com&sz=64"},
        {"name": "Alphabet Inc.", "ticker": "GOOGL", "exchange": "NASDAQ", "logo": "https://www.google.com/s2/favicons?domain=google.com&sz=64"},
        {"name": "ASML Holding", "ticker": "ASML", "exchange": "NASDAQ", "logo": "https://www.google.com/s2/favicons?domain=asml.com&sz=64"},
        {"name": "Palantir Tech.", "ticker": "PLTR", "exchange": "NYSE", "logo": "https://www.google.com/s2/favicons?domain=palantir.com&sz=64"},
        {"name": "Amazon.com Inc.", "ticker": "AMZN", "exchange": "NASDAQ", "logo": "https://www.google.com/s2/favicons?domain=amazon.com&sz=64"},
        {"name": "Apple Inc.", "ticker": "AAPL", "exchange": "NASDAQ", "logo": "https://www.google.com/s2/favicons?domain=apple.com&sz=64"},
    ]

    NO_DATA = "s/d"

    def _build_macro(m: dict) -> dict:
        if m.get("coingecko"):
            q = _fetch_crypto(m["coingecko"], m["symbol"])
        else:
            q = _fetch_yahoo_quote(m["symbol"])

        url = investing_url(m["key"], m["label"])
        if not q:
            return {
                "label": m["label"],
                "price_str": NO_DATA,
                "change_str": "",
                "positive": True,
                "available": False,
                "sparkline_svg": "",
                "url": url,
            }

        price = q["price"]
        change = q["change_pct"]
        points = q.get("sparkline_points") or []
        is_pos = change is not None and change >= 0

        if price > 1000:
            formatted_price = f"{price:,.2f} US$"
        else:
            formatted_price = f"{price:.2f}"

        return {
            "label": m["label"],
            "price_str": formatted_price,
            "change_str": f"{change:+.2f}%" if change is not None else "",
            "positive": is_pos,
            "available": True,
            "sparkline_svg": _generate_sparkline(points, positive=is_pos),
            "sparkline_points": points,
            "url": url,
        }

    def _build_company(c: dict) -> dict:
        url = investing_url(c["ticker"], c["name"])
        q = _fetch_yahoo_quote(c["ticker"])
        if not q:
            return {
                "name": c["name"],
                "ticker": c["ticker"],
                "exchange": c["exchange"],
                "price_str": NO_DATA,
                "change_str": "",
                "positive": True,
                "available": False,
                "logo": c["logo"],
                "url": url,
            }

        change = q["change_pct"]
        return {
            "name": c["name"],
            "ticker": c["ticker"],
            "exchange": c["exchange"],
            "price_str": f"{q['price']:,.2f} US$",
            "change_str": f"{change:+.2f}%" if change is not None else "",
            "positive": change is not None and change >= 0,
            "available": True,
            "logo": c["logo"],
            "sparkline_points": q.get("sparkline_points") or [],
            "url": url,
        }

    with ThreadPoolExecutor(max_workers=8) as pool:
        macro_fut = [pool.submit(_build_macro, m) for m in macro_targets]
        comp_fut = [pool.submit(_build_company, c) for c in ai_companies]
        macro_items = [f.result() for f in macro_fut]
        company_items = [f.result() for f in comp_fut]

    quotes_ok = sum(1 for x in macro_items + company_items if x.get("available"))
    quotes_total = len(macro_items) + len(company_items)
    if quotes_ok < quotes_total:
        print(f"Mercado: {quotes_ok}/{quotes_total} cotizaciones disponibles; el resto se marca 's/d'.")

    return {
        "macro": macro_items,
        "companies": company_items,
        "quotes_ok": quotes_ok,
        "quotes_total": quotes_total,
    }
