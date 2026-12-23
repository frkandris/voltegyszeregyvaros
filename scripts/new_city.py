"""Új város munkafájljai. Meglévő várost nem ír felül, semmit nem tölt le."""

import argparse
import json
import math
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from citylapse.config import validate_config  # noqa: E402

TABLES = {
    "sources": "id,cím,url,kiadó,oldal_vagy_jelzet,elérés,felhasználás",
    "events": "id,év_tól,év_ig,esemény,lat,lon,forrás_id,bizonyosság,mi_látszik",
    "maps": "id,felmérés_éve,kiadás_éve,terület,forrás_id,megfigyelés,korlát",
    "growth": "városrész,utolsó_üres_év,első_beépült_év,térkép_id_k,becslés_módja",
    "photos": "id,téma,kép_éve,nézőpont,forrás_id,alkotó,licenc,felhasználás",
    "population": "év,létszám,területhatár,forrás_id,bizonyosság",
    "landmarks": "név,osm_id,lat,lon,építés,átépítés,bontás,forma,forrás_id",
}


def create(
    slug: str,
    title: str,
    bbox: list[float],
    years: list[int],
    water: float,
    root=Path("cities"),
    core: list[float] | None = None,
) -> Path:
    if not re.fullmatch("[a-z][a-z0-9_-]*", slug) or slug == "raw":
        raise ValueError("Ékezet nélküli kisbetűvel kezdődő azonosító kell. A raw foglalt.")
    s, w, n, e = bbox
    if not (-85 < s < n < 85 and -180 < w < e < 180 and math.isfinite(water)):
        raise ValueError("Ellenőrizd a területet (dél, nyugat, észak, kelet) és a vízszintet.")
    lo, hi = years
    center = {"lat": (s + n) / 2, "lon": (w + e) / 2}
    if core and not (s < core[0] < n and w < core[1] < e):
        raise ValueError("A történeti mag (--core) a területen kívül van.")
    old_town = {"lat": core[0], "lon": core[1]} if core else center
    radius = round(max(n - s, (e - w) * math.cos(math.radians(center["lat"]))) * 56000)
    if radius < 10 or not title.strip():
        raise ValueError("Hiányzó név vagy túl kis terület.")
    eye = {"x": 0, "y": -radius, "z": water + radius / 2}
    film = {
        "name": slug,
        "title": title.upper(),
        "year_range": years,
        "bbox": {"south": s, "west": w, "north": n, "east": e},
        "center": center,
        "core": old_town,
        "terrain": {
            "zoom": 14,
            "step_m": 30,
            "water_level": water,
            "margin_m": 5000,
            "vertical_exaggeration": 1,
            "landcover_px": 1024,
        },
        "proxy_years": {
            "stops": [[0, lo], [radius, hi]],
            "jitter": 25,
            "cluster_m": 220,
            "cluster_weight": 0.8,
            "road_pull": 0.35,
            "road_reach_m": 60,
            "_note": "Geometriai próba. Kalibráld történeti térképekkel (docs/filmterv.md).",
        },
        "timeline": {
            "fps": 24,
            "ease": "linear",
            "caption_seconds": 5,
            "prologue_seconds": 8,
            "label_edge_fade": True,
            "auto_keys": {"frames_per_year": 3, "min_frames": 130, "max_frames": 240},
            "captions": [],
            "labels": [],
        },
        "camera": {
            "start": eye,
            "end": eye,
            "target": {"x": 0, "y": 0, "z": water},
            "lens_mm": 35,
            "overview": {**old_town, "heading": 0, "pitch": 32, "distance": 1500, "lift": 20},
            "wide": {
                **center,
                "heading": 0,
                "pitch": 50,
                "distance": round(radius * 3.3),
                "lift": 20,
            },
        },
        "output": {
            "intro": {"hook_s": 0, "title_s": 0, "hold_s": 2, "rest_s": 2.5},
            "fade_out_s": 1,
        },
    }
    spec = {
        "name": title,
        "slug": slug,
        "wiki": {"lang": "hu"},
        "osm": {"area_name": title, "bbox": bbox},
        "catalog": {"commons_queries": [title + " map", title + " térkép"]},
    }
    payload = json.dumps(film, indent=2, ensure_ascii=False)
    validate_config(json.loads(payload))
    folder = root / slug
    folder.mkdir(parents=True, exist_ok=False)
    for sub in ("research", "story", "reviews"):
        (folder / sub).mkdir()
    (folder / "film.json").write_text(payload + "\n")
    (folder / "research/spec.json").write_text(
        json.dumps(spec, indent=2, ensure_ascii=False) + "\n"
    )
    for name, header in TABLES.items():
        (folder / f"research/{name}.csv").write_text(header + "\n")
    for name, headings in {
        "STATUS": ["Kérés", "Elfogadott döntések", "Legutóbbi változat", "Következő lépés"],
        "research/summary": ["Biztos állítások", "Becslések", "Ellentmondások", "Hiányok"],
        "story/plan": ["Nyitókép", "Jelenetek és forrásazonosítók", "Hang", "Zárókép"],
        "reviews/feedback": ["Nézői visszajelzések", "Javítások és visszaellenőrzés"],
    }.items():
        (folder / f"{name}.md").write_text(
            f"# {title}\n" + "".join(f"\n## {h}\n" for h in headings)
        )
    return folder


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("slug")
    p.add_argument("title")
    p.add_argument("--bbox", nargs=4, type=float, required=True, metavar=("S", "W", "N", "E"))
    p.add_argument("--years", nargs=2, type=int, required=True)
    p.add_argument(
        "--core", nargs=2, type=float, metavar=("LAT", "LON"), help="a történeti mag: innen nő"
    )
    p.add_argument("--water", type=float, required=True, help="vízszint méterben")
    a = p.parse_args()
    try:
        print(create(a.slug, a.title, a.bbox, a.years, a.water, core=a.core))
    except (ValueError, FileExistsError) as err:
        p.error(str(err))
