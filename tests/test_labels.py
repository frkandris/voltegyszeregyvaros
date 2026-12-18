import pytest

from citylapse.labels import label_appearance


def test_scale_is_proportional_to_camera_distance():
    s1, _ = label_appearance((0, 0, 0), cam=(0, -1500, 0), target=(0, 0, 0), ref_distance=1500)
    s2, _ = label_appearance((0, 0, 0), cam=(0, -300, 0), target=(0, 0, 0), ref_distance=1500)
    assert s1 == pytest.approx(1.0)
    assert s2 == pytest.approx(0.2)  # közelről kisebb világméret → a képen ugyanakkora


def test_alpha_fades_with_distance_from_camera_target():
    kw = {"cam": (0, -1000, 500), "ref_distance": 1500, "near": 900, "fade": 300}
    assert label_appearance((100, 0, 0), target=(0, 0, 0), **kw)[1] == 1.0
    assert label_appearance((1500, 0, 0), target=(0, 0, 0), **kw)[1] == 0.0
    mid = label_appearance((1050, 0, 0), target=(0, 0, 0), **kw)[1]
    assert 0 < mid < 1


def test_alpha_uses_horizontal_distance_only():
    kw = {"cam": (0, -1000, 500), "ref_distance": 1500, "near": 900, "fade": 300}
    assert label_appearance((0, 0, 800), target=(0, 0, 0), **kw)[1] == 1.0


def test_project_point_straight_ahead_is_centre():
    from citylapse.labels import project

    x, y = project((0, 100, 0), cam=(0, 0, 0), target=(0, 1, 0), lens_mm=35,
                   overlay_lens_mm=35)
    assert (x, y) == pytest.approx((0.0, 0.0))


def test_project_right_and_up():
    from citylapse.labels import project

    x, y = project((10, 100, 5), cam=(0, 0, 0), target=(0, 1, 0), lens_mm=35,
                   overlay_lens_mm=35)
    assert x == pytest.approx(0.1) and y == pytest.approx(0.05)


def test_project_scales_with_lens_ratio():
    from citylapse.labels import project

    x, _ = project((10, 100, 0), cam=(0, 0, 0), target=(0, 1, 0), lens_mm=70,
                   overlay_lens_mm=35)
    assert x == pytest.approx(0.2)  # hosszabb objektív: nagyobb a kép


def test_project_behind_camera_is_none():
    from citylapse.labels import project

    assert project((0, -10, 0), cam=(0, 0, 0), target=(0, 1, 0), lens_mm=35,
                   overlay_lens_mm=35) is None


def test_project_vertical_camera_keeps_off_axis_points_apart():
    from citylapse.labels import project

    kw = {"lens_mm": 35, "overlay_lens_mm": 35}
    # lefelé néz: a kép jobbja +X, a teteje +Y (Track To, UP_Y)
    x, y = project((10, 0, 0), cam=(0, 0, 100), target=(0, 0, 0), **kw)
    assert x == pytest.approx(0.1) and y == pytest.approx(0.0)
    x, y = project((0, 10, 0), cam=(0, 0, 100), target=(0, 0, 0), **kw)
    assert x == pytest.approx(0.0) and y == pytest.approx(0.1)
    # felfelé néz: a teteje továbbra is +Y, így a jobbja −X (Blender Track To tartaléka)
    x, y = project((10, 0, 200), cam=(0, 0, 100), target=(0, 0, 200), **kw)
    assert x == pytest.approx(-0.1) and y == pytest.approx(0.0)
    x, y = project((0, 10, 200), cam=(0, 0, 100), target=(0, 0, 200), **kw)
    assert x == pytest.approx(0.0) and y == pytest.approx(0.1)
    assert project((1, 0, 0), cam=(0, 0, 0), target=(0, 0, 0), **kw) is None  # nincs irány


def test_pin_segment_connects_foot_and_label():
    import math

    from citylapse.labels import pin_segment

    origin, angle, length = pin_segment(foot=(0.0, 0.0), top=(0.0, 2.0))
    assert origin == (0.0, 0.0) and angle == pytest.approx(0.0) and length == pytest.approx(2.0)
    # ferde tű: a felirat jobbra feljebb van (pl. a kép szélén, döntött kamerával)
    origin, angle, length = pin_segment(foot=(1.0, 1.0), top=(2.0, 2.0))
    assert length == pytest.approx(math.sqrt(2))
    # a +Y irányú egységtűt -45°-kal (óramutató szerint) forgatva a felirat felé mutat
    assert (-math.sin(angle), math.cos(angle)) == (pytest.approx(math.sqrt(0.5)),
                                                    pytest.approx(math.sqrt(0.5)))


def test_labels_outside_safe_area_or_on_the_hud_are_hidden():
    from citylapse.labels import in_safe_area

    assert in_safe_area(0.0, 0.0)
    assert not in_safe_area(0.50, 0.0)  # a jobb szélen: levágódna
    assert not in_safe_area(0.40, 0.23)  # a jobb felső sarokban az évszámra rajzolna
    assert not in_safe_area(0.0, -0.22)  # a fejezetcím sávjában


def test_safe_area_checks_the_whole_label_not_just_its_anchor():
    """Codex r36: a középre igazított hosszú felirat széle lógott ki a képből."""
    from citylapse.labels import in_safe_area

    assert in_safe_area(0.30, 0.0, text="FŐ TÉR", size=0.031)
    assert not in_safe_area(0.36, 0.0, text="BELGRADE CATHEDRAL · 1764", size=0.031)
    assert not in_safe_area(-0.36, 0.0, text="BELGRADE CATHEDRAL · 1764", size=0.031)
    # alulra igazított szöveg: a teteje ne érjen a felső HUD-ba
    assert in_safe_area(0.0, 0.15, text="FŐ TÉR", size=0.031)
    assert not in_safe_area(0.0, 0.18, text="FŐ TÉR", size=0.031)


def test_declutter_hides_later_labels_that_overlap_earlier_ones():
    """kritika-2: a „DUNA” és a „BELGRÁD-SZÉKESEGYHÁZ” egymásra csúszott a záróképen."""
    from citylapse.labels import declutter

    items = [(0, 0.0, 0.0, "BELGRÁD-SZÉKESEGYHÁZ"), (1, 0.05, 0.01, "DUNA"),
             (2, 0.30, 0.10, "SZIGET")]
    assert declutter(items, size=0.031) == {1}


def test_label_whose_pin_would_reach_into_the_caption_band_is_not_safe():
    from citylapse.labels import pin_clear_of_caption

    assert pin_clear_of_caption(foot_y=-0.10)
    assert not pin_clear_of_caption(foot_y=-0.20)


def test_layouts_keep_hud_and_labels_inside_the_frame():
    """A függőleges (TikTok) elrendezés: minden elem a képen és a biztonsági zónán belül."""
    from citylapse import blender_contract as c

    hor = c.layout("horizontal")
    assert c.icon_x("27,534", hor) < hor.population[0][0]  # az ikon a szám előtt
    for name, lay in c.LAYOUTS.items():
        hw, hh = lay.frame_half
        for (x, y), _size in (lay.title, lay.era, lay.year, lay.population, lay.caption,
                              lay.subtitle, lay.banner):
            assert abs(x) <= hw and abs(y) <= hh, name
        x_max, top, bottom = lay.safe
        assert x_max <= hw and bottom < top <= hh, name
        assert lay.resolution[0] / lay.resolution[1] == pytest.approx(hw / hh, rel=0.01)
    v = c.layout("vertical")
    # TikTok: a fejezetcím a HUD alatt, a helyszínfeliratok sávja fölött (nem lent)
    assert v.safe[1] < v.caption_band[0] - v.caption_band[1] / 2 < v.population[0][1]


def test_labels_fade_out_while_the_camera_moves():
    """A tulajdonos: a feliratok érthetetlenül tűnnek fel és el – mozgás közben ne
    villogjanak, csak a kamera megállásakor jelenjenek meg."""
    from citylapse.labels import stillness

    still = [((0.0, -1000.0, 500.0), (0.0, 0.0, 0.0))] * 13
    moving = [((k * 40.0, -1000.0, 500.0), (k * 40.0, 0.0, 0.0)) for k in range(13)]
    assert stillness(still) == 1.0
    assert stillness(moving) == 0.0


def test_pin_may_go_lower_right_of_a_left_aligned_caption_block():
    """4. kör: a tág kamerával a címkék tűje a feliratsáv magasságába esett – a felirattömbtől
    jobbra ez nem zavar."""
    from citylapse.labels import pin_clear_of_caption

    assert not pin_clear_of_caption(-0.12, -0.07, foot_x=-0.3, left_block=True)
    assert pin_clear_of_caption(-0.12, -0.07, foot_x=0.1, left_block=True)
    assert not pin_clear_of_caption(-0.23, -0.07, foot_x=0.1, left_block=True)
    assert not pin_clear_of_caption(-0.12, -0.07, foot_x=0.1)  # függőlegesen marad a régi


def test_top_caption_only_blocks_the_bottom_left_year_block():
    """kritika-k5 P1-3: a fejezetcím fent van, a kép alja szabad (csak az évszám tilos)."""
    from citylapse.labels import pin_clear_of_caption

    assert pin_clear_of_caption(-0.17, -0.19, foot_x=0.0, top_caption=True)
    assert not pin_clear_of_caption(-0.17, -0.19, foot_x=-0.4, top_caption=True)
    assert not pin_clear_of_caption(-0.20, -0.19, foot_x=0.0, top_caption=True)


def test_label_scale_is_shared_and_allows_the_prologue():
    """Kritika-k12 P2-3 (issue #29): a runtime a visszatekerésben 0-ra tette a címkék alfáját, a
    tervteszt nem – a városrésznevek nem jelentek meg. Egy közös label_scale: a prológusban is a
    nyugalom számít; a felirat nélküli zárás felé elhalványul; a runtime ezt hívja."""
    from pathlib import Path

    from citylapse.labels import label_scale

    assert label_scale(1.0, 7000, clear_frame=None, clear_fade=12, frame_end=6000) == 1.0
    assert label_scale(1.0, 100, clear_frame=106, clear_fade=12, frame_end=6000) == 0.5
    assert label_scale(0.0, 100, clear_frame=None, clear_fade=12, frame_end=6000) == 0.0
    # review k13: a felirat nélküli zárás a prológusra (frame_end után) nem hat
    assert label_scale(1.0, 6100, clear_frame=5900, clear_fade=12, frame_end=6000) == 1.0
    assert label_scale(1.0, 5990, clear_frame=5900, clear_fade=12, frame_end=6000) == 0.0
    runtime = (Path(__file__).resolve().parent.parent / "blender" / "runtime.py").read_text()
    assert "label_scale(" in runtime and "prológus: nincs" not in runtime


def test_label_fade_only_hides_labels_behind_the_prologue_title():
    """k14 (#56, kritika-k13 P1-1): a prológusban a középső cím súlya (1) nem nulláz minden
    címkét – csak a cím téglalapjába esőt; a fotó (cover) alatt mind eltűnik."""
    from citylapse.blender_contract import layout
    from citylapse.labels import label_fade, title_box

    box = title_box(layout("horizontal"))
    assert label_fade(1.0, cover=0.0, title_w=1.0, top=(0.0, 0.1), box=box) == 0.0
    assert label_fade(1.0, cover=0.0, title_w=1.0, top=(0.35, -0.1), box=box) == 1.0
    assert label_fade(1.0, cover=1.0, title_w=0.0, top=(0.35, -0.1), box=box) == 0.0


def test_runtime_uses_the_shared_label_fade():
    """A runtime (Blender nélkül nem futtatható) a közös képletet hívja, nem a régi szorzót."""
    from pathlib import Path

    src = Path("blender/runtime.py").read_text()
    assert "labels_mod.label_fade(" in src and "(1.0 - cover) * (1.0 - w)" not in src



def test_label_fade_hides_a_label_reaching_into_the_title():
    """Google k14 (#70): a cím dobozán kívül horgonyzott, de belelógó felirat is halványul."""
    from citylapse.blender_contract import layout
    from citylapse.labels import label_fade, title_box

    box = title_box(layout("horizontal"))
    near = (box[2] + 0.02, box[1] + 0.01)  # a horgony jobbra, a doboz mellett
    assert label_fade(1.0, cover=0.0, title_w=1.0, top=near, box=box) == 1.0  # pont: kívül
    assert label_fade(1.0, cover=0.0, title_w=1.0, top=near, box=box, text="SZENTENDREI-SZIGET",
                      size=0.024) == 0.0


def test_runtime_uses_the_shared_photo_cover():
    """Fowler/Google k14: a runtime takarása a plan_check-kel közös `photos.photo_cover`."""
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "blender/runtime.py").read_text()
    assert "photos.photo_cover(timeline, frame)" in src and "cover = max(cover" not in src


def test_label_motion_weights_look_ahead_with_hysteresis_once_per_travel():
    """k19 (arXiv-k19 P1-3, T10; Been et al. 2006 D1): a címke a saját képi sebessége szerint:
    akkor jelenik meg, ha a következő LABEL_READ_S-ben lassú (előre néz), LABEL_OUT-ig marad
    (hiszterézis), egy útszakaszon (két nyugvó kamera közt) legfeljebb egyszer, és állandó
    ütemben (LABEL_FADE_S) úszik be és ki – az eltűnés előtt, nem utána."""
    import math

    from citylapse.labels import LABEL_FADE_S, LABEL_IN, LABEL_OUT, motion_weights

    fps = 24
    slow, mid, fast = 0.5 * LABEL_IN, (LABEL_IN + LABEL_OUT) / 2, 2 * LABEL_OUT
    # 3 s lassú, 1 s közepes (marad), 1 s gyors (eltűnik), 3 s lassú (nem jön vissza: ugyanaz az út)
    speeds = [fast] * 12 + [slow] * 72 + [mid] * 24 + [fast] * 24 + [slow] * 72
    w = motion_weights(speeds, [False] * len(speeds), fps=fps)
    on = [i for i, v in enumerate(w) if v > 0]
    assert on == list(range(12, 108))
    fade = LABEL_FADE_S * fps
    assert w[12] == pytest.approx(1 / fade) and w[12 + math.ceil(fade)] == 1.0
    # a gyorsulás előtt úszik ki (nem utána)
    assert w[107] == pytest.approx(1 / fade) and w[107 - math.ceil(fade)] == 1.0
    # a kamera közben megpihen: új útszakasz, a címke újra megjelenhet
    rest = [False] * len(speeds)
    rest[142] = True
    again = motion_weights(speeds, rest, fps=fps)
    assert any(v > 0 for v in again[142:])
    # előre néz: ha a következő 2 s-ban gyors lesz, meg sem jelenik
    short = [slow] * 30 + [fast] * 60
    assert max(motion_weights(short, [True] * 90, fps=fps)) == 0.0
    # a láthatóság (év, fejezet) határán nincs áttűnés, és a rejtett vég nem akadály
    hidden = [i >= 30 for i in range(60)]
    edge = motion_weights([slow] * 30 + [math.inf] * 30, [False] * 60, fps=fps, hidden=hidden)
    assert edge[0] == 1.0 and edge[29] == 1.0 and edge[30] == 0.0
    # Szfv k16 (#559): `fade_hidden`-nel a határ előtt kifelé, utána befelé áttűnik – akkor is,
    # ha a szakasz a rejtett kockákon át fut (véges sebesség)
    soft = motion_weights([slow] * 30 + [math.inf] * 30, [False] * 60, fps=fps, hidden=hidden,
                          fade_hidden=True)
    assert soft[0] == 1.0 and soft[29] < 0.35 and soft[30] == 0.0
    back = [10 <= i < 20 for i in range(60)]
    through = motion_weights([slow] * 60, [False] * 60, fps=fps, hidden=back, fade_hidden=True)
    assert through[9] < 0.35 and through[20] < 0.35  # a rejtett kockán a láthatóság dönt
    assert all(abs(through[i + 1] - through[i]) <= 1 / (LABEL_FADE_S * fps) + 1e-9
               for i in (*range(0, 9), *range(20, 59)))
    assert motion_weights([slow] * 60, [False] * 60, fps=fps, hidden=back)[9] == 1.0
    # kockánként: a vágás áttűnésébe eső határon (False) nincs áttűnés, a másikon van
    mask = [i < 15 for i in range(60)]
    part = motion_weights([slow] * 60, [False] * 60, fps=fps, hidden=back, fade_hidden=mask)
    assert part[9] < 0.35 and part[20] == 1.0


def test_label_edge_fade_config_and_timeline():
    """#559: a timeline.label_edge_fade logikai érték, alapból ki (Sydney nem változik)."""
    import pytest

    from citylapse.config import ConfigError, _check_variant_timeline
    from citylapse.timeline import Timeline

    tl = {"fps": 24, "keys": [[1, 1900], [240, 2000]]}
    assert Timeline.from_dict(tl).label_edge_fade is False
    assert Timeline.from_dict({**tl, "label_edge_fade": True}).label_edge_fade is True
    with pytest.raises(ConfigError, match="label_edge_fade"):
        _check_variant_timeline({**tl, "label_edge_fade": "igen"})


def test_label_motion_follows_the_label_not_the_camera():
    """k19 (#156, arXiv-k19 P1-3): a templomot néző, közben haladó kamerával a templom címkéje
    a képen alig mozdul, és látszik – a kamera nyugalma (`stillness`) szerint eltűnt volna; a
    képen LABEL_OUT-nál gyorsabban átfutó címke nem látszik (Codex k19-3 #7: a régi feltétel
    mindig igaz volt)."""
    import math

    from citylapse.labels import LABEL_OUT, camera_rest, label_motion, screen_speed, stillness

    fps, n = 24, 240

    def pose(i):  # 10 s alatt 25°-ot kering a templom körül, végig rá nézve
        a = math.radians(25.0 * i / n)
        return (1000.0 * math.sin(a), -1000.0 * math.cos(a), 600.0), (0.0, 0.0, 0.0)
    poses = [pose(i) for i in range(n)]
    assert stillness(poses[100:117]) < 1.0
    common = dict(fps=fps, lens_mm=35.0, overlay_lens_mm=35.0, ref_distance=1500.0, near=650.0,
                  fade=250.0)
    rest = camera_rest(poses, 8)
    church = label_motion((0.0, 0.0, 25.0), poses, [True] * n, rest, **common)
    assert min(church[24:200]) == 1.0
    # oldalra suhanó kamera (40 m/kocka): a képen átfutó címke végig LABEL_OUT fölött
    truck = [((40.0 * i, -1000.0, 600.0), (40.0 * i, 0.0, 0.0)) for i in range(n)]
    anchor = (2000.0, 300.0, 25.0)
    seen = [v for v in screen_speed(anchor, truck, fps=fps, lens_mm=35.0, overlay_lens_mm=35.0)
            if v < math.inf]
    assert seen and min(seen) > LABEL_OUT
    fast = label_motion(anchor, truck, [True] * n, camera_rest(truck, 8),
                        **{**common, "near": 5000.0})
    assert max(fast) == 0.0


def test_label_fades_out_before_it_leaves_the_safe_area():
    """Codex k19-3 #3: a lassan a kép széle felé haladó címke a biztonsági sáv határa előtt
    kiúszik (a szövegdoboz és a tű feltételei a láthatósági sorban vannak) – a csak a horgonyt
    néző szabállyal a sáv szélén teljes átlátszatlansággal tűnt el."""
    from citylapse import blender_contract as c
    from citylapse.labels import LabelSafety, camera_rest, label_motion, place_labels

    lay, fps, n = c.layout(None), 24, 300
    # a kamera 2 m/kockával balra halad: a címke a kép közepéről jobbra, a sáv széle felé úszik
    poses = [((-2.0 * i, -1000.0, 600.0), (-2.0 * i, 0.0, 0.0)) for i in range(n)]
    text, world = "PRÓBACÍMKE", (0.0, 0.0, 25.0, 0.0)
    safety = LabelSafety(text, lay.label_size, lay.safe, lay.aligns.get("caption") == "LEFT",
                         lay.caption[0][1] > 0)
    common = dict(fps=fps, lens_mm=35.0, overlay_lens_mm=c.OVERLAY_LENS_MM, ref_distance=1500.0,
                  near=5000.0, fade=250.0)
    rest = camera_rest(poses, 8)

    def placed(weights):
        out = []
        for i, (cam, tgt) in enumerate(poses):
            got = place_labels([(0, text, None, world, True)], cam=cam, target=tgt, lens_mm=35.0,
                               overlay_lens_mm=c.OVERLAY_LENS_MM, ref_distance=1500.0,
                               near=5000.0, fade=250.0, size=lay.label_size, safe=lay.safe,
                               caption_left=lay.aligns.get("caption") == "LEFT",
                               caption_top=lay.caption[0][1] > 0, max_labels=2,
                               alpha_scale={0: weights[i]})
            out.append(got[0][0] if 0 in got else 0.0)
        return out
    new = placed(label_motion(world[:3], poses, [True] * n, rest, ground_z=0.0, safety=safety,
                              **common))
    old = placed(label_motion(world[:3], poses, [True] * n, rest, **common))
    last = max(i for i, a in enumerate(new) if a > 0)
    assert max(new) == pytest.approx(1.0) and new[last] < 0.2
    # a régi szabállyal a sáv szélén (az utolsó elhelyezett kockán) teljesen látszott
    assert old[max(i for i, a in enumerate(old) if a > 0)] == pytest.approx(1.0)
