"""A konfig ``rail_lines`` mezője: a vasútvonalak megnyitási éve szakaszonként, forrással.

Két módszer, mindkettő ugyanazt a bejegyzés-sémát adja (``year``, ``_note``, ``_source``, ``via``):

- ``osm_ref`` (spec ``rail.method``): a nyers OSM (``land.json``) ``railway=rail`` útjait a vonalszám
  (``ref``) szerint csoportosítja; a paraméterfájl (CSV: ref, year, nev, forras) minden vonalához
  a vonal pontjait az állomástól mért irány szerint ágakra bontja, és az állomástól kifelé
  ``--step-m`` méterenként mintázza.
- ``table`` (spec ``rail.lines``): kézi táblázat (év, állomásnevek sorban, megjegyzés); az állomás
  helye a településlista (CSV: name, lat, lon) pontja, különben a spec ``rail.extra`` (kézi,
  közelítő, ``_becsles`` jelölt).

A ``landuse.RailLines`` a vágányt a közepéhez legközelebbi szakasz évével rajzolja; a forrás nélküli
vonal és a mellékvágány a ``road_years.rail`` alapévén marad. A kimenet JSON a konfigba
(``--write``); az írás módja a spec ``rail.write``: ``json`` (a konfig újraírása) vagy
``splice_before_road_years`` (a konfig szövege érintetlen, a ``road_years`` elé kerül).
"""

# ruff: noqa: E501 – hosszú magyar docstring-sorok

from __future__ import annotations

import csv
import json
import math
import sys
from pathlib import Path

# --- osm_ref ---------------------------------------------------------------------------------------


class Station:
    def __init__(self, lat: float, lon: float):
        self.lat, self.lon = lat, lon

    def xy(self, lat: float, lon: float) -> tuple[float, float]:
        """Helyi méter az állomástól (kis távolságra elég az egyenes vetítés)."""
        return (
            (lon - self.lon) * 111320.0 * math.cos(math.radians(self.lat)),
            (lat - self.lat) * 111320.0,
        )


def branches(
    st: Station, points: list[tuple[float, float]], near_m: float, gap_deg: float
) -> list[list[tuple[float, float]]]:
    """A vonal pontjai ágakra bontva az állomástól mért irány szerint (``gap_deg``-es rés)."""
    far = [
        (math.degrees(math.atan2(*st.xy(*p))) % 360.0, p)
        for p in points
        if math.dist((0.0, 0.0), st.xy(*p)) > near_m
    ]
    if not far:
        return []
    far.sort()
    groups: list[list] = [[far[0]]]
    for a, p in far[1:]:
        if a - groups[-1][-1][0] > gap_deg:
            groups.append([])
        groups[-1].append((a, p))
    if len(groups) > 1 and far[0][0] + 360.0 - far[-1][0] <= gap_deg:
        groups[0] = groups.pop() + groups[0]  # a 0°-on átnyúló ág
    return [[p for _a, p in g] for g in groups]


def lines_from_osm(land: dict, rows: list[dict], cfg: dict, step_m: float | None = None) -> list[dict]:
    """A ``rail_lines`` bejegyzések: soronként (vonalanként) az ágai, mintázva."""
    st = Station(*cfg["station"])
    near_m, gap_deg = cfg.get("near_m", 300.0), cfg.get("branch_gap_deg", 60.0)
    step_m = step_m if step_m is not None else cfg.get("step_m", 1500.0)
    by_ref: dict[str, list[tuple[float, float]]] = {}
    for e in land.get("elements", []):
        t = e.get("tags", {})
        if t.get("railway") != "rail" or t.get("service") or "geometry" not in e:
            continue
        by_ref.setdefault(t.get("ref", ""), []).extend((g["lat"], g["lon"]) for g in e["geometry"])
    out = []
    for row in rows:
        pts = by_ref.get(row["ref"], [])
        for k, branch in enumerate(branches(st, pts, near_m, gap_deg)):
            branch.sort(key=lambda p: math.dist((0.0, 0.0), st.xy(*p)))
            via, last = [{"name": "állomás", "lat": st.lat, "lon": st.lon}], 0.0
            for p in branch:
                d = math.dist((0.0, 0.0), st.xy(*p))
                if d - last >= step_m or p is branch[-1]:
                    via.append({"lat": round(p[0], 5), "lon": round(p[1], 5)})
                    last = d
            out.append(
                {
                    "year": int(row["year"]),
                    "_note": f"{row['ref']}-es vonal{'' if k == 0 else f' ({k + 1}. ág)'}: "
                    f"{row['nev']} ({cfg['tool']}, OSM ref={row['ref']})",
                    "_source": row["forras"],
                    "via": via,
                }
            )
    return out


# --- table -----------------------------------------------------------------------------------------


def load_points(path: Path) -> dict[str, tuple[float, float]]:
    with path.open(newline="") as f:
        return {
            r["name"]: (float(r["lat"]), float(r["lon"]))
            for r in csv.DictReader(f)
            if r.get("lat") and r.get("lon")
        }


def lines_from_table(points: dict[str, tuple[float, float]], cfg: dict) -> list[dict]:
    known = {**points, **{k: tuple(v) for k, v in cfg["extra"].items()}}
    table = cfg["lines"]
    missing = sorted({n for _, names, _ in table for n in names if n not in known})
    if missing:
        raise SystemExit(f"ismeretlen állomás: {', '.join(missing)}")
    return [
        {
            "year": year,
            "_note": note,
            "_source": cfg["source"],
            "via": [
                {
                    "name": n,
                    "lat": known[n][0],
                    "lon": known[n][1],
                    **({} if n in points else {"_becsles": True}),
                }
                for n in names
            ],
        }
        for year, names, note in table
    ]


def render(lines: list[dict], cfg: dict) -> str:
    """A ``rail_lines`` kulcs szövege a konfigba: vonalanként egy sor (a konfig többi része
    érintetlen marad, nem formázódik újra)."""
    rows = ",\n".join("    " + json.dumps(line, ensure_ascii=False) for line in lines)
    note = json.dumps(cfg["config_note"], ensure_ascii=False)
    return f'  "rail_lines": [\n{rows}\n  ],\n  "_note_rail_lines": {note},\n'


def write_spliced(config: Path, lines: list[dict], cfg: dict) -> None:
    """A konfig ``road_years`` kulcsa elé írja (a meglévő ``rail_lines``-t cseréli)."""
    text = config.read_text()
    if '"rail_lines"' in text:
        start = text.index('  "rail_lines"')
        end = text.index("\n", text.index('  "_note_rail_lines"')) + 1
        text = text[:start] + text[end:]
    at = text.index('  "road_years"')
    config.write_text(text[:at] + render(lines, cfg) + text[at:])
    json.loads(config.read_text())  # érvényes JSON maradt


def write_json(config: Path, lines: list[dict]) -> None:
    cfg = json.loads(config.read_text())
    cfg["rail_lines"] = lines
    config.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n")


# --- parancs -----------------------------------------------------------------------------------------


def run(spec: dict, inputs: Path, config: Path | None = None, write: bool = False,
        raw: Path | None = None, step_m: float | None = None, out=None) -> int:
    """``inputs``: osm_ref módban a vonal-CSV, table módban a településlista-CSV.
    ``config``: az osm_ref módban a konfig (a nyers adat neve belőle), mindkettőben az írás célja."""
    out = out or sys.stdout
    cfg = spec["rail"]
    if cfg["method"] == "osm_ref":
        conf = json.loads(config.read_text())
        raw = raw or Path("data/raw") / conf.get("raw_name", conf["name"]) / "land.json"
        with inputs.open(newline="") as fh:
            rows = list(csv.DictReader(fh))
        lines = lines_from_osm(json.loads(raw.read_text()), rows, cfg, step_m)
        for ln in lines:
            print(f"{ln['year']}  {len(ln['via'])} pont  {ln['_note']}", file=sys.stderr)
        if not write:
            print(json.dumps(lines, ensure_ascii=False, indent=2), file=out)
            return 0
        write_json(config, lines)
        return 0
    lines = lines_from_table(load_points(inputs), cfg)
    if not write:
        out.write(render(lines, cfg))
    else:
        write_spliced(config, lines, cfg)
    return 0
