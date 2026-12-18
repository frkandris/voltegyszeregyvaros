"""OSM-alapadatok Overpassból: közigazgatási határ, épületek, vizek, helynevek, névvel keresett
történeti objektumok. A városi paraméterek (határ neve, admin_level, kifejezések) a spec-ből jönnek.

* ``boundary``: a határ geometriája → ``boundary.geojson`` és ``boundary.json``
  (relation id, terület km²-ben, bbox, súlypont).
* ``buildings``: a határon belüli összes épület (way + reláció) középponttal és címkékkel
  → ``buildings.json`` és ``counts.json``. A ``boundary`` lépés után fut.
* ``water``: víz, vizes élőhely és vízfolyás a bbox-ban, ahol van név → ``water.json``.
* ``places``: a határon belüli ``place=*`` pontok és nevesített területek → nyers JSON + CSV.
* ``features``: névre / ``historic`` / ``memorial`` címkére keresett objektumok egy téglalapban.
"""

# ruff: noqa: E501 – hosszú magyar docstring-sorok

from __future__ import annotations

import csv
import json
import math
import re
import sys
from pathlib import Path

from . import overpass

REL_BASE = 3_600_000_000  # Overpass area-id = reláció-id + 3600000000


def rings_from_members(members: list[dict]) -> list[list[tuple[float, float]]]:
    """Az outer way-darabokból zárt gyűrűk (lon, lat) – egyszerű végpont-illesztéssel."""
    segs = [
        [(p["lon"], p["lat"]) for p in m["geometry"]]
        for m in members
        if m.get("type") == "way" and m.get("role", "outer") in ("outer", "") and m.get("geometry")
    ]
    rings = []
    while segs:
        ring = segs.pop(0)
        changed = True
        while ring[0] != ring[-1] and changed:
            changed = False
            for i, s in enumerate(segs):
                if s[0] == ring[-1]:
                    ring += s[1:]
                elif s[-1] == ring[-1]:
                    ring += s[::-1][1:]
                elif s[-1] == ring[0]:
                    ring = s + ring[1:]
                elif s[0] == ring[0]:
                    ring = s[::-1] + ring[1:]
                else:
                    continue
                segs.pop(i)
                changed = True
                break
        rings.append(ring)
    return rings


def ring_area_km2(ring: list[tuple[float, float]]) -> tuple[float, float, float]:
    """Terület (km²) és súlypont (lat, lon) helyi egyenközű vetületben (shoelace)."""
    lat0 = sum(p[1] for p in ring) / len(ring)
    kx, ky = 111.320 * math.cos(math.radians(lat0)), 110.574
    pts = [(p[0] * kx, p[1] * ky) for p in ring]
    a = cx = cy = 0.0
    for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1], strict=False):
        f = x1 * y2 - x2 * y1
        a += f
        cx += (x1 + x2) * f
        cy += (y1 + y2) * f
    a /= 2
    return abs(a), cy / (6 * a) / ky, cx / (6 * a) / kx


def boundary(raw: Path, name: str, admin_level: int | str = 8, client=None) -> dict:
    res = overpass.query(
        f"[out:json][timeout:120];{overpass.area_selector(name, admin_level)};out geom;",
        client=client,
    )
    rel = res["elements"][0]
    rings = rings_from_members(rel["members"])
    ring = max(rings, key=lambda r: ring_area_km2(r)[0])
    area, clat, clon = ring_area_km2(ring)
    lons = [p[0] for p in ring]
    lats = [p[1] for p in ring]
    info = {
        "relation_id": rel["id"],
        "tags": rel.get("tags", {}),
        "rings": len(rings),
        "closed": ring[0] == ring[-1],
        "area_km2": round(area, 2),
        "bbox": {"south": min(lats), "west": min(lons), "north": max(lats), "east": max(lons)},
        "centroid": {"lat": round(clat, 5), "lon": round(clon, 5)},
    }
    gj = {
        "type": "Feature",
        "properties": {"relation_id": rel["id"], "name": name},
        "geometry": {"type": "Polygon", "coordinates": [[list(p) for p in ring]]},
    }
    raw.mkdir(parents=True, exist_ok=True)
    (raw / "boundary.geojson").write_text(json.dumps(gj))
    (raw / "boundary.json").write_text(json.dumps(info, ensure_ascii=False, indent=1))
    return info


def buildings(raw: Path, client=None) -> int:
    """Egy ``out count`` (a határon belül) és egy letöltés; a címkéket a városi elemzők számolják."""
    rel = json.loads((raw / "boundary.json").read_text())["relation_id"]
    sel = f"area(id:{REL_BASE + rel})->.a;"
    r = overpass.query(
        f"[out:json][timeout:300];{sel}"
        "(way[building](area.a);relation[building](area.a););out count;",
        client=client,
        timeout=600,
    )
    counts = {"all": {k: int(v) for k, v in r["elements"][0]["tags"].items()}}
    print("all", counts["all"])
    (raw / "counts.json").write_text(json.dumps(counts, indent=1))
    r = overpass.query(
        f"[out:json][timeout:900];{sel}"
        "(way[building](area.a);relation[building](area.a););out center tags;",
        client=client,
        timeout=1200,
    )
    els = [
        {
            "id": f"{e['type'][0]}{e['id']}",
            "lat": e["center"]["lat"],
            "lon": e["center"]["lon"],
            "tags": e.get("tags", {}),
        }
        for e in r["elements"]
        if "center" in e
    ]
    (raw / "buildings.json").write_text(json.dumps(els))
    return len(els)


def water_query(bbox: dict, margin: float = 0.05) -> str:
    b, m = bbox, margin
    bb = f"{b['south'] - m},{b['west'] - m},{b['north'] + m},{b['east'] + m}"
    return (
        f"[out:json][timeout:300];("
        f'way["natural"~"^(water|wetland)$"]["name"]({bb});'
        f'relation["natural"~"^(water|wetland)$"]["name"]({bb});'
        f'way["waterway"~"^(river|stream|canal|ditch)$"]["name"]({bb});'
        f'relation["waterway"]["name"]({bb});'
        f'way["landuse"="reservoir"]["name"]({bb});'
        f");out center tags;"
    )


def water(raw: Path, client=None) -> int:
    info = json.loads((raw / "boundary.json").read_text())
    r = overpass.query(water_query(info["bbox"]), client=client, timeout=600)
    els = [
        {
            "id": f"{e['type'][0]}{e['id']}",
            "name": e["tags"].get("name"),
            "kind": e["tags"].get("natural")
            or e["tags"].get("waterway")
            or e["tags"].get("landuse"),
            "water": e["tags"].get("water") or e["tags"].get("wetland"),
            "lat": e.get("center", {}).get("lat"),
            "lon": e.get("center", {}).get("lon"),
        }
        for e in r["elements"]
    ]
    (raw / "water.json").write_text(json.dumps(els, ensure_ascii=False, indent=0))
    return len(els)


# --- helynevek (place=*) a határon belül ----------------------------------------------------------


def places_query(area: str, admin_level: int | str, place_regex: str, landuse_regex: str) -> str:
    return f"""[out:json][timeout:120];
area["boundary"="administrative"]["admin_level"="{admin_level}"]["name"="{area}"]->.a;
rel["boundary"="administrative"]["admin_level"="{admin_level}"]["name"="{area}"];
out bb tags;
(
  nwr["place"~"{place_regex}"](area.a);
  nwr["landuse"~"{landuse_regex}"]["name"](area.a);
);
out center bb tags;"""


def half_diag_m(b: dict) -> float:
    lat = (b["minlat"] + b["maxlat"]) / 2
    dx = (b["maxlon"] - b["minlon"]) * 111320 * math.cos(math.radians(lat))
    dy = (b["maxlat"] - b["minlat"]) * 110540
    return math.hypot(dx, dy) / 2


def place_rows(resp: dict):
    for el in resp["elements"]:
        t = el.get("tags", {})
        if el["type"] == "node":
            lat, lon, r = el["lat"], el["lon"], 0
        else:
            c = el.get("center") or {}
            b = el.get("bounds")
            if not c and b:
                c = {"lat": (b["minlat"] + b["maxlat"]) / 2, "lon": (b["minlon"] + b["maxlon"]) / 2}
            lat, lon = c.get("lat"), c.get("lon")
            r = half_diag_m(b) if b else 0
        landuse = "landuse=" + t["landuse"] if "landuse" in t else t.get("boundary", "")
        kind = t.get("place") or landuse
        yield {
            "osm": f"{el['type']}/{el['id']}",
            "name": t.get("name", ""),
            "kind": kind,
            "lat": round(lat, 5) if lat else "",
            "lon": round(lon, 5) if lon else "",
            "r_m": round(r),
            "start_date": t.get("start_date", ""),
            "old_name": t.get("old_name", ""),
        }


def write_place_csv(resp: dict, dest) -> int:
    out = sorted(place_rows(resp), key=lambda r: (r["kind"], r["name"]))
    w = csv.DictWriter(dest, fieldnames=list(out[0].keys()))
    w.writeheader()
    w.writerows(out)
    return len(out)


def places(spec: dict, json_out: str | None, from_json: str | None, csv_out: str | None,
           area: str | None = None, client=None) -> int:
    osm, p = spec["osm"], spec["osm_places"]
    if from_json:
        with open(from_json, encoding="utf-8") as f:
            resp = json.load(f)
    else:
        resp = overpass.query(
            places_query(area or osm["area_name"], osm.get("admin_level", 8),
                         p["place_regex"], p["landuse_regex"]),
            client=client,
            mirrors=[overpass.OVERPASS],
            attempts=1,
        )
        if json_out:
            with open(json_out, "w", encoding="utf-8") as f:
                json.dump(resp, f, ensure_ascii=False)
    if csv_out:
        with open(csv_out, "w", encoding="utf-8", newline="") as f:
            n = write_place_csv(resp, f)
    else:
        n = write_place_csv(resp, sys.stdout)
    print(f"{n} sor", file=sys.stderr)
    return n


# --- névre keresett történeti objektumok -------------------------------------------------------


def features_query(bbox: tuple[float, float, float, float], name_re: str, tags: list[str]) -> str:
    s, w, n, e = bbox
    lines = [f'  nwr["name"~"{name_re}",i]({s},{w},{n},{e});']
    lines += [f'  nwr["{t}"]({s},{w},{n},{e});' for t in tags]
    body = "\n".join(lines)
    return f"""
[out:json][timeout:60];
(
{body}
);
out center tags;
"""


def features(spec: dict, out: str | None, name_filter: str = "", client=None) -> list[str]:
    """A spec ``osm_features`` szakasza szerint lekér, nyers JSON-t ment, és soronként kiír
    (``típus/id  lat  lon  fajta  név``)."""
    f = spec["osm_features"]
    res = overpass.query(
        features_query(tuple(f["bbox"]), f["name_regex"], f.get("tags", ["historic", "memorial"])),
        client=client,
        mirrors=[overpass.OVERPASS],
        attempts=1,
        timeout=90,
    )
    path = Path(out or f["out"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(res, ensure_ascii=False, indent=1))
    pat = re.compile(name_filter, re.I) if name_filter else None
    lines = []
    for el in res.get("elements", []):
        t = el.get("tags", {})
        name = t.get("name", "")
        if pat and not pat.search(name + " " + t.get("inscription", "")):
            continue
        lat = el.get("lat") or el.get("center", {}).get("lat")
        lon = el.get("lon") or el.get("center", {}).get("lon")
        kind = t.get("historic") or t.get("memorial") or t.get("leisure") or t.get("tourism") or ""
        lines.append(f"{el['type']}/{el['id']}\t{lat:.5f}\t{lon:.5f}\t{kind}\t{name}")
    return lines
