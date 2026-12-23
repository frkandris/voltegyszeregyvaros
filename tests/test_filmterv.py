"""A docs/filmterv.md részletei egy kitalált településen, hálózat nélkül."""

import json
import re
import subprocess
import sys
from pathlib import Path

from citylapse.config import load_config, terrain_bbox
from citylapse.fetch import fetch_land, fetch_osm, fetch_tiles
from citylapse.png import encode_png
from scripts.new_city import create

ROOT = Path(__file__).resolve().parents[1]


def merge(base, more):
    """Szótár mezőnként egyesül; a jelenetlisták egymás után kerülnek, minden más lecserélődik."""
    for key, value in more.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            merge(base[key], value)
        elif key in ("captions", "labels", "effects"):
            base[key] = [*base.get(key, []), *value]
        else:
            base[key] = value


def way(osm_id, tags, points):
    geometry = [{"lat": lat, "lon": lon} for lat, lon in points]
    return {"type": "way", "id": osm_id, "tags": tags, "geometry": geometry,
            "nodes": [osm_id * 10 + i for i in range(len(points))]}


def house(osm_id, lat, lon, size=0.0001, **tags):
    corners = [(0, 0), (0, 1), (1, 1), (1, 0), (0, 0)]
    out = way(osm_id, {"building": "yes", **tags},
              [(lat + i * size, lon + j * size) for i, j in corners])
    out["nodes"][-1] = out["nodes"][0]
    return out


def test_recipes_make_a_film(tmp_path):
    recipes = re.findall(r"```json\n(.*?)```", (ROOT / "docs/filmterv.md").read_text(), re.S)
    assert len(recipes) >= 8
    city = create("minta", "Mintaváros", [47, 19, 47.02, 19.03], [1800, 2025], 95,
                  tmp_path / "cities")
    path = city / "film.json"
    cfg = json.loads(path.read_text())
    for recipe in recipes:
        merge(cfg, json.loads(recipe))
    cfg["terrain"].update(landcover_px=128, margin_m=300)  # gyors próba
    path.write_text(json.dumps(cfg))
    cfg = load_config(path)

    raw = tmp_path / "data/raw/minta"
    raw.mkdir(parents=True)
    houses = [house(1 + i * 12 + j, 47.005 + i * 0.001, 19.006 + j * 0.0012)
              for i in range(10) for j in range(12)]
    church = house(1001, 47.0104, 19.0126, 0.0002, building="church")
    rail = way(2001, {"railway": "rail"}, [(47.0, 19.002), (47.005, 19.006), (47.02, 19.008)])
    fetch_osm(cfg["bbox"], raw / "osm.json",
              get=lambda *_: json.dumps({"elements": [*houses, church]}).encode())
    fetch_land(terrain_bbox(cfg), raw / "land.json",
               get=lambda *_: json.dumps({"elements": [rail]}).encode())
    tile = encode_png(256, 256, bytes([128, 100, 0, 255]) * 256**2)
    fetch_tiles(terrain_bbox(cfg), 14, raw / "tiles", get=lambda *_: tile)
    for script, args in [
        ("scripts/fetch_data.py", [path]),
        ("scripts/prepare_scene.py", [path, "--no-cache"]),
        ("tools/vazlat.py", ["data/minta/scene.json", "out/minta/v01/index.html"]),
    ]:
        subprocess.run([sys.executable, ROOT / script, *args], cwd=tmp_path, check=True)
    html = (tmp_path / "out/minta/v01/index.html").read_text()
    for caption in cfg["timeline"]["captions"]:
        assert caption["title"] in html
    plan = subprocess.run([sys.executable, ROOT / "tools/plan_check.py", path, "--no-audio",
                           "--only", "hivatkozások"], cwd=tmp_path, capture_output=True, text=True)
    assert plan.returncode == 0, plan.stdout + plan.stderr
