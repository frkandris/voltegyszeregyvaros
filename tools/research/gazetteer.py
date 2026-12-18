"""Gazetteer: városrész- és helységnevek koordinátával az OSM-ből (Overpass) + névillesztő.

Két mód a specifikáció ``gazetteer.mode`` kulcsa szerint:

- ``bbox_places``: ``place=*`` node-ok egy ``S,W,N,E`` téglalapban → ``[{name, place, lat, lon}]``
  (név szerint rendezve; azonos névnél a ``rank`` szerinti magasabb rangú marad). A történeti
  térképek címéből ezzel kötjük a térképet helyhez (``Gazetteer.match``).
- ``area_report``: a közigazgatási határon belüli ``place=*`` pontok, nevesített ``landuse``
  területek és a panel-/társasház-tömbök (``building=apartments``, láncolt csoportosítással) →
  ``{bounds, places, landuse, apartment_clusters}`` (a beépülés-idősor koordinátáihoz).

A ``Gazetteer`` osztály a (``bbox_places`` kimenetű) JSON-ból illeszt: a leghosszabb egyező név nyer.
"""

# ruff: noqa: E501 – hosszú magyar docstring-sorok

from __future__ import annotations

import json
import re
import statistics
from pathlib import Path

from . import overpass, web
from .geo import cluster, dist_m


def bbox_places_query(bbox: str, place_regex: str) -> str:
    return f'[out:json][timeout:120];node["place"~"{place_regex}"]({bbox});out;'


def fetch_bbox_places(gz: dict, bbox: str | None = None, client=None) -> list[dict]:
    """``place`` node-ok a ``S,W,N,E`` téglalapban; a ``gz`` a ``gazetteer`` spec-szakasz."""
    bbox = bbox or gz["bbox"]
    rank = gz["rank"]
    js = overpass.query(
        bbox_places_query(bbox, gz.get("place_regex") or "^(" + "|".join(rank) + ")$"),
        client=client,
        mirrors=[overpass.OVERPASS],
        attempts=1,
        ua=web.UA_REPO,
    )
    out: dict[str, dict] = {}
    for el in js.get("elements", []):
        name = el.get("tags", {}).get("name")
        if not name:
            continue
        place = el["tags"]["place"]
        prev = out.get(name)
        if prev and rank.index(prev["place"]) <= rank.index(place):
            continue
        out[name] = {
            "name": name,
            "place": place,
            "lat": round(el["lat"], 5),
            "lon": round(el["lon"], 5),
        }
    return sorted(out.values(), key=lambda d: d["name"])


def area_report_query(area: str, admin_level: int | str, gz: dict) -> str:
    return f"""
[out:json][timeout:180];
area["boundary"="administrative"]["admin_level"="{admin_level}"]["name"="{area}"]->.a;
(
  node(area.a)["place"~"{gz["place_regex"]}"];
  way(area.a)["landuse"~"{gz["landuse_regex"]}"]["name"];
  relation(area.a)["landuse"~"{gz["landuse_regex"]}"]["name"];
  way(area.a)["building"="apartments"];
);
out center tags;
rel["boundary"="administrative"]["admin_level"="{admin_level}"]["name"="{area}"];
out bb tags;
"""


def build_area_report(data: dict, gap: float, min_group: int = 4) -> tuple[dict, dict]:
    """Az Overpass-válaszból a gazetteer-JSON és egy összegző szótár (darabszámok, határ)."""
    places, landuse, apts, bound = [], [], [], None
    for e in data["elements"]:
        t = e.get("tags", {})
        if e["type"] == "relation" and t.get("boundary") == "administrative":
            bound = e.get("bounds")
            continue
        ll = (
            (e.get("lat"), e.get("lon"))
            if e["type"] == "node"
            else (e["center"]["lat"], e["center"]["lon"])
        )
        if "place" in t:
            places.append(
                {"name": t.get("name", ""), "place": t["place"], "lat": ll[0], "lon": ll[1]}
            )
        elif t.get("building") == "apartments":
            y = re.search(r"\d{4}", t.get("start_date", "") or t.get("building:start_date", ""))
            lv = re.match(r"\d+", t.get("building:levels", "") or "")
            apts.append(
                {
                    "lat": ll[0],
                    "lon": ll[1],
                    "year": int(y.group()) if y else None,
                    "levels": int(lv.group()) if lv else None,
                }
            )
        else:
            landuse.append(
                {"name": t.get("name", ""), "landuse": t["landuse"], "lat": ll[0], "lon": ll[1]}
            )
    groups = []
    for g in cluster(apts, gap):
        if len(g) < min_group:
            continue
        la = statistics.mean(p["lat"] for p in g)
        lo = statistics.mean(p["lon"] for p in g)
        r = max(dist_m((la, lo), (p["lat"], p["lon"]), mean_lat=False) for p in g)
        ys = [p["year"] for p in g if p["year"]]
        lv = [p["levels"] for p in g if p["levels"]]
        near = (
            min(places, key=lambda p: dist_m((la, lo), (p["lat"], p["lon"]), mean_lat=False))
            if places
            else {}
        )
        groups.append(
            {
                "lat": round(la, 5),
                "lon": round(lo, 5),
                "n": len(g),
                "radius_m": round(r),
                "levels_median": statistics.median(lv) if lv else None,
                "years": [min(ys), max(ys)] if ys else None,
                "nearest_place": near.get("name", ""),
            }
        )
    groups.sort(key=lambda g: -g["n"])
    out = {
        "bounds": bound,
        "places": sorted(places, key=lambda p: p["name"]),
        "landuse": sorted(landuse, key=lambda p: p["name"]),
        "apartment_clusters": groups,
    }
    summary = {"places": len(places), "landuse": len(landuse), "apartments": len(apts),
               "clusters": len(groups), "bounds": bound}
    return out, summary


def fetch_area_report(spec: dict, gap: float | None = None, client=None) -> tuple[dict, dict]:
    gz = spec["gazetteer"]
    osm = spec["osm"]
    q = area_report_query(osm["area_name"], osm.get("admin_level", 8), gz)
    # a régi szfv_maps_common.get profilja: négy próba, 20 s * próba várakozás
    data = overpass.query(
        q, client=client, mirrors=[overpass.OVERPASS], attempts=4, timeout=240
    )
    return build_area_report(data, gap if gap is not None else gz.get("gap_m", 80))


def write_json(path: Path, obj, **kw) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, **kw), encoding="utf-8")


class Gazetteer:
    """Városrésznév-illesztő: a leghosszabb (legspecifikusabb) egyező név nyer."""

    def __init__(self, path: str, stop: set[str] | list[str] = (), min_len: int = 4):
        with open(path, encoding="utf-8") as f:
            rows = json.load(f)
        stop = set(stop)
        self.rows = [r for r in rows if len(r["name"]) >= min_len and r["name"] not in stop]
        self.rows.sort(key=lambda r: -len(r["name"]))
        self._re = [(re.compile(r"\b" + re.escape(r["name"]) + r"\b", re.I), r) for r in self.rows]

    def match(self, text: str) -> dict | None:
        for rx, r in self._re:
            if rx.search(text):
                return r
        return None
