"""A hiányzó házak pótlása (citylapse/extra_buildings.py), hálózat nélkül."""

import gzip
import json

import pytest

from citylapse.config import ConfigError, load_config
from citylapse.extra_buildings import (
    FILE,
    LINKS_URL,
    fetch_extra,
    few_houses_hint,
    tile_bounds,
    tile_urls,
)
from scripts.new_city import create

BBOX = {"south": 47.10, "west": 18.80, "north": 47.14, "east": 18.90}
LINKS = "Location,QuadKey,Url,Size\nHungary,120231032,https://x/a.csv.gz,1\nPeru,2,https://x/b,1\n"


def _ring(lat, lon, size=0.0001):
    corners = [(0, 0), (0, 1), (1, 1), (1, 0), (0, 0)]
    return [[lon + j * size * 1.5, lat + i * size] for i, j in corners]


def test_tiles_touching_the_area():
    s, w, n, e = tile_bounds("120231032")
    assert s < BBOX["south"] < BBOX["north"] < n and w < BBOX["west"] < BBOX["east"] < e
    assert tile_urls(LINKS, BBOX) == ["https://x/a.csv.gz"]


def test_only_missing_houses_are_added(tmp_path):
    known = {"type": "way", "id": 7, "tags": {"building": "house"},
             "geometry": [{"lat": p[1], "lon": p[0]} for p in _ring(47.12, 18.85)]}
    (tmp_path / "osm.json").write_text(json.dumps({"elements": [known]}))
    rings = [
        _ring(47.12002, 18.85002),  # ugyanaz a ház, kicsit elcsúszva
        _ring(47.121, 18.85),  # hiányzó ház
        _ring(47.121, 18.85),  # ugyanaz még egyszer
        _ring(47.122, 18.85, 0.00003),  # fészer
        _ring(47.3, 18.85),  # a területen kívül
    ]
    lines = [json.dumps({"type": "Feature", "properties": {},
                         "geometry": {"type": "Polygon", "coordinates": [r]}}) for r in rings]
    calls = []

    def get(url, data=None):
        calls.append(url)
        return LINKS.encode() if url == LINKS_URL else gzip.compress("\n".join(lines).encode())

    assert fetch_extra(BBOX, tmp_path, get=get) == 1
    (house,) = json.loads((tmp_path / FILE).read_text())["elements"]
    assert house["id"] < 0 and house["geometry"][0]["lat"] == 47.121
    assert fetch_extra(BBOX, tmp_path, get=get) is None and len(calls) == 2  # gyorsítótárból
    (tmp_path / "osm.json").write_text('{"elements": []}')  # az OSM frissült: újraszámol
    assert fetch_extra(BBOX, tmp_path, get=get) == 2 and calls[2:] == [LINKS_URL]


def test_hint_for_small_towns_only():
    assert "842 épület" in few_houses_hint(842, [[1900, 6000], [2022, 8200]])
    assert few_houses_hint(3656, [[2022, 9000]]) is None
    assert few_houses_hint(20_000, [[2022, 1_700_000]]) is None
    assert few_houses_hint(3, None) is None


def test_config_value(tmp_path):
    city = create("proba", "Próba", [47, 19, 47.01, 19.01], [1880, 2025], 98, tmp_path)
    path = city / "film.json"
    cfg = json.loads(path.read_text())
    path.write_text(json.dumps(cfg | {"extra_buildings": "microsoft"}))
    assert load_config(path)["extra_buildings"] == "microsoft"
    path.write_text(json.dumps(cfg | {"extra_buildings": "igen"}))
    with pytest.raises(ConfigError, match="extra_buildings"):
        load_config(path)
