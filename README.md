# ai-intel-briefing-v3

Daily AI intel briefing generator from RSS and X sources.

## Run

```bash
python -m src.main
```

Outputs:
- `docs/data/YYYY-MM-DD.json`
- `docs/index.html`
- `docs/weekly.html`

The Gemini model comes from `GEMINI_MODEL` (default `gemini-2.5-flash`). In the daily workflow it is a repository variable: Settings → Secrets and variables → Actions → Variables.

## Telegram

Cada mañana, tras el cron de las 05:32 (Madrid), el briefing (tesis + 7 señales) se envía a Telegram.

1. En Telegram, habla con [@BotFather](https://t.me/BotFather): `/newbot` → copia el token.
2. Abre el bot y mándale `/start`.
3. `https://api.telegram.org/bot<TOKEN>/getUpdates` → copia `chat.id`.
4. En el repo: Settings → Secrets and variables → Actions:
   - `TELEGRAM_BOT_TOKEN`
   - `TELEGRAM_CHAT_ID`

Sin esos secrets el paso se salta. Un `workflow_dispatch` también dispara el envío.

## Test

```bash
python -m unittest discover -s tests -v
```

## Product direction

The site is designed as a strategic radar, not a raw feed:
- Daily shows the lead signal, conviction, theme radar, entity momentum, filters, search, local saves, and shareable source snippets.
- Weekly shows trend momentum, narrative rotation, breakouts, new entrants, and source/entity concentration.
- Scoring prioritizes hard signals such as API availability, pricing, compute, capex, policy, and shipped model changes over promotional noise.

## Source tiers

Every source in `feeds/feeds.yaml` declares a `tier`. `src/tiers.py` applies hard ceilings after the LLM score:

| Tier | Sources | Ceiling |
|---|---|---|
| 0 | MOLOCH.SH daily brief (never dropped as noise) | none |
| 1 | Primary: labs, vendors, evaluators, official accounts | none, but 84 if LLM relevance is below 80, and 92+ needs a reported or confirmed fact with relevance of 90+ |
| 2 | Technical press, reference analysis, executives' personal accounts | 85 |
| 3 | General press and aggregators (default) | 74 |
| any | Source does not verify the conclusion | 55, never a signal |

The weekly Top 6 merges same-day items about the same fact or debate, plus the same announcement repeated the next day (`src/topics.py`), and keeps the best-tier source. Editions saved before the tiers existed are rescaled in memory; their JSON is not rewritten.

## X Sources (free)

X ingestion is API-free:
- first tries public RSS mirror (`https://xcancel.com`)
- mirror order: `X_RSS_MIRRORS`, then the verified defaults in `src/fetch_x.py`, then healthy instances
  discovered at run time from `status.d420.de` (hardcoded lists rot: the layer was dead for months)
- falls back to the FxTwitter public API, then to `r.jina.ai`, when no mirror answers
- reposts and replies are dropped; links point to `x.com` and images to `pbs.twimg.com`, never to the mirror

Supported source styles:
- user timeline (`type: x` + `username`)
- recent search (`type: x` + `query`)

Optional environment variables:
- `X_RSS_MIRRORS` (comma-separated mirror list, first healthy one is used)
- `X_MIRROR_DISCOVERY_DISABLE=1` (use only `X_RSS_MIRRORS` and the built-in defaults)
- `X_RSS_TIMEOUT_SECONDS` (default `12`)
- `X_CACHE_FILE` (path for persistent X cache; default `docs/data/YYYY-MM-DD.x_cache.json`)
- `X_CACHE_FORCE_REFRESH=1` (ignores cache for current run)
- `X_CACHE_DISABLE=1` (turns cache off)

Example:

```bash
X_RSS_MIRRORS=https://nitter.kareem.one,https://nitter.netbub.com
```
