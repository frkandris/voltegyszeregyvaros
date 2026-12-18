"""Történeti térképek nyers katalógusa: Wikimedia Commons (kategóriák + kulcsszavas keresés) és a
Hungaricana Térképtár (csak nyilvános oldalak, bejelentkezés nélkül).

A városi kifejezések a spec ``catalog`` szakaszából jönnek:

- ``commons_categories``: Commons-kategóriák (fájltagok);
- ``commons_queries``: kulcsszavas Commons-keresések;
- ``hungaricana_queries``: Térképtár-keresések (a rekordoldalról az év, méretarány, jelzet);
- ``image_ext``: a képfájl-kiterjesztések (alapból jpg/png/tif/gif);
- ``hungaricana_license``: a Hungaricana-tételek licencszövege.

Az évszám-kinyerés tartományát a spec ``year`` kulcsa adja (``lo``/``hi``/``boundary``).
Egy tétel egy térkép; a kimenet JSON-lista, ebből a városi építő (pl. ``szfv_maps_build.py``)
írja a ``docs/<város>-terkepek.csv``-t. Kérésenként 1–2 s szünet (a szerverek kímélése).
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from . import commons, hungaricana, web

DEFAULT_IMAGE_EXT = r"\.(jpe?g|png|tiff?|gif)$"


def year_of(*texts: str, lo: int = 1200, hi: int = 2029, boundary: str = "word") -> int | None:
    """Az első ``lo``–``hi`` közé eső négyjegyű évszám a szövegekből (sorrendben).

    ``boundary="word"``: ``\\b``-határos szám (a betű/aláhúzás melletti nem számít);
    ``"digit"``: a számjegyek határoznak (``x1888`` is találat)."""
    rx = r"\b(\d{4})\b" if boundary == "word" else r"(?<!\d)(\d{4})(?!\d)"
    for t in texts:
        for m in re.finditer(rx, t or ""):
            y = int(m.group(1))
            if lo <= y <= hi:
                return y
    return None


def spec_year_of(spec: dict, *texts: str) -> int | None:
    y = spec.get("year", {})
    return year_of(*texts, lo=y.get("lo", 1200), hi=y.get("hi", 2029),
                   boundary=y.get("boundary", "word"))


def collect(
    spec: dict,
    out: Path,
    with_records: bool = True,
    client: web.Client | None = None,
    log=lambda *a: print(*a, file=sys.stderr),
) -> list[dict]:
    cat = spec["catalog"]
    items: dict[str, dict] = {}

    titles: set[str] = set()
    for c in cat.get("commons_categories", []):
        try:
            titles.update(commons.category(c, client=client))
        except Exception as e:  # noqa: BLE001
            log("commons cat hiba", c, e)
    for q in cat.get("commons_queries", []):
        try:
            titles.update(commons.search(q, 50, client=client))
        except Exception as e:  # noqa: BLE001
            log("commons search hiba", q, e)
    ext = re.compile(cat.get("image_ext", DEFAULT_IMAGE_EXT), re.I)
    titles = {t for t in titles if ext.search(t)}
    info = commons.info(sorted(titles), client=client)
    for t, i in info.items():
        items["cmn-" + str(i["pageid"])] = {
            "id": "cmn-" + str(i["pageid"]),
            "title": t.removeprefix("File:"),
            "source": "Wikimedia Commons",
            "url": i["page"],
            "image": i["thumb"] or i["url"],
            "license": i["license"],
            "year": spec_year_of(spec, i["date"], t, i["desc"]),
            "author": i["artist"][:120],
            "size": f"{i['width']}×{i['height']} px",
            "desc": i["desc"],
        }
    log("commons:", len(info))

    hits: dict[str, dict] = {}
    for q in cat.get("hungaricana_queries", []):
        try:
            for h in hungaricana.search(q, client=client):
                hits.setdefault(h["key"], h)
        except Exception as e:  # noqa: BLE001
            log("hungaricana hiba", q, e)
    log("hungaricana:", len(hits))
    for key, h in hits.items():
        rec = {}
        if with_records:
            try:
                rec = hungaricana.record(key, client=client)
            except Exception as e:  # noqa: BLE001
                log("rekord hiba", key, e)
        coll = key.split("/")[0]
        items["hg-" + key.replace("/", "-")] = {
            "id": "hg-" + key.replace("/", "-"),
            "title": rec.get("Főcím") or h["title"],
            "source": "Hungaricana " + coll,
            "url": h["url"],
            "image": (hungaricana.HG_THUMB + h["ecw"]) if h["ecw"] else "",
            "license": cat.get("hungaricana_license", "nyilvános megtekintés"),
            "year": spec_year_of(
                spec,
                rec.get("Keletkezés éve", ""),
                rec.get("Kiadó", ""),
                rec.get("Dátum", ""),
                h["title"],
            ),
            "author": rec.get("Készítő", "") or rec.get("Szerző", ""),
            "size": rec.get("Méretarány", ""),
            "desc": (rec.get("Tartalmi leírás", "") or rec.get("Tárgy", ""))[:400],
            "jelzet": rec.get("Jelzet", ""),
            "ecw": h["ecw"],
        }
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    rows = list(items.values())
    out.write_text(json.dumps(rows, ensure_ascii=False, indent=1))
    log(f"{len(items)} tétel → {out}")
    return rows
