
import pytest

from citylapse.geo import LocalProjection
from citylapse.osm import building_height, buildings_from_overpass, signed_area

PROJ = LocalProjection(47.669, 19.075)


def _way(osm_id, coords, **tags):
    return {
        "type": "way",
        "id": osm_id,
        "tags": {"building": "yes", **tags},
        "geometry": [{"lat": lat, "lon": lon} for lat, lon in coords],
    }


SQUARE = [
    (47.669, 19.075), (47.669, 19.0751), (47.6691, 19.0751), (47.6691, 19.075), (47.669, 19.075)
]


def test_parses_closed_way_without_duplicate_last_point():
    (b,) = buildings_from_overpass({"elements": [_way(1, SQUARE)]}, PROJ)
    assert b.osm_id == 1
    assert len(b.footprint) == 4


def test_footprint_is_counter_clockwise():
    (b,) = buildings_from_overpass({"elements": [_way(1, list(reversed(SQUARE)))]}, PROJ)
    assert signed_area(b.footprint) > 0


def test_reads_start_date_and_name():
    (b,) = buildings_from_overpass(
        {"elements": [_way(7, SQUARE, start_date="1756", name="Belgrád-székesegyház")]}, PROJ
    )
    assert b.start_year == 1756
    assert b.name == "Belgrád-székesegyház"


def test_skips_degenerate_and_non_way_elements():
    data = {
        "elements": [
            {"type": "node", "id": 5, "lat": 47.6, "lon": 19.0},
            _way(2, [SQUARE[0], SQUARE[1], SQUARE[0]]),  # két egyedi pont: nem sokszög
            _way(3, SQUARE),
        ]
    }
    assert [b.osm_id for b in buildings_from_overpass(data, PROJ)] == [3]


def test_skips_tiny_footprints():
    tiny = [(47.669, 19.075), (47.669, 19.075001), (47.669001, 19.075001), (47.669, 19.075)]
    assert buildings_from_overpass({"elements": [_way(4, tiny)]}, PROJ) == []


@pytest.mark.parametrize(
    ("tags", "expected"),
    [
        ({"height": "12"}, 12.0),
        ({"height": "12.5 m"}, 12.5),
        ({"building:levels": "3"}, 3 * 3.2 + 1.5),
        ({"building": "church"}, 16.0),
        ({"building": "garage"}, 3.0),
        ({"building": "yes"}, 6.0),
        ({"height": "bogus", "building:levels": "2"}, 2 * 3.2 + 1.5),
    ],
)
def test_building_height(tags, expected):
    assert building_height(tags) == pytest.approx(expected)


def test_rejects_open_ways():
    open_way = SQUARE[:-1]  # az utolsó pont nem egyezik az elsővel
    assert buildings_from_overpass({"elements": [_way(5, open_way)]}, PROJ) == []


def test_skips_building_no():
    assert buildings_from_overpass({"elements": [_way(6, SQUARE, building="no")]}, PROJ) == []


def test_building_kind_is_kept():
    (b,) = buildings_from_overpass({"elements": [_way(8, SQUARE, building="apartments")]}, PROJ)
    assert b.kind == "apartments"


def test_multipolygon_building_uses_closed_outer_rings():
    rel = {"type": "relation", "id": 99, "tags": {"building": "yes", "type": "multipolygon",
                                                   "name": "Országház", "start_date": "1902"},
           "members": [
               {"type": "way", "role": "outer",
                "geometry": [{"lat": a, "lon": b} for a, b in SQUARE]},
               {"type": "way", "role": "inner",  # belső udvar: a prototípus elhanyagolja
                "geometry": [{"lat": a, "lon": b} for a, b in SQUARE]},
           ]}
    (b,) = buildings_from_overpass({"elements": [rel]}, PROJ)
    assert (b.osm_id, b.name, b.start_year) == (99, "Országház", 1902)
    assert len(b.footprint) == 4


def test_marks_whether_height_was_tagged():
    plain, levels, height = buildings_from_overpass({"elements": [
        _way(1, SQUARE), _way(2, SQUARE, **{"building:levels": "3"}),
        _way(3, SQUARE, height="9")]}, PROJ)
    assert (plain.height_tagged, levels.height_tagged, height.height_tagged) == (
        False, True, True)


def test_osm_override_errors_name_the_entity_and_depicted_shift_is_checked_at_load():
    """#342 (k28 review P3-10): a `depicted_overrides` hibaüzenete nem „ismeretlen műemlék”-et és
    nem `chapter`-példát ír; a `shift` határát a betöltés is ellenőrzi (eddig csak a prepare)."""
    from citylapse.config import ConfigError, _apply_osm_overrides, check_depicted_spec

    cfg = {"depicted_years": [{"osm_id": 1, "shift": 1.0}], "landmarks": [{"osm_id": 2}]}
    with pytest.raises(ConfigError) as err:
        _apply_osm_overrides(cfg, "depicted_years", "depicted_overrides", {"9": {"shift": 1}})
    assert "műemlék" not in str(err.value) and "chapter" not in str(err.value)
    assert "shift" in str(err.value)
    with pytest.raises(ConfigError, match="ismeretlen műemlék"):
        _apply_osm_overrides(cfg, "landmarks", "landmark_overrides", {"9": {"chapter": 1}})
    check_depicted_spec({"osm_id": 1, "shift": 2.0})
    for bad in ({"osm_id": 1, "shift": 3.0}, {"osm_id": 1, "shift": 3.0, "max_shift": 4.0},
                {"osm_id": 1, "shift": "x"}, {"osm_id": 1, "year": 1700}):
        with pytest.raises(ConfigError):
            check_depicted_spec(bad)
    check_depicted_spec({"osm_id": 1, "shift": 3.0, "max_shift": 4.0, "_note": "forrás"})
    # a max_shift 0 és a kemény határ között, a grow_years véges pozitív (Fowler k29 2. kör P3-4)
    for bad in ({"osm_id": 1, "max_shift": -1, "_note": "x"}, {"osm_id": 1, "grow_years": 0},
                {"osm_id": 1, "grow_years": float("inf")}):
        with pytest.raises(ConfigError):
            check_depicted_spec(bad)
