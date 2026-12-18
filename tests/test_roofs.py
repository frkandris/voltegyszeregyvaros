import pytest

from citylapse.osm import signed_area
from citylapse.roofs import FLAT_ROOF_MIN_AREA_M2, hip_roof

SQUARE = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)]


def test_hip_roof_shrinks_toward_centroid_and_rises():
    roof = hip_roof(SQUARE, eave_z=6.0)
    assert len(roof.ridge) == 4
    xs = [p[0] for p in roof.ridge]
    assert min(xs) > 0 and max(xs) < 10
    assert roof.ridge_z > 6.0


def test_hip_roof_keeps_orientation():
    roof = hip_roof(SQUARE, eave_z=0.0)
    assert signed_area(roof.ridge) > 0


def test_hip_roof_height_is_bounded():
    small = hip_roof([(0, 0), (3, 0), (3, 3), (0, 3)], eave_z=0.0)
    big = hip_roof([(0, 0), (25, 0), (25, 20), (0, 20)], eave_z=0.0)
    assert 1.0 <= small.ridge_z <= big.ridge_z <= 8.0


def test_large_footprints_get_flat_roof():
    side = FLAT_ROOF_MIN_AREA_M2 ** 0.5 + 1
    assert hip_roof([(0, 0), (side, 0), (side, side), (0, side)], eave_z=3.0) is None


def test_ridge_ratio_parameter():
    roof = hip_roof(SQUARE, eave_z=0.0, ridge_ratio=0.0)
    assert all(p == pytest.approx((5.0, 5.0)) for p in roof.ridge)


def test_house_profile_keeps_total_height_with_hip_roof():
    from citylapse.roofs import house_profile

    eave_z, roof = house_profile(SQUARE, base_z=100.0, height=8.0)
    assert roof.ridge_z == pytest.approx(108.0)  # az OSM-magasság a tetőt is tartalmazza
    assert 100.0 < eave_z < roof.ridge_z


@pytest.mark.parametrize(
    ("ring", "height"),
    [([(0, 0), (20, 0), (20, 20), (0, 20)], 6.0),  # nagy alapterület, alacsony ház
     (SQUARE, 3.0),  # garázs
     (SQUARE, 1.0)],  # a minimális falnál is alacsonyabb
)
def test_house_profile_never_exceeds_total_height(ring, height):
    from citylapse.roofs import house_profile

    eave_z, roof = house_profile(ring, base_z=0.0, height=height)
    top = roof.ridge_z if roof else eave_z
    assert top == pytest.approx(height) or top < height
    assert eave_z <= height


def test_too_low_for_a_roof_becomes_flat():
    from citylapse.roofs import house_profile

    assert house_profile(SQUARE, base_z=0.0, height=3.0) == (3.0, None)


def test_house_profile_flat_roof_uses_full_height():
    from citylapse.roofs import house_profile

    big = [(0, 0), (40, 0), (40, 40), (0, 40)]
    assert house_profile(big, base_z=5.0, height=12.0) == (17.0, None)


def test_wall_shows_above_the_plinth_on_a_slope():
    """2026-11-02 (a tulajdonos a végleges filmről, a Belgrád-székesegyház mellett: „a cserepes
    tetős házak … a földben vannak javarészt, csak a tetejük lóg ki”): a 478459009-es ház
    lejtőn áll, 1,6 m-es lábazattal; a MIN_WALL_M a talptól számított, így az eresz csak 0,9 m-rel
    volt a lábazat fölött, a tető 4,7 m. A fal legalább MIN_WALL_M a lábazat tetejétől, a gerinc
    a helyén marad."""
    from citylapse.roofs import MIN_WALL_M, house_profile

    ring = [(0.0, 0.0), (16.0, 0.0), (16.0, 12.0), (0.0, 12.0)]
    eave, roof = house_profile(ring, 100.0, 7.2, plinth=1.6)
    assert eave >= 100.0 + 1.6 + MIN_WALL_M - 1e-9
    assert roof is not None and roof.ridge_z == pytest.approx(107.2)


def test_growth_top_is_the_eave_or_the_top_of_the_mesh():
    """Fowler/Google k24 #3: a kinövés felső határa (roofs.growth_top) mindig szám: a kontyolt
    tetős háznál az eresz, a lapos tetősnél a talp + a massing magassága, a templomnál a torony
    sisakjának csúcsa – a Blender háló teteje (a tests/test_grow_node.py a hálón is méri; a
    Python eddig a templomnál a hajó gerincét vette, Szentendrén 16 templomnál 21–40 m-rel
    alacsonyabbat)."""
    from citylapse.roofs import growth_eave, growth_top
    from citylapse.style import massing

    ring = [[0.0, 0.0], [16.0, 0.0], [16.0, 12.0], [0.0, 12.0]]
    house = {"id": 1, "base_z": 100.0, "height": 7.0, "year": 1800.0, "kind": "house",
             "footprint": ring}
    assert growth_top(house) == growth_eave(house) < 100.0 + massing(house)[0]
    big = [[0.0, 0.0], [60.0, 0.0], [60.0, 60.0], [0.0, 60.0]]  # lapos tető
    block = {**house, "footprint": big, "kind": "apartments"}
    assert growth_eave(block) is None
    assert growth_top(block) == pytest.approx(100.0 + massing(block)[0])
    church = {**house, "kind": "church", "height": 14.0, "name": "Templom"}
    nave, tower = massing(church)
    assert tower is not None and tower.spire_z > 100.0 + nave
    assert growth_top(church) == pytest.approx(tower.spire_z)


def test_grow_row_gathers_every_growth_parameter():
    """Fowler/Google k24 #3: a grow.GrowRow a sor minden kinövési paraméterét viszi – a
    check_wall_first és a tools/grow_measure kézi szótára elhagyta a `wall`, `regrow`, `sink`
    kulcsot, így az elhagyott és az újjáépülő háznál mást számolt."""
    from citylapse.grow import GrowRow
    from citylapse.roofs import growth_top
    from citylapse.timeline import building_z, lid_shown

    ring = [[0.0, 0.0], [16.0, 0.0], [16.0, 12.0], [0.0, 12.0]]
    row = {"id": 1, "base_z": 100.0, "height": 7.0, "year": 1700.0, "kind": "house",
           "footprint": ring, "gone_from": 1800.0, "rebuild": 1830.0, "abandoned": True,
           "regrow_years": 2.0, "sink_years": 3.0, "slope_top": 0.3}
    g = GrowRow.from_row(row)
    assert (g.times["wall"], g.times["regrow"], g.times["sink"], g.slope_top, g.top) == (
        False, 2.0, 3.0, 0.3, growth_top(row))
    kw = {"base": 100.0, "height": g.height, "year": 1700.0, "gone": 1800.0,
          "rebuild": 1830.0, "wall": False, "regrow": 2.0, "sink": 3.0, "eave": g.top}
    for now in (1750.0, 1801.5, 1829.0, 1829.5, 1831.0):
        assert g.wall_top(now) == building_z(g.top, now=now, **kw)
        assert g.lid(now) is lid_shown(now=now, slope_top=0.3, **kw)


# --- k7 #492: a nagy csarnok fűrészfogas teteje ---

def _hall(w: float = 300.0, h: float = 120.0, kind: str = "industrial") -> dict:
    """k8 (#502): a tető a konfig szabályából (roofs.apply_hall_roofs), nem általános szabályból."""
    from citylapse.roofs import apply_hall_roofs

    b = {"id": 7, "kind": kind, "year": 1965, "base_z": 100.0, "height": 8.0,
         "footprint": [[0.0, 0.0], [w, 0.0], [w, h], [0.0, h]]}
    apply_hall_roofs([b], [{"roof": "sawtooth", "source": "[becslés] teszt"}])
    return b


def test_big_flat_hall_gets_sawtooth_teeth_along_its_long_axis():
    from citylapse.roofs import (
        HALL_TOOTH_H_M,
        building_roof,
        growth_top,
        hall_teeth,
        has_hall_teeth,
    )

    b = _hall()
    assert has_hall_teeth(b)
    faces = hall_teeth(b)
    roof_z = building_roof(b)[0]
    glass = [pts for pts, kind in faces if kind == "glass"]
    assert len(glass) >= 6 and len(faces) == 4 * len(glass)
    for pts in glass:  # a fog a hosszabb (x) tengellyel párhuzamos, a lábnyomon belül
        xs, ys = {p[0] for p in pts}, {round(p[1], 6) for p in pts}
        assert len(ys) == 1 and 0 < min(xs) and max(xs) < 300
        assert {p[2] for p in pts} == {roof_z, roof_z + HALL_TOOTH_H_M}
    assert growth_top(b) == pytest.approx(roof_z + HALL_TOOTH_H_M)


def test_small_or_non_hall_buildings_keep_their_roof():
    from citylapse.roofs import hall_teeth, has_hall_teeth

    assert not has_hall_teeth(_hall(100.0, 100.0))  # 10 000 m² < HALL_TEETH_M2
    assert not has_hall_teeth(_hall(kind="retail"))
    assert hall_teeth(_hall(kind="retail")) == []
