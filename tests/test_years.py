import pytest

from citylapse.years import ProxyYearModel, parse_osm_date


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1752", 1752),
        ("1752-05-01", 1752),
        ("1752-05", 1752),
        ("~1752", 1752),
        ("c. 1752", 1752),
        ("C1752", 1752),
        ("before 1800", 1800),
        ("1750..1760", 1755),
        ("1750s", 1755),
        ("18th century", 1750),
        ("mid 18th century", 1750),
        (" 1900 ", 1900),
    ],
)
def test_parse_osm_date(raw, expected):
    assert parse_osm_date(raw) == expected


@pytest.mark.parametrize("raw", [None, "", "unknown", "yes", "12345", "0800"])
def test_parse_osm_date_rejects_garbage(raw):
    assert parse_osm_date(raw) is None


def _model():
    # távolság (m) → évszám töréspontok
    return ProxyYearModel(stops=[(0, 1700), (500, 1800), (1500, 1980)], jitter=10)


def test_proxy_year_interpolates_between_stops():
    m = ProxyYearModel(stops=[(0, 1700), (1000, 1900)], jitter=0)
    assert m.year(500, osm_id=1) == 1800


def test_proxy_year_clamps_outside_stops():
    m = ProxyYearModel(stops=[(0, 1700), (1000, 1900)], jitter=0)
    assert m.year(-5, osm_id=1) == 1700
    assert m.year(5000, osm_id=1) == 1900


def test_proxy_year_is_deterministic():
    m = _model()
    assert m.year(700, osm_id=42) == m.year(700, osm_id=42)


def test_proxy_year_jitter_is_bounded_and_varies():
    m = _model()
    base = ProxyYearModel(stops=m.stops, jitter=0).year(700, osm_id=0)
    years = {m.year(700, osm_id=i) for i in range(200)}
    assert all(abs(y - base) <= 10 for y in years)
    assert len(years) > 5


def test_proxy_model_requires_sorted_stops():
    with pytest.raises(ValueError):
        ProxyYearModel(stops=[(500, 1800), (0, 1700)], jitter=0)


def test_proxy_model_requires_two_stops():
    with pytest.raises(ValueError):
        ProxyYearModel(stops=[(0, 1700)], jitter=0)


def test_cluster_noise_is_smooth_bounded_and_deterministic():
    from citylapse.years import cluster_noise

    vals = [cluster_noise(x, 37.0, scale=200.0) for x in range(0, 2000, 10)]
    assert all(-1.0 <= v <= 1.0 for v in vals)
    assert max(abs(a - b) for a, b in zip(vals, vals[1:], strict=False)) < 0.15  # sima
    assert max(vals) - min(vals) > 0.5  # de változik
    assert cluster_noise(123.0, 456.0, scale=200.0) == cluster_noise(123.0, 456.0, scale=200.0)


def test_clustered_jitter_makes_neighbours_share_their_year():
    # szomszédos házak (10 m) közel egy évben, a távoliak (1 km) eltérhetnek
    m = ProxyYearModel(stops=[(0, 1800), (10_000, 1800)], jitter=40, cluster_m=250.0,
                       cluster_weight=1.0)
    a = m.year(500, osm_id=1, xy=(1000.0, 1000.0))
    b = m.year(500, osm_id=2, xy=(1010.0, 1000.0))
    assert abs(a - b) <= 3
    spread = {m.year(500, osm_id=3, xy=(1000.0 + k * 900, 1000.0)) for k in range(12)}
    assert max(spread) - min(spread) > 20
