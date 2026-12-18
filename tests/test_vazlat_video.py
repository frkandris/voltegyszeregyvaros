import pytest


@pytest.fixture
def video():
    # A még hiányzó modul tesztenként bukjon, ne a teljes tesztgyűjtés álljon meg.
    from tools import vazlat_video

    return vazlat_video


def test_frame_plan_keeps_every_frame_at_the_original_fps(video):
    """Az eredeti sebességnél a legutolsó kocka is megmarad."""
    assert video.frame_plan(25, 24, 24) == list(range(25))


def test_frame_plan_samples_from_zero_without_adding_the_last_frame(video):
    """A ritkítás a nulláról indul; nincs külön odatoldott zárókocka."""
    assert video.frame_plan(26, 24, 12) == list(range(0, 26, 2))
    assert video.frame_plan(26, 24, 8) == list(range(0, 26, 3))


def test_frame_plan_rounds_the_section_start_and_clips_the_end(video):
    """A szakasz saját kezdőkockájától lépünk, a jobb szél már nem része."""
    assert video.frame_plan(100, 24, 12, section=(0.13, 0.5)) == [3, 5, 7, 9, 11]
    assert video.frame_plan(100, 24, 12, section=(4.0, 9.0)) == [96, 98]


def test_frame_plan_rejects_bad_rates_and_sections(video):
    """Nem osztó sebesség, üres, fordított vagy filmen túli szakasz: hiba."""
    with pytest.raises(ValueError):
        video.frame_plan(48, 24, 10)
    for section in ((1.0, 1.0), (1.5, 1.0), (2.0, 3.0), (3.0, 4.0)):
        with pytest.raises(ValueError):
            video.frame_plan(48, 24, 12, section=section)


def test_video_size_matches_orientation_and_has_even_sides(video):
    """Fekvő és álló előnézet; más aránynál is kódolható, páros oldalak."""
    assert video.video_size(16 / 9) == (960, 540)
    assert video.video_size(9 / 16) == (540, 960)
    for aspect in (1.0, 4 / 3, 1.37):
        w, h = video.video_size(aspect)
        assert isinstance(w, int) and isinstance(h, int)
        assert w > 0 and h > 0 and w % 2 == h % 2 == 0


def test_chunks_are_balanced_ordered_and_never_empty(video):
    """Nem érték szerint darabolunk: a ritkított lista sorrendje is megmarad."""
    for frames, n in ((list(range(0, 22, 2)), 3), ([9, 2, 8], 8), ([7], 1), ([], 4)):
        parts = video.chunks(frames, n)
        assert isinstance(parts, list) and len(parts) <= n
        assert all(isinstance(p, list) and p for p in parts)
        assert [f for p in parts for f in p] == frames
        if parts:
            assert max(map(len, parts)) - min(map(len, parts)) <= 1
