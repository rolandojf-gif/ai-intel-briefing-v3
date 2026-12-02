"""Evidencia que puede comprobarse en el título o extracto recibido del feed."""
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


UNCERTAIN = re.compile(
    r"\b(may|might|could|would|rumou?rs?|appears? to|allegedly|unconfirmed|"
    r"podría\w*|quizá\w*|habría\w*|se especula|al parecer)\b|\?", re.I,
)
PROSPECTIVE = re.compile(
    r"^(?:[A-Z][\w.-]* ){1,5}to (?:publish|launch|release|approve|cut|ship|file|report)\b"
    r"|(?i:\b(?:will|plans? to|expected to|set to|planea|prevé|publicará[n]?|lanzará[n]?)\b)"
)
PENDING = re.compile(
    r"\b(no|not|never|false|debunked|denies|deny|denied|declines?|refuses?|if|will|plans?|expects?|"
    r"desmiente|desmentido|nunca|niega|prevé|planea|espera|si)\b|n['’]t\b", re.I,
)
RECAP_TITLE = re.compile(
    r"(?:[:—–-]\s*(?:a\s+|the\s+|full\s+|complete\s+)?(?:timeline|recap|roundup|explainer|cronolog[ií]a)\b"
    r"|\btimeline\s+of\b"
    r"|^timeline\s*:"
    r"|\b(?:everything|all|what)\s+we\s+know(?:\s+so\s+far)?\b"
    r"|\blive\s+(?:updates?|blog|coverage)\b"
    r"|\b(?:weekly|daily|monthly)\s+(?:roundup|recap|digest)\b)",
    re.I,
)
RECAP_URL_PATH = re.compile(
    r"(?:^|/|-)(?:a-timeline|timeline|live-updates|live-blog)(?:/|$|-)",
    re.I,
)


def is_recap_article(item) -> bool:
    """Detecta cronologías vivas y recopilatorios cuyo resumen RSS suele quedar congelado."""
    title = (item.get("title") or "").strip()
    if title and RECAP_TITLE.search(title):
        return True
    url = source_url(item)
    if url:
        try:
            if RECAP_URL_PATH.search(urlsplit(url).path):
                return True
        except ValueError:
            pass
    return False


def sentences(text):
    return re.split(r"(?<=[.!?])\s+", text)


def percentages_supported(text, quotes):
    """Una cifra porcentual publicada debe aparecer en al menos una de las citas."""
    def values(s):
        return {v.replace(",", ".") for v in re.findall(
            r"(?<![\d.,])(\d+(?:[.,]\d+)?)\s*(?:%|percent\b|per cent\b|por ciento\b)", s, re.I
        )}
    return values(text) <= values(" ".join(quotes))


PRIMARY_HOSTS = {
    "openai.com", "anthropic.com", "deepmind.google", "blog.google", "mistral.ai",
    "ai.meta.com", "x.ai", "together.ai", "deepseek.com", "api-docs.deepseek.com",
    "nvidianews.nvidia.com", "investor.nvidia.com", "blogs.nvidia.com",
    "pr.tsmc.com", "tsmc.com", "investor.asml.com", "asml.com",
    "blogs.microsoft.com", "news.microsoft.com",
    "press.aboutamazon.com", "aws.amazon.com", "apple.com",
    "alibabagroup.com", "home.alibabagroup.com", "alibabacloud.com", "qwenlm.github.io",
}


TRACKING_QUERY_KEYS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "gclid",
    "fbclid",
    "mc_cid",
    "mc_eid",
    "ref",
    "ref_src",
}


def canonical_url(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        return ""

    try:
        parsed = urlsplit(raw)
    except ValueError:
        return raw

    if not parsed.scheme or not parsed.netloc:
        return raw

    pairs = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if k.lower() not in TRACKING_QUERY_KEYS
    ]
    query = urlencode(pairs, doseq=True)
    path = parsed.path.rstrip("/") or "/"
    return urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), path, query, ""))


def source_url(item):
    url = item.get("url") or item.get("link") or ""
    try:
        parts = urlsplit(url)
        return url if parts.scheme in {"https", "http"} and parts.hostname else ""
    except ValueError:
        return ""


def source_evidence(item, quote):
    url = source_url(item)
    if not url or not isinstance(quote, str) or len(quote.strip()) < 12:
        return {}
    quote = quote.strip()
    if not any(quote in (item.get(field) or "") for field in ("title", "summary")):
        return {}
    return {"source": item.get("source", ""), "url": url, "quote": quote}


CUSTOMER_STORY_SECTIONS = {"customer-stories", "case-studies", "customer-story", "case-study"}


def primary_source(item):
    url = source_url(item)
    parts = urlsplit(url)
    host = (parts.hostname or "").removeprefix("www.")
    if CUSTOMER_STORY_SECTIONS.intersection(parts.path.lower().split("/")):
        # El proveedor atribuye resultados a un cliente en estas secciones.
        return False
    if host in PRIMARY_HOSTS:
        return True
    account = (item.get("source") or "").removeprefix("X @").lower()
    return (host in {"x.com", "twitter.com"} and account in {"openai", "anthropicai", "googledeepmind", "nvidia"}
            and parts.path.lower().startswith(f"/{account}/status/"))


LABELS = {
    "confirmed": ("Confirmado", "Confirmed"),
    "reported": ("Según la fuente", "Reported"),
    "inference": ("Inferencia", "Inference"),
    "speculation": ("Hipótesis", "Hypothesis"),
}


UNVERIFIED = ("La fuente disponible no permite verificar la conclusión.",
              "The available source does not verify the conclusion.")


def qualify_item(item, result):
    evidence = source_evidence(item, result.get("evidence_quote"))
    kind = result.get("evidence_kind")
    title = item.get("title") or ""
    source_title_es = (result.get("source_title_es") or "").strip()
    if not percentages_supported(source_title_es, [title]):
        source_title_es = ""
    recap = is_recap_article(item)
    if recap:
        # En cronologías y recopilatorios vivos el resumen RSS suele quedarse congelado
        # con un hecho antiguo; anclar siempre al titular real de la fuente.
        quote_in_title = bool(evidence and evidence["quote"] in title)
        evidence = source_evidence(item, title)
        item["title_es"], item["title_en"] = source_title_es or title, title
        item["power_shift"], item["power_shift_en"] = "", ""
        item["watch_next"], item["watch_next_en"] = "", ""
        if not quote_in_title:
            item["so_what"], item["so_what_en"] = "", ""
    # Si el extracto no cubre las cifras de ambos titulares, usar el título de
    # la fuente y su traducción. En ese caso la referencia debe ser ese título.
    headlines = " ".join(item.get(k) or "" for k in ("title_es", "title_en"))
    if evidence and not percentages_supported(headlines, [evidence["quote"]]):
        evidence = source_evidence(item, title)
        item["title_es"], item["title_en"] = source_title_es or title, title
    if not evidence or kind not in LABELS:
        item.update(evidence={}, evidence_kind="unverified",
                    title_es=f"Sin verificar · {source_title_es or title}", title_en=f"Unverified · {title}",
                    so_what=UNVERIFIED[0], so_what_en=UNVERIFIED[1],
                    power_shift="", power_shift_en="", watch_next="", watch_next_en="")
    else:
        summary = "" if recap else (item.get("summary") or "")
        # Una cautela en otra frase (p. ej., el aviso legal de una OPV)
        # no invalida el acto documentado. Conserva el contexto que rodea la cita.
        context = [sentences(title)[0], sentences(summary)[0], evidence["quote"]]
        context.extend(s for s in sentences(summary) + sentences(title) if evidence["quote"] in s)
        uncertain = any(UNCERTAIN.search(text) for text in context)
        # Un acto ya documentado puede compartir frase con otro futuro:
        # la OPV tiene precio hoy, aunque la cotización empiece mañana.
        prospective = PROSPECTIVE.search(evidence["quote"])
        if uncertain or prospective:
            kind = "speculation"
        elif kind == "confirmed" and (recap or not primary_source(item)):
            kind = "reported"
        item.update(evidence=evidence, evidence_kind=kind)
        for idx, lang in enumerate(("es", "en")):
            key = f"title_{lang}"
            headline = item.get(key) or title
            if (kind == "speculation" and not (UNCERTAIN.search(headline) or PROSPECTIVE.search(headline))
                    and (UNCERTAIN.search(title) or PROSPECTIVE.search(title))):
                # Una traducción categórica puede incluso cambiar el verbo (planificar → lanzar).
                headline = (source_title_es or title) if lang == "es" else title
            item[key] = f"{LABELS[kind][idx]} · {headline}"
            suffix = "" if lang == "es" else "_en"
            for field in ("so_what", "power_shift"):
                key = field + suffix
                if field == "power_shift" and kind in {"inference", "speculation"}:
                    item[key] = ""
                elif item.get(key) and not percentages_supported(item[key], [evidence["quote"]]):
                    item[key] = UNVERIFIED[idx] if field == "so_what" else ""
                elif item.get(key):
                    item[key] = f"{LABELS['inference'][idx]} · {item[key]}"
    translation = result.get("measurement_es") or ""
    original = result.get("measurement_original") or ""
    if translation and original:
        item["measurement_translation"] = {"original": original, "es": translation}
    item["why"] = item["so_what"]


# Prefer explicit measurement units; a model version or a percentage alone is ambiguous.
_MEASUREMENT = re.compile(
    r"\b\d+(?:[.,]\d+)?\s*(?:tokens?/s(?:ec(?:ond)?)?|tokens? per second|ms|milliseconds?|milisegundos)\b", re.I,
)
_RANK = re.compile(r"(?:\brank(?:ed)?\s+#?|\bpuesto\s+|\bclimbed to\s+#?)\d+\b", re.I)
_PERCENT = re.compile(r"\b\d+(?:[.,]\d+)?\s*(?:%|percent\b|por ciento\b)", re.I)
_TEST_CONTEXT = re.compile(
    r"\b(?:accuracy|precision|recall|Elo|success rate|error rate|throughput|latency|benchmarks?|"
    r"tests?|tasa de éxito|tasa de error|latencia|pruebas?|precisión)\b", re.I,
)
_FINANCIAL = re.compile(
    r"\b(?:share price|stock price|shareholder|revenue|earnings|market share|valuation|"
    r"cotización|precio de la acción|cuota de mercado|ingresos|valoración)\b", re.I,
)


def measurement_context(item):
    """Una frase original completa que documente una medida. No calcular ni traducir cifras."""
    evidence = item.get("evidence") or {}
    quote = evidence.get("quote", "")
    if "evidence" in item and (not quote or not source_evidence(item, quote)):
        return None
    for field in ("summary", "title"):
        for sentence in sentences(item.get(field) or ""):
            # En el contrato actual la cifra debe pertenecer a la cita validada.
            # Recuperar la frase completa conserva «hasta», el comparador y las condiciones.
            cited = sentence
            if quote and sentence not in quote:
                if quote not in sentence:
                    continue
                cited = quote
            if _FINANCIAL.search(sentence):
                continue
            if _MEASUREMENT.search(cited) or ((_PERCENT.search(cited) or _RANK.search(cited))
                                               and _TEST_CONTEXT.search(sentence)):
                citation = source_evidence(item, sentence)
                if not citation:
                    return None
                translation = item.get("measurement_translation") or {}
                if translation.get("original") == sentence and translation.get("es"):
                    def numbers(text):
                        return [v.replace(",", ".") for v in re.findall(r"\d+(?:[.,]\d+)*", text)]
                    if numbers(sentence) == numbers(translation["es"]):
                        citation["es"] = translation["es"]
                return citation
    return None
