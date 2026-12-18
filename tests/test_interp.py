import pytest

from citylapse.interp import piecewise


def test_piecewise_linear_and_clamped():
    keys = [(0, 10), (10, 20), (20, 40)]
    assert piecewise(keys, -5) == 10
    assert piecewise(keys, 5) == pytest.approx(15)
    assert piecewise(keys, 15) == pytest.approx(30)
    assert piecewise(keys, 99) == 40


def test_piecewise_with_easing():
    assert piecewise([(0, 0), (10, 100)], 5, ease=lambda t: t * t) == pytest.approx(25)


@pytest.mark.parametrize("keys", [[(0, 1)], [(5, 1), (5, 2)], [(5, 1), (1, 2)]])
def test_piecewise_validation(keys):
    from citylapse.interp import validate_keys

    with pytest.raises(ValueError):
        validate_keys(keys)
