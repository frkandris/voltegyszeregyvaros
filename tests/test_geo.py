import math

import pytest

from citylapse.geo import LocalProjection, lonlat_to_tile, terrarium_elevation, tile_to_lonlat


def test_projection_origin_is_zero():
    proj = LocalProjection(47.669, 19.075)
    assert proj.to_xy(47.669, 19.075) == pytest.approx((0.0, 0.0))


def test_projection_one_degree_north_is_about_111_km():
    proj = LocalProjection(47.0, 19.0)
    x, y = proj.to_xy(48.0, 19.0)
    assert x == pytest.approx(0.0)
    assert y == pytest.approx(111_195, rel=1e-3)


def test_projection_east_shrinks_with_latitude():
    proj = LocalProjection(60.0, 0.0)
    x, _ = proj.to_xy(60.0, 1.0)
    assert x == pytest.approx(111_195 * math.cos(math.radians(60)), rel=1e-3)


def test_projection_roundtrip():
    proj = LocalProjection(47.669, 19.075)
    lat, lon = proj.to_latlon(*proj.to_xy(47.68, 19.06))
    assert (lat, lon) == pytest.approx((47.68, 19.06))


def test_lonlat_to_tile_known_value():
    # Zoom 1: a (0,0) pont a 2x2-es rács közepén van.
    assert lonlat_to_tile(0.0, 0.0, 1) == pytest.approx((1.0, 1.0))


def test_tile_roundtrip():
    x, y = lonlat_to_tile(19.075, 47.669, 14)
    lon, lat = tile_to_lonlat(x, y, 14)
    assert (lon, lat) == pytest.approx((19.075, 47.669))


def test_terrarium_elevation():
    # Terrarium: (R * 256 + G + B / 256) - 32768
    assert terrarium_elevation(128, 0, 0) == 0.0
    assert terrarium_elevation(128, 100, 128) == pytest.approx(100.5)
    assert terrarium_elevation(127, 255, 0) == -1.0


def test_centroid_of_vertices():
    from citylapse.geo import centroid

    assert centroid([(0, 0), (10, 0), (10, 10), (0, 10)]) == pytest.approx((5, 5))


def test_expand_bbox_by_metres():
    from citylapse.geo import expand_bbox

    bb = {"south": 47.0, "west": 19.0, "north": 47.1, "east": 19.1}
    out = expand_bbox(bb, 1000)
    assert out["north"] - bb["north"] == pytest.approx(1000 / 111_195, rel=1e-3)
    assert bb["south"] - out["south"] == pytest.approx(1000 / 111_195, rel=1e-3)
    # kelet-nyugat irányban a szélességi körön mért fok nagyobb
    assert out["east"] - bb["east"] > out["north"] - bb["north"]


def test_expand_bbox_zero_margin_is_identity():
    from citylapse.geo import expand_bbox

    bb = {"south": 47.0, "west": 19.0, "north": 47.1, "east": 19.1}
    assert expand_bbox(bb, 0) == bb


def test_point_in_ring():
    from citylapse.geo import point_in_ring

    sq = [(0, 0), (10, 0), (10, 10), (0, 10)]
    assert point_in_ring((5, 5), sq)
    assert not point_in_ring((15, 5), sq)
    assert not point_in_ring((5, -1), sq)


def test_distance_to_ring_is_zero_inside_and_edge_distance_outside():
    from citylapse.geo import distance_to_ring

    sq = [(0, 0), (400, 0), (400, 400), (0, 400)]
    assert distance_to_ring((200, 200), sq) == 0.0
    assert distance_to_ring((405, 200), sq) == pytest.approx(5.0)
    assert distance_to_ring((403, 404), sq) == pytest.approx(5.0)


def test_segment_index_finds_nearest_polyline_within_reach():
    from citylapse.geo import SegmentIndex

    idx = SegmentIndex([[(0, 0), (1000, 0)], [(0, 500), (0, 900)]], cell=100.0)
    assert idx.distance((500, 30), reach=200) == pytest.approx(30)
    assert idx.distance((-20, 700), reach=200) == pytest.approx(20)
    assert idx.distance((500, 300), reach=100) is None  # nincs út a közelben


def test_point_along_polyline():
    from citylapse.geo import point_along

    (x, y), heading = point_along([(0, 0), (10, 0), (10, 10)], 15.0)
    assert (x, y) == pytest.approx((10.0, 5.0)) and heading == pytest.approx(0.0)  # észak felé
    (x, y), heading = point_along([(0, 0), (10, 0)], 4.0)
    assert heading == pytest.approx(90.0)  # kelet felé


def test_dedupe_parallel_keeps_one_of_two_parallel_tracks_and_drops_short_spurs():
    from citylapse.geo import dedupe_parallel

    main = [(0.0, 0.0), (1000.0, 0.0)]
    twin = [(0.0, 6.0), (900.0, 6.0)]  # második vágány 6 m-re
    branch = [(500.0, 0.0), (500.0, 800.0)]  # leágazás: másfelé megy, marad
    spur = [(100.0, 30.0), (140.0, 30.0)]  # rövid kitérő
    kept = dedupe_parallel([twin, spur, branch, main], tol=25.0, min_length=80.0)
    assert kept == [main, branch]


def test_main_network_keeps_only_lines_connected_to_the_longest():
    from citylapse.geo import main_network

    main = [(0.0, 0.0), (1000.0, 0.0)]
    branch = [(1010.0, 5.0), (1010.0, 400.0)]  # a végpontja a fővonal mellett
    museum = [(0.0, 3000.0), (500.0, 3000.0)]  # külön kisvasút (skanzen)
    assert main_network([museum, branch, main], reach=30.0) == [main, branch]


def test_route_to_chains_connected_lines_ending_at_the_goal():
    from citylapse.geo import route_to

    a = [(0.0, 0.0), (1000.0, 0.0)]  # távoli szakasz
    b = [(1500.0, 0.0), (1010.0, 0.0)]  # fordított irányú darab, a végállomás felé
    c = [(1500.0, 10.0), (1500.0, 600.0)]  # leágazás máshova
    route = route_to([c, a, b], goal=(1500.0, 0.0), reach=30.0)
    assert route[-1] == (1500.0, 0.0) and route[0] == (0.0, 0.0)


def test_densify_inserts_points_so_ribbons_follow_the_terrain():
    from citylapse.geo import densify

    out = densify([(0.0, 0.0), (100.0, 0.0), (100.0, 5.0)], step=10.0)
    assert out[0] == (0.0, 0.0) and out[-1] == (100.0, 5.0)
    assert max(math.dist(a, b) for a, b in zip(out, out[1:], strict=False)) <= 10.0 + 1e-9
    assert (100.0, 0.0) in out  # a töréspontok megmaradnak


def test_arrow_polygons_shaft_segments_then_a_head_reaching_the_tip():
    """A tulajdonos: a front-jelenet érthetetlen – kirajzolódó nyíl (kutatás: 2–3 s/nyíl)."""
    from citylapse.geo import arrow_polygons

    polys = arrow_polygons((0.0, 0.0), (1000.0, 0.0), width=60.0, head_len=150.0,
                           head_width=180.0, segments=5)
    assert len(polys) == 6 and len(polys[-1]) == 3
    assert polys[-1][1] == pytest.approx((1000.0, 0.0))  # a hegy a célpontban
    assert max(p[0] for p in polys[-2]) == pytest.approx(850.0)  # a szár a fej tövéig
