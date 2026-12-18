"""Városspecifikáció betöltése: ``cities/<város>/research/spec.json``.

A specifikáció tartalma (kulcsonként, mind opcionális, kivéve ``name``):

- ``name`` / ``slug``: a város neve és a fájlnév-előtag (``szekesfehervar``).
- ``raw_dir``: a nyers adatok mappája (``data/raw/<...>``); ``docs_prefix``: a docs-fájlok előtagja.
- ``osm``: ``area_name`` + ``admin_level`` (a közigazgatási határ), ``bbox`` (S,W,N,E).
- ``wiki``: ``lang`` és ``ua`` a Wikipédia-lekérésekhez.
- ``year``: ``lo``/``hi``/``boundary`` – az évszám-kinyerés tartománya.
- ``gazetteer``, ``catalog``, ``download``, ``rail``, ``landmarks``: a parancsok saját adatai.

A történeti szabályok és évbecslések itt (vagy a városi adapterben) maradnak, a közös kód nem
tartalmaz városi adatot.
"""

from __future__ import annotations

import json
from pathlib import Path

CITIES_DIR = Path(__file__).resolve().parents[2] / "cities"
TOOLS_DIR = Path(__file__).resolve().parent.parent


def available() -> list[str]:
    return sorted(p.parents[1].name for p in CITIES_DIR.glob("*/research/spec.json"))


def load(city: str) -> dict:
    path = CITIES_DIR / city / "research" / "spec.json"
    if city not in available():
        raise SystemExit(f"Ismeretlen város: {city}")
    spec = json.loads(path.read_text(encoding="utf-8"))
    spec.setdefault("slug", city)
    return spec
