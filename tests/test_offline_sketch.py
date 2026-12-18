"""Egy kitalált település teljes útja a téradatoktól a JS-vázlatig, hálózat nélkül."""

import json
import subprocess
import sys
from pathlib import Path

from citylapse.config import terrain_bbox
from citylapse.fetch import fetch_land, fetch_osm, fetch_tiles
from citylapse.png import encode_png
from scripts.new_city import create

ROOT = Path(__file__).resolve().parents[1]


def test_offline_sketch(tmp_path):
    city = create("minta", "Minta", [47, 19, 47.005, 19.005], [1800, 2000], 95, tmp_path / "cities")
    path = city / "film.json"
    cfg = json.loads(path.read_text())
    cfg["terrain"].update(landcover_px=128, margin_m=150)
    cfg["timeline"]["captions"] = [{"year": 1900, "title": "ELSŐ HÁZ", "subtitle": "Próba"}]
    path.write_text(json.dumps(cfg))
    raw = tmp_path / "data/raw/minta"
    raw.mkdir(parents=True)
    geom = [
        {"lat": 47.002 + i * 0.0002, "lon": 19.002 + j * 0.0002}
        for i, j in [(0, 0), (0, 1), (1, 1), (1, 0), (0, 0)]
    ]
    house = {
        "type": "way",
        "id": 1,
        "tags": {"building": "yes", "start_date": "1900"},
        "geometry": geom,
        "nodes": [1, 2, 3, 4, 1],
    }
    fetch_osm(
        cfg["bbox"], raw / "osm.json", get=lambda *_: json.dumps({"elements": [house]}).encode()
    )
    fetch_land(terrain_bbox(cfg), raw / "land.json", get=lambda *_: b'{"elements":[]}')
    tile = encode_png(256, 256, bytes([128, 100, 0, 255]) * 256**2)
    fetch_tiles(terrain_bbox(cfg), 14, raw / "tiles", get=lambda *_: tile)
    for script, args in [
        ("scripts/fetch_data.py", [path]),
        ("scripts/prepare_scene.py", [path, "--no-cache"]),
        ("tools/vazlat.py", ["data/minta/scene.json", "out/minta/v01/index.html"]),
    ]:
        subprocess.run([sys.executable, ROOT / script, *args], cwd=tmp_path, check=True)
    html = (tmp_path / "out/minta/v01/index.html").read_text()
    assert "ELSŐ HÁZ" in html and "/*DATA*/null" not in html and "/*THREE*/" not in html
