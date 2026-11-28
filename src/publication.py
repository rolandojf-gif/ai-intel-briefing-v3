"""Comprueba los ficheros públicos que identifican la edición diaria de análisis."""
from __future__ import annotations

import json
from pathlib import Path


def read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def reusable_snapshot(path: Path, day: str) -> dict:
    snap = read_json(path)
    if (snap.get("date") == day and not snap.get("degraded")
            and isinstance(snap.get("items"), list) and snap["items"]):
        return snap
    return {}


def incomplete_outputs(docs: Path, day: str) -> list[str]:
    missing = []
    markers = {
        "index.html": f'data-date="{day}"',
        f"d/{day}.html": f'<span class="here">{day}</span>',
        "archivo.html": f'href="d/{day}.html"',
        "weekly.html": f'→ {day}</b>',
    }
    for name, marker in markers.items():
        try:
            page = (docs / name).read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            page = ""
        if marker not in page or not page.rstrip().endswith("</html>"):
            missing.append(name)

    for name in (f"newtab/{day}.json", "newtab/latest.json"):
        feed = read_json(docs / name)
        if (feed.get("date") != day or feed.get("analysis_date") != day
                or feed.get("edition_type") != "analysis" or feed.get("degraded")
                or not isinstance(feed.get("items"), list)):
            missing.append(name)
    return missing
