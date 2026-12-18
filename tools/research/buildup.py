"""A beépülés-idősor (területenként: középpont, sugár, üres/beépült év, bizonyító térkép) közös
ellenőrzői és CSV-írója.

A megnézett térképek jegyzőkönyve (a soronkénti megfigyelések: ``ROWS`` / ``OBS`` táblázat) városi
adat: a városi építő (``szfv_maps_build.py``, ``sydney_beepules_build.py``) tartja. Itt csak az
ellenőrzések és az írás van, amit mindkét város ugyanúgy végez:

- az üres év kisebb legyen, mint a kész év;
- a pont a határ befoglaló téglalapjában legyen (vagy közel a gazetteer megfelelő pontjához);
- minden bizonyító térkép szerepeljen a megnézettek között;
- a CSV írása (``None`` → üres cella) és a megnézett térképek jelölése a katalógus-CSV-ben.
"""

from __future__ import annotations

import csv

from .geo import dist_m


def year_order_ok(empty, built) -> bool:
    """Igaz, ha nincs ellentmondás: az üres év (ha van) kisebb a kész évnél."""
    if empty in (None, "") or built in (None, ""):
        return True
    return float(empty) < float(built)


def in_bbox(lat: float, lon: float, bbox: tuple[float, float, float, float]) -> bool:
    """``bbox`` = (dél, nyugat, észak, kelet)."""
    return bbox[0] <= lat <= bbox[2] and bbox[1] <= lon <= bbox[3]


def missing_evidence(evidence: str, viewed: set[str], sep: str = ";") -> list[str]:
    return [e for e in evidence.split(sep) if e not in viewed]


def gazetteer_distance(
    name: str, lat: float, lon: float, gaz: dict[str, tuple[float, float]], max_m: float = 2500
) -> float | None:
    """A sor nevének első tagja (zárójel, perjel, kötőjel előtt) szerinti gazetteer-ponttól mért
    távolság, ha az ``max_m``-nél nagyobb; különben ``None``."""
    key = name.split(" (")[0].split(" /")[0].split(" –")[0].replace(" városmag", "").strip()
    if key in gaz:
        d = dist_m(gaz[key], (lat, lon))
        if d > max_m:
            return d
    return None


def load_gazetteer_points(path: str) -> dict[str, tuple[float, float]]:
    import json

    with open(path, encoding="utf-8") as f:
        return {r["name"]: (r["lat"], r["lon"]) for r in json.load(f)}


def write_csv(path, header: list[str], rows, encoding: str | None = None) -> None:
    """CSV-írás (``None`` → üres cella)."""
    with open(path, "w", encoding=encoding, newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        for r in rows:
            w.writerow(["" if v is None else v for v in r])


def mark_viewed(catalog_csv: str, notes: dict[str, str]) -> int:
    """A katalógus-CSV ``analysed`` = igen és ``note`` oszlopát tölti a megnézett térképekre;
    a megjelölt sorok számát adja."""
    with open(catalog_csv, encoding="utf-8") as f:
        cat = list(csv.DictReader(f))
    for r in cat:
        if r["id"] in notes:
            r["analysed"], r["note"] = "igen", notes[r["id"]]
    with open(catalog_csv, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(cat[0].keys()))
        w.writeheader()
        w.writerows(cat)
    return sum(r["analysed"] == "igen" for r in cat)
