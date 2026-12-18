import pytest

from citylapse.terrain import HeightGrid


def _grid():
    # 3x2 rács, 10 m lépésköz, origó (-10, 0)
    return HeightGrid(x0=-10.0, y0=0.0, step=10.0, nx=3, ny=2, z=[0, 10, 20, 100, 110, 120])


def test_sample_at_grid_points():
    g = _grid()
    assert g.sample(-10, 0) == pytest.approx(0)
    assert g.sample(10, 10) == pytest.approx(120)


def test_bilinear_interpolation():
    g = _grid()
    assert g.sample(-5, 5) == pytest.approx((0 + 10 + 100 + 110) / 4)


def test_sample_clamps_outside():
    g = _grid()
    assert g.sample(-100, -100) == pytest.approx(0)
    assert g.sample(100, 100) == pytest.approx(120)


def test_min_under_polygon_uses_vertices_and_centroid():
    g = _grid()
    assert g.min_under([(-10, 0), (0, 0), (0, 10)]) == pytest.approx(0)


def test_z_length_must_match():
    with pytest.raises(ValueError):
        HeightGrid(x0=0, y0=0, step=1, nx=2, ny=2, z=[1, 2, 3])


def test_dict_roundtrip():
    g = _grid()
    assert HeightGrid.from_dict(g.to_dict()).sample(-5, 5) == pytest.approx(g.sample(-5, 5))


def test_from_sampler():
    g = HeightGrid.from_sampler(lambda x, y: x + y, x0=0, y0=0, step=1, nx=2, ny=2)
    assert g.z == [0, 1, 1, 2]


@pytest.mark.parametrize(("nx", "ny"), [(1, 3), (3, 1)])
def test_grid_needs_at_least_2x2(nx, ny):
    with pytest.raises(ValueError):
        HeightGrid(x0=0, y0=0, step=1, nx=nx, ny=ny, z=[0.0] * (nx * ny))


def test_grid_needs_positive_step():
    with pytest.raises(ValueError):
        HeightGrid(x0=0, y0=0, step=0, nx=2, ny=2, z=[0.0] * 4)


def test_at_is_row_major_from_south():
    assert _grid().at(2, 1) == 120


def test_exaggerated_scales_heights_around_base_level():
    g = _grid().exaggerated(base=10.0, factor=2.0)
    assert g.at(0, 0) == pytest.approx(10 + (0 - 10) * 2)
    assert g.at(2, 1) == pytest.approx(10 + (120 - 10) * 2)
    assert (g.nx, g.ny, g.step) == (3, 2, 10.0)


def test_exaggerate_z_matches_grid():
    from citylapse.terrain import exaggerate

    assert exaggerate(120, base=10, factor=2) == _grid().exaggerated(10, 2).at(2, 1)


def test_sky_view_is_one_on_flat_ground_and_lower_in_a_valley():
    from citylapse.terrain import sky_view

    flat = HeightGrid(x0=0, y0=0, step=10, nx=9, ny=9, z=[0.0] * 81)
    assert all(v == pytest.approx(1.0) for v in sky_view(flat, radius=40))
    # V alakú völgy (a középső oszlop a legmélyebb)
    valley = HeightGrid(x0=0, y0=0, step=10, nx=9, ny=9,
                        z=[abs(i - 4) * 10.0 for j in range(9) for i in range(9)])
    svf = sky_view(valley, radius=40)
    bottom, ridge = svf[4 * 9 + 4], svf[4 * 9 + 0]
    assert bottom < 0.9 and bottom < ridge


def test_sky_view_matches_formula_in_a_conical_basin():
    import math

    from citylapse.terrain import sky_view

    n, step = 41, 1.0
    c = n // 2
    z = [math.hypot(i - c, j - c) * step for j in range(n) for i in range(n)]  # 45°-os kúp
    svf = sky_view(HeightGrid(x0=0, y0=0, step=step, nx=n, ny=n, z=z), radius=15)
    assert svf[c * n + c] == pytest.approx(1 - math.sin(math.radians(45)), abs=0.02)


def _slope_grid(rise):
    # 10 m-es telek, kelet felé `rise` métert emelkedik
    return HeightGrid(x0=0.0, y0=0.0, step=10.0, nx=2, ny=2, z=[0.0, rise, 0.0, rise])


SQUARE = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)]


def test_seat_buildings_add_the_slope_drop_to_the_wall_height():
    """8. kör (a tulajdonos: „az egyik templom félig földben van”): lejtőn a falmagasság a
    telek legmagasabb pontjától számít, a ház a lejtés esésével magasabb (lábazat)."""
    from citylapse.terrain import seat_buildings

    b = {"id": 1, "base_z": 0.0, "height": 10.0, "footprint": SQUARE}
    (seated,) = seat_buildings([b], _slope_grid(9.0), water=0.0, factor=1.0)
    assert seated["base_z"] == 0.0 and seated["height"] == pytest.approx(19.0)
    assert seated["base_z"] + seated["height"] - 9.0 == pytest.approx(b["height"])
    assert b["height"] == 10.0  # a bemenet nem változik


def test_seat_buildings_leave_flat_and_barely_sloping_plots_alone():
    """Sík terepen (és SLOPE_MIN_M alatti esésnél) a magasság marad; az alj a vízszint körül
    ugyanúgy túlhangsúlyozva, mint a terep (terrain.exaggerate)."""
    from citylapse.terrain import SLOPE_MIN_M, exaggerate, seat_buildings

    b = {"id": 1, "base_z": 5.0, "height": 10.0, "footprint": SQUARE}
    flat = HeightGrid(x0=0.0, y0=0.0, step=10.0, nx=2, ny=2, z=[10.0] * 4)
    (seated,) = seat_buildings([b], flat, water=0.0, factor=2.0)
    assert seated["base_z"] == exaggerate(5.0, 0.0, 2.0) == 10.0
    assert seated["height"] == 10.0
    (gentle,) = seat_buildings([{**b, "base_z": 0.0}], _slope_grid(SLOPE_MIN_M), water=0.0,
                               factor=1.0)
    assert gentle["height"] == 10.0
    (sunk,) = seat_buildings([{**b, "base_z": 3.0}], _slope_grid(0.0), water=0.0, factor=1.0)
    assert sunk["height"] == 10.0  # a ház a terep fölött áll: nem rövidül


def test_seat_buildings_records_the_plinth_on_a_slope():
    """9. kör (kritika-k9 P1-3): a lejtő miatti lábazat magassága (`plinth`) a házon marad, a
    Blender kőszínű támfalként rajzolja; sík telken nincs."""
    from citylapse.terrain import HeightGrid, seat_buildings

    grid = HeightGrid(x0=0.0, y0=0.0, step=10.0, nx=3, ny=3, z=[0, 0, 0, 5, 5, 5, 10, 10, 10])
    house = {"footprint": [[0, 0], [10, 0], [10, 20], [0, 20]], "base_z": 0.0, "height": 6.0}
    flat = {"footprint": [[0, 0], [10, 0], [10, 1], [0, 1]], "base_z": 0.0, "height": 6.0}
    seated, level = seat_buildings([house, flat], grid, water=-100.0, factor=1.0)
    assert seated["plinth"] == pytest.approx(10.0) and seated["height"] == pytest.approx(16.0)
    assert "plinth" not in level


def test_seated_buildings_rise_above_the_terrain_mesh_everywhere():
    """k20 (a tulajdonos: „látszik, hogy a templom és a házak is félig a földben vannak”): a
    lejtőn a falmagasság eddig a sarkok bilineáris mintájától számított, a terepháló háromszögei
    a sarkok között és az átló mentén ennél magasabbak voltak (a mobilgát lyukának oka, k19). A
    ház teteje mindenhol legalább a teljes saját magasságával a háló fölött, az alja a háló
    alatt."""
    from citylapse.terrain import HeightGrid, seat_buildings

    grid = HeightGrid(x0=0.0, y0=0.0, step=30.0, nx=2, ny=2, z=[100.0, 100.0, 100.0, 112.0])
    ring = [[6.0, 6.0], [24.0, 6.0], [24.0, 24.0], [6.0, 24.0]]
    (b,) = seat_buildings([{"id": 1, "footprint": ring, "base_z": 100.0, "height": 8.0}],
                          grid, water=90.0, factor=1.0)
    pts = [(6 + 18 * i / 6, 6 + 18 * j / 6) for i in range(7) for j in range(7)]
    top = max(grid.sample_bounds(x, y)[1] for x, y in pts)
    assert b["base_z"] + b["height"] >= top + 8.0 - 1e-6
    assert b["base_z"] <= min(grid.sample_bounds(x, y)[0] for x, y in pts) + 1e-6


def test_seated_building_covers_an_interior_terrain_peak():
    """Codex k20 #5: 3×3-as, 5 m-es rács, középen 10 m-es csúcs, körben 0 – a [0, 10]²
    alaprajzon az 5 m-es mintavétel legfeljebb 5 m-t látott, a 4 m-es ház teteje a csúcs
    alatt maradt. A háló belső csúcsa is minta."""
    from citylapse.terrain import HeightGrid, seat_buildings

    grid = HeightGrid(x0=0.0, y0=0.0, step=5.0, nx=3, ny=3,
                      z=[0.0, 0.0, 0.0, 0.0, 10.0, 0.0, 0.0, 0.0, 0.0])
    ring = [[0.0, 0.0], [10.0, 0.0], [10.0, 10.0], [0.0, 10.0]]
    (b,) = seat_buildings([{"id": 1, "footprint": ring, "base_z": 0.0, "height": 4.0}],
                          grid, water=-10.0, factor=1.0)
    assert b["base_z"] + b["height"] >= 10.0 + 4.0 - 1e-6


def test_footprint_samples_include_grid_line_and_diagonal_crossings():
    from citylapse.terrain import HeightGrid, footprint_samples

    grid = HeightGrid(x0=0.0, y0=0.0, step=10.0, nx=3, ny=3, z=[0.0] * 9)
    pts = footprint_samples([(1.0, 2.0), (19.0, 2.0), (19.0, 4.0), (1.0, 4.0)], grid, step=50.0)
    assert any(abs(x - 10.0) < 1e-9 and abs(y - 2.0) < 1e-9 for x, y in pts)  # rácsvonal
    assert any(abs(x - 2.0) < 1e-9 and abs(y - 2.0) < 1e-9 for x, y in pts)  # átló (x = y)
    assert any(abs(x - 8.0) < 1e-9 and abs(y - 2.0) < 1e-9 for x, y in pts)  # átló (x + y = 10)
