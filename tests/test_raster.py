import pytest

from citylapse.raster import Raster


def _raster():
    # 10×10 pixel a (0,0)–(100,100) m területen: 10 m/pixel, a 0. sor északon
    return Raster(width=10, height=10, x0=0, y0=0, x1=100, y1=100, fill=(0, 0, 0, 0))


def test_pixel_mapping_north_up():
    r = _raster()
    assert r.to_pixel(5, 95) == (0, 0)
    assert r.to_pixel(95, 5) == (9, 9)


def test_fill_polygon_colors_inside_only():
    r = _raster()
    r.fill_polygon([(20, 20), (60, 20), (60, 60), (20, 60)], (1, 2, 3, 4))
    assert r.get(*r.to_pixel(40, 40)) == (1, 2, 3, 4)
    assert r.get(*r.to_pixel(80, 80)) == (0, 0, 0, 0)


def test_fill_concave_polygon_even_odd():
    r = _raster()
    # U alak: a bemélyedés közepe nem színeződik
    r.fill_polygon([(10, 10), (90, 10), (90, 90), (70, 90), (70, 30), (30, 30), (30, 90),
                    (10, 90)], (9, 9, 9, 9))
    assert r.get(*r.to_pixel(50, 60)) == (0, 0, 0, 0)
    assert r.get(*r.to_pixel(20, 60)) == (9, 9, 9, 9)


def test_draw_line_has_width():
    r = _raster()
    r.draw_line([(5, 45), (95, 45)], width=10, color=(7, 7, 7, 7))  # pixelsor közepén
    assert r.get(*r.to_pixel(50, 45)) == (7, 7, 7, 7)
    assert r.get(*r.to_pixel(50, 80)) == (0, 0, 0, 0)


def test_png_export_size():
    from citylapse.png import decode_png

    img = decode_png(_raster().to_png())
    assert (img.width, img.height) == (10, 10)


def test_raster_rejects_bad_extent():
    with pytest.raises(ValueError):
        Raster(width=10, height=10, x0=10, y0=0, x1=0, y1=10)
