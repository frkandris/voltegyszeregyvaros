import pytest

from citylapse.timeline import Caption, Label, Timeline, auto_keys


def _timeline():
    return Timeline(
        fps=24,
        keys=[(1, 1690), (100, 1900), (200, 2025)],
        captions=[
            Caption(year=1690, title="SZERB BETELEPÜLÉS", subtitle="a"),
            Caption(year=1888, title="HÉV", subtitle="b"),
        ],
        labels=[Label(text="DUNA", x=0, y=0, from_year=None), Label("HÉV", 1, 2, from_year=1888)],
    )


def test_year_at_key_frames():
    t = _timeline()
    assert t.year_at(1) == pytest.approx(1690)
    assert t.year_at(100) == pytest.approx(1900)
    assert t.year_at(200) == pytest.approx(2025)


def test_year_is_monotonic_and_clamped():
    t = _timeline()
    years = [t.year_at(f) for f in range(-5, 220)]
    assert years == sorted(years)
    assert years[0] == pytest.approx(1690)
    assert years[-1] == pytest.approx(2025)


def test_year_eases_inside_segment():
    t = _timeline()
    mid = t.year_at(50.5)
    assert 1690 < mid < 1900


def test_caption_is_latest_started():
    t = _timeline()
    assert t.caption_at(1700).title == "SZERB BETELEPÜLÉS"
    assert t.caption_at(1950).title == "HÉV"
    assert t.caption_at(1600) is None


def test_caption_hold_limits_visibility():
    t = Timeline(fps=24, keys=[(1, 1700), (2, 2000)],
                 captions=[Caption(1700, "A", "", hold=30)], labels=[])
    assert t.caption_at(1729).title == "A"
    assert t.caption_at(1731) is None


def test_visible_labels():
    t = _timeline()
    assert [lb.text for lb in t.visible_labels(1800)] == ["DUNA"]
    assert [lb.text for lb in t.visible_labels(1888)] == ["DUNA", "HÉV"]


def test_keys_must_increase():
    with pytest.raises(ValueError):
        Timeline(fps=24, keys=[(10, 1700), (5, 1800)], captions=[], labels=[])


def test_frame_count():
    assert _timeline().frame_end == 200


def test_from_dict():
    t = Timeline.from_dict(
        {
            "fps": 25,
            "keys": [[1, 1700], [50, 2000]],
            "captions": [{"year": 1700, "title": "T", "subtitle": "S"}],
            "labels": [{"text": "L", "x": 1.5, "y": -2, "from_year": 1800}],
        }
    )
    assert t.fps == 25
    assert t.caption_at(1701).subtitle == "S"
    assert t.labels[0].from_year == 1800


def test_from_dict_ignores_underscore_note_keys():
    t = Timeline.from_dict(
        {
            "fps": 24,
            "keys": [[1, 1700], [2, 2000]],
            "captions": [{"year": 1700, "title": "T", "subtitle": "S", "_note": "forrás?"}],
            "labels": [{"text": "L", "x": 0, "y": 0, "_note": "x"}],
        }
    )
    assert t.caption_at(1700).title == "T"


@pytest.mark.parametrize(
    ("now", "expected"),
    [(1888, 0.0), (1894, 0.5), (1900, 1.0), (1950, 1.0), (1700, 0.0)],
)
def test_growth_factor_completes_at_building_year(now, expected):
    from citylapse.timeline import growth_factor

    # az épület évszáma = elkészülés; 12 évvel előtte kezd nőni
    assert growth_factor(now, built=1900, grow_years=12) == pytest.approx(expected)


@pytest.mark.parametrize(
    ("step", "expected_tail"),
    [(1, [298, 299, 300]), (4, [293, 297, 300]), (299, [1, 300]), (1000, [1, 300])],
)
def test_render_frames_always_include_last(step, expected_tail):
    t = Timeline(fps=24, keys=[(1, 1700), (300, 2000)], captions=[], labels=[])
    frames = t.render_frames(step)
    assert frames[0] == 1
    assert frames[-len(expected_tail):] == expected_tail
    assert frames == sorted(set(frames))


def test_render_frames_rejects_non_positive_step():
    t = Timeline(fps=24, keys=[(1, 1700), (300, 2000)], captions=[], labels=[])
    with pytest.raises(ValueError):
        t.render_frames(0)


def test_highlight_phases():
    from citylapse.timeline import Highlight

    t = Timeline(fps=24, keys=[(1, 1700), (300, 2000)], captions=[], labels=[],
                 highlights=[Highlight(year=1764, title="BELGRÁD", subtitle="s", x=1, y=2)])
    assert t.highlight_at(1700) is None
    # építés közben (az elkészülés előtti GROW_YEARS évben)
    assert t.highlight_at(1758) == (t.highlights[0], "building")
    # elkészülte után még `hold` évig
    assert t.highlight_at(1766) == (t.highlights[0], "done")
    assert t.highlight_at(1764 + t.highlights[0].hold + 1) is None


def test_highlights_from_dict():
    t = Timeline.from_dict({"fps": 24, "keys": [[1, 1700], [2, 2000]], "captions": [],
                            "highlights": [{"year": 1764, "title": "B", "subtitle": "s",
                                            "x": 1.0, "y": 2.0, "_note": "?"}]})
    assert t.highlights[0].title == "B"


def test_frame_at_inverts_year_at():
    t = _timeline()
    for frame in (1, 37, 100, 150, 200):
        assert t.frame_at(t.year_at(frame)) == pytest.approx(frame, abs=0.01)
    assert t.frame_at(1000) == t.frame_start
    assert t.frame_at(3000) == t.frame_end


def test_overlapping_highlights_are_rejected():
    from citylapse.timeline import Highlight

    a = Highlight(year=1764, title="A", subtitle="", x=0, y=0)  # ablak: 1752–1772
    b = Highlight(year=1780, title="B", subtitle="", x=0, y=0)  # ablak: 1768–1788
    with pytest.raises(ValueError, match="átfed"):
        Timeline(fps=24, keys=[(1, 1700), (2, 2000)], captions=[], highlights=[a, b])


def test_disjoint_highlights_are_accepted():
    from citylapse.timeline import Highlight

    a = Highlight(year=1764, title="A", subtitle="", x=0, y=0)
    b = Highlight(year=1800, title="B", subtitle="", x=0, y=0)
    t = Timeline(fps=24, keys=[(1, 1700), (2, 2000)], captions=[], highlights=[b, a])
    assert [h.title for h in t.highlights] == ["A", "B"]


def test_era_at_returns_latest_started_era():
    from citylapse.timeline import Era

    t = Timeline(fps=24, keys=[(1, 1690), (2, 2025)], captions=[],
                 eras=[Era(1867, "Osztrák–Magyar Monarchia"), Era(1690, "Habsburg Monarchia")])
    assert t.era_at(1700).name == "Habsburg Monarchia"
    assert t.era_at(1900).name == "Osztrák–Magyar Monarchia"
    assert t.era_at(1600) is None


def test_eras_from_dict():
    t = Timeline.from_dict({"fps": 24, "keys": [[1, 1700], [2, 2000]], "captions": [],
                            "eras": [{"year": 1700, "name": "X", "_note": "?"}]})
    assert t.era_at(1800).name == "X"


def test_population_interpolates_and_is_none_without_data():
    t = Timeline(fps=24, keys=[(1, 1690), (2, 2025)], captions=[],
                 population=[(1720, 2000), (1850, 4000), (2020, 26000)])
    assert t.population_at(1785) == 3000
    assert t.population_at(1700) is None  # az első adat előtt nem találgatunk
    assert t.population_at(2025) == 26000  # az utolsó után tartja
    assert Timeline(fps=24, keys=[(1, 1690), (2, 2025)], captions=[]).population_at(1900) is None


def test_population_from_dict():
    t = Timeline.from_dict({"fps": 24, "keys": [[1, 1700], [2, 2000]], "captions": [],
                            "population": [[1720, 2000], [1850, 4000]]})
    assert t.population_at(1785) == 3000


def test_effect_intensity_envelope():
    from citylapse.timeline import Effect

    fire = Effect(kind="fire", year=1800, years=4, x=0, y=0, radius=100)
    assert fire.intensity(1799) == 0.0
    assert fire.intensity(1802) == pytest.approx(1.0)  # a közepén teljes erővel
    assert 0 < fire.intensity(1800.5) < 1  # felfutás
    assert fire.intensity(1804.5) == 0.0


def test_effect_progress_for_moving_army():
    from citylapse.timeline import Effect

    army = Effect(kind="army", year=1944, years=2, x=0, y=0, radius=50, from_x=-1000,
                  from_y=0)
    assert army.progress(1944) == 0.0
    assert army.progress(1945) == pytest.approx(0.5)
    assert army.progress(1950) == 1.0


def test_effect_kind_is_validated():
    from citylapse.timeline import Effect

    with pytest.raises(ValueError, match="kind"):
        Effect(kind="meteor", year=1800, years=1, x=0, y=0, radius=1)


def test_effects_from_dict_and_active():
    t = Timeline.from_dict({"fps": 24, "keys": [[1, 1700], [2, 2000]], "captions": [],
                            "effects": [{"kind": "flood", "year": 1838, "years": 1,
                                         "x": 0, "y": 0, "radius": 0, "rise": 3}]})
    assert [e.kind for e in t.active_effects(1838.5)] == ["flood"]
    assert t.active_effects(1900) == []


@pytest.mark.parametrize(("n", "text"), [(950, "950"), (26043, "26 043"),
                                         (1234567, "1 234 567")])
def test_format_thousands_uses_hungarian_separator(n, text):
    from citylapse.timeline import format_thousands

    assert format_thousands(n) == text


def test_auto_keys_put_every_event_year_on_a_key():
    from citylapse.timeline import auto_keys

    keys = auto_keys(1690, 2025, [1800, 1690, 1838, 1838, 2030], frames_per_segment=50)
    assert keys == [(1, 1690), (51, 1800), (101, 1838), (151, 2025)]


def test_auto_keys_proportional_spacing_with_bounds():
    from citylapse.timeline import auto_keys

    keys = auto_keys(1700, 2000, [1710, 1900], frames_per_segment=None,
                     frames_per_year=2, min_frames=40, max_frames=300)
    # 1700→1710: 10 év·2 = 20 → min 40; 1710→1900: 190·2 = 380 → max 300; 1900→2000: 200
    assert keys == [(1, 1700), (41, 1710), (341, 1900), (541, 2000)]


def test_linear_timeline_has_uniform_rate_between_keys():
    t = Timeline(fps=24, keys=[(1, 1700), (101, 1800)], captions=[], ease="linear")
    assert t.year_at(51) == pytest.approx(1750)


def test_caption_visibility_window_in_frames():
    t = Timeline(fps=24, keys=[(1, 1700), (241, 1820)], captions=[
        Caption(1700, "A", ""), Caption(1790, "B", "")], ease="linear",
        caption_seconds=5)
    assert t.caption_at_frame(1)[0].title == "A"
    assert t.caption_at_frame(1 + 5 * 24 + 1) is None  # 5 s után eltűnik, szünet jön
    cap, alpha = t.caption_at_frame(181)  # 1790 a 181. kockán
    assert cap.title == "B" and alpha == pytest.approx(0.0, abs=0.1)  # most tűnik fel
    assert t.caption_at_frame(200)[1] == pytest.approx(1.0)


def test_effect_lasts_at_least_as_long_as_its_caption():
    from citylapse.timeline import Effect

    fire = Effect(kind="fire", year=1800, years=1, x=0, y=0, radius=10)
    t = Timeline(fps=24, keys=[(1, 1700), (1001, 1900)], captions=[Caption(1800, "T", "")],
                 effects=[fire], ease="linear", caption_seconds=5)
    start = t.frame_at(1800)  # 501
    # 1 év csak 10 kocka lenne, de a felirat 5 s = 120 kocka: addig ég
    assert t.effect_intensity(fire, start + 60) == pytest.approx(1.0)
    assert t.effect_intensity(fire, start + 119) > 0
    assert t.effect_intensity(fire, start + 121) == 0.0
    assert t.effect_intensity(fire, start - 1) == 0.0


def test_effect_intensity_without_caption_window_follows_years():
    from citylapse.timeline import Effect

    fire = Effect(kind="fire", year=1800, years=4, x=0, y=0, radius=10)
    t = Timeline(fps=24, keys=[(1, 1700), (1001, 1900)], captions=[], effects=[fire],
                 ease="linear")
    assert t.effect_intensity(fire, t.frame_at(1802)) == pytest.approx(1.0)


def test_built_year_switches_to_rebuild_after_destruction():
    from citylapse.timeline import built_year

    assert built_year(1790, year=1750, gone=1800, rebuild=1830) == 1750
    assert built_year(1800, year=1750, gone=1800, rebuild=1830) == 1830
    assert built_year(1850, year=1750, gone=1800, rebuild=1830) == 1830


def test_effect_window_years_peak_and_end():
    from citylapse.timeline import Effect

    fire = Effect(kind="fire", year=1800, years=1, x=0, y=0, radius=10)
    t = Timeline(fps=24, keys=[(1, 1700), (1001, 1900)], captions=[Caption(1800, "T", "")],
                 effects=[fire], ease="linear", caption_seconds=5)
    peak, end = t.effect_window_years(fire)
    # ablak: 501..621 kocka (5 s), a teljes erő a negyedénél: 531. kocka = 1803
    assert peak == pytest.approx(t.year_at(531))
    assert end == pytest.approx(t.year_at(621))
    assert t.effect_intensity(fire, 531) == pytest.approx(1.0)


def test_captions_outside_the_timeline_never_show():
    t = Timeline(fps=24, keys=[(1, 1700), (241, 1820)], ease="linear", caption_seconds=5,
                 captions=[Caption(1650, "ELŐTTE", ""), Caption(1900, "UTÁNA", "")])
    assert t.caption_at_frame(1) is None
    assert t.caption_at_frame(241) is None


def test_effects_outside_the_timeline_never_show():
    from citylapse.timeline import Effect

    before = Effect(kind="fire", year=1600, years=5, x=0, y=0, radius=10)
    after = Effect(kind="fire", year=1900, years=5, x=0, y=0, radius=10)
    t = Timeline(fps=24, keys=[(1, 1700), (241, 1820)], captions=[], ease="linear",
                 caption_seconds=5, effects=[before, after])
    assert all(t.effect_intensity(e, f) == 0.0 for e in (before, after) for f in (1, 2, 241))


def test_auto_keys_dwell_freezes_time_at_events():
    from citylapse.timeline import auto_keys

    keys = auto_keys(1700, 2000, [1800], frames_per_year=1, min_frames=10,
                     dwell={1800: 50})
    # 1800-nál 50 kockán át csak fél év telik (az idő szinte megáll, Latos)
    assert keys == [(1, 1700), (101, 1800), (151, 1800.5), (351, 2000)]


def test_caption_with_dwell_stays_until_the_dwell_ends():
    t = Timeline(fps=24, keys=[(1, 1700), (101, 1800), (341, 1800.5), (441, 1900)],
                 captions=[Caption(1800, "TŰZVÉSZ", "", dwell_seconds=10)], ease="linear",
                 caption_seconds=5)
    assert t.caption_at_frame(101 + 8 * 24) is not None  # 8 s: a megállás még tart
    assert t.caption_at_frame(101 + 10 * 24 + 1) is None


def test_effect_window_follows_caption_dwell():
    from citylapse.timeline import Effect

    flood = Effect(kind="flood", year=1800, years=0.1, x=0, y=0, radius=0, rise=3)
    t = Timeline(fps=24, keys=[(1, 1700), (101, 1800), (341, 1800.5), (441, 1900)],
                 captions=[Caption(1800, "ÁRVÍZ", "", dwell_seconds=10)], ease="linear",
                 caption_seconds=5, effects=[flood])
    assert t.effect_intensity(flood, 101 + 9 * 24) > 0  # a 10 s-os megállás alatt végig


def test_caption_keeps_photo_and_reports_its_window():
    from citylapse.timeline import Timeline

    t = Timeline.from_dict({"fps": 10, "keys": [[1, 1700], [101, 1800]], "caption_seconds": 2,
                            "captions": [{"year": 1750, "title": "T", "subtitle": "s",
                                          "photo": {"file": "photos/a.jpg", "credit": "c"}}]})
    cap = t.captions[0]
    assert cap.photo == {"file": "photos/a.jpg", "credit": "c"}
    start, end = t.caption_window(cap)
    assert start == pytest.approx(t.frame_at(1750)) and end == pytest.approx(start + 20)


def test_auto_keys_rate_stops_make_early_years_faster_and_late_years_slower():
    from citylapse.timeline import auto_keys

    keys = auto_keys(1700, 2000, [1800, 1900], frames_per_year=1.0, min_frames=1,
                     rate=[(1700, 0.5), (2000, 1.5)])
    frames = [f for f, _ in keys]
    early, late = frames[1] - frames[0], frames[3] - frames[2]
    assert early < 100 < late  # ugyanannyi (100) év: az elején kevesebb, a végén több kocka


def test_ruined_houses_keep_low_walls_until_rebuilt():
    from citylapse.timeline import GROW_YEARS, RUIN_FACTOR, solid_factor

    kw = {"year": 1700.0, "gone": 1800.0, "rebuild": 1830.0}
    assert solid_factor(1799.0, **kw) == 1.0
    assert solid_factor(1805.0, **kw) == RUIN_FACTOR  # alapfalak
    assert solid_factor(1830.0 - GROW_YEARS / 2, **kw) == 0.5  # újjáépül (a fal fölé nő)
    assert solid_factor(1831.0, **kw) == 1.0
    assert solid_factor(1600.0, year=1700.0, gone=1e6, rebuild=1700.0) == 0.0


def test_abandoned_houses_sink_away_instead_of_leaving_wall_outlines():
    """k20 (#187, kritika-k20 P3-10: 1720–1750 között világos téglalap-körvonalak ház nélkül – az
    elvándorlás (scene.emigrate) házai tető nélküli, fehér alapfalként álltak az újjáépülésig):
    a nem leégett, elhagyott ház ABANDON_YEARS alatt visszasüllyed a földbe (a kinövés fordítva),
    nem marad romfal; az újjáépülés a földből nő ki. A leégett ház romfala marad."""
    from citylapse.timeline import (
        ABANDON_YEARS,
        GROW_YEARS,
        RUIN_FACTOR,
        building_z,
        solid_factor,
    )

    kw = {"year": 1700.0, "gone": 1800.0, "rebuild": 1830.0, "wall": False}
    assert solid_factor(1799.0, **kw) == 1.0
    assert solid_factor(1800.0 + ABANDON_YEARS / 2, **kw) == pytest.approx(0.5)
    assert solid_factor(1800.0 + ABANDON_YEARS, **kw) == 0.0  # eltűnt: nincs romfal
    assert solid_factor(1830.0 - GROW_YEARS / 2, **kw) == 0.5  # újjáépül a földből
    assert solid_factor(1805.0, **{**kw, "wall": True}) == RUIN_FACTOR
    house = {"base": 100.0, "height": 10.0, **kw}
    # a süllyedő ház a kinövés fordítva (k24, #253: house_growth, gyorsan induló görbe): a
    # süllyedés 90%-ánál a fal 0,19 / 0,6-od része áll
    assert building_z(110.0, now=1800.0 + ABANDON_YEARS * 0.9, **house) == pytest.approx(
        100.0 + 10.0 * 0.19 / 0.6)
    assert building_z(110.0, now=1810.0, **house) == 100.0


def test_caption_progress_follows_the_shown_caption_only():
    from citylapse.timeline import Timeline

    d = {"fps": 10, "keys": [[1, 1700], [101, 1800]], "caption_seconds": 3,
         "captions": [{"year": 1750, "title": "A", "subtitle": ""},
                      {"year": 1751, "title": "B", "subtitle": ""},
                      {"year": 1650, "title": "KÍVÜL", "subtitle": ""}]}
    t = Timeline.from_dict(d)
    shown, _ = t.caption_progress_at_frame(t.frame_at(1751) + 1)
    assert shown.title == "B"  # a későbbi fejezet váltja a korábbit, egyszerre egy kártya
    assert t.caption_progress_at_frame(1) is None  # a tartományon kívüli fejezet sosem aktív
    untimed = Timeline.from_dict({**d, "caption_seconds": None})
    cap, progress = untimed.caption_progress_at_frame(t.frame_at(1750) + 0.5)
    assert cap.title == "A" and 0 < progress < 1  # időzítés nélkül: a következő fejezetig


def test_untimed_caption_window_ignores_dwell_and_reaches_last_frame():
    from citylapse.timeline import Timeline

    t = Timeline.from_dict({"fps": 10, "keys": [[1, 1700], [101, 1800]],
                            "captions": [{"year": 1750, "title": "A", "subtitle": "",
                                          "dwell_seconds": 2},
                                         {"year": 1790, "title": "B", "subtitle": "",
                                          "hold": 50}]})
    a, b = t.captions
    assert t.caption_window(a)[1] == t.frame_at(1790)  # a következő fejezetig, nem 2 s-ig
    assert t.caption_window(b)[1] == t.frame_end + 1  # a hold túlnyúlik: az utolsó kockáig


def test_buildings_rise_out_of_the_ground_with_full_roof():
    from citylapse.timeline import GROW_YEARS, RUIN_FACTOR, building_z

    kw = {"base": 100.0, "height": 10.0, "year": 1800.0, "gone": 1e6, "rebuild": 1800.0}
    half = 1800.0 - GROW_YEARS / 2
    # a kinövés 10%-ánál: a ház a talajtól felfelé nyúlik, minden csúcsa ugyanakkora arányban
    # (2026-11-02: a föld alól emelkedő ház „a földben van, csak a teteje lóg ki”); a gyorsan
    # induló görbén (k24, #253) a fal 0,19 / 0,6-od része; az alja a talajon
    early, part = 1800.0 - GROW_YEARS * 0.9, 0.19 / 0.6
    assert building_z(110.0, now=early, **kw) == pytest.approx(100.0 + 10.0 * part)
    assert building_z(108.0, now=early, **kw) == pytest.approx(100.0 + 8.0 * part)
    assert building_z(100.0, now=early, **kw) == 100.0
    assert building_z(110.0, now=half, **kw) == 110.0  # a falnak (eresz nélkül) félidőre kész
    assert building_z(110.0, now=1801.0, **kw) == 110.0
    # rom: tető nélküli, levágott alapfal (a magasság RUIN_FACTOR-része)
    ruin = {**kw, "gone": 1850.0, "rebuild": 1900.0}
    assert building_z(110.0, now=1860.0, **ruin) == 100.0 + RUIN_FACTOR * 10.0
    assert building_z(101.0, now=1860.0, **ruin) == 101.0


def test_wall_is_a_valid_effect_kind():
    from citylapse.timeline import Effect
    Effect(kind="wall", year=2013, years=2, x=0, y=0, radius=0)  # érvényes effekt-fajta


def test_banner_shows_only_under_its_own_chapter_caption():
    """kritika-2: „ÚJ MŰEMLÉK ÉPÜL: BELGRÁD” a Blagovestenszka-fejezet alatt félrevezető."""
    from citylapse.timeline import Highlight

    t = Timeline.from_dict({"fps": 10, "keys": [[1, 1700], [1001, 1800]],
                            "caption_seconds": 3,
                            "captions": [{"year": 1762, "title": "PESTIS", "subtitle": ""},
                                         {"year": 1764, "title": "BELGRÁD", "subtitle": ""}]})
    t = Timeline(**{**t.__dict__, "highlights": [
        Highlight(year=1764, title="BELGRÁD", subtitle="s", x=1, y=2)]})
    gap = round(t.frame_at(1760))  # épül, de a fejezetek közti résben: nem látszik
    assert t.highlight_at(t.year_at(gap)) is not None and t.banner_at_frame(gap) is None
    pestis = round(t.frame_at(1762)) + 5  # épül, de egy másik fejezet címe látszik
    assert t.highlight_at(t.year_at(pestis)) is not None
    assert t.banner_at_frame(pestis) is None
    own = round(t.frame_at(1764)) + 5  # a saját fejezete alatt látszik
    assert t.banner_at_frame(own) is not None


def test_event_labels_disappear_after_their_to_year():
    """konkurencia-kritika 7.: helyhez kötött eseményfelirat (pl. HÉV-VÉGÁLLOMÁS · 1888)."""
    from citylapse.timeline import Label

    t = Timeline(fps=24, keys=[(1, 1700), (300, 2000)], captions=[], highlights=[],
                 labels=[Label("HÉV", 1.0, 2.0, from_year=1888, to_year=1893),
                         Label("DUNA", 0.0, 0.0)])
    assert [lb.text for lb in t.visible_labels(1890)] == ["HÉV", "DUNA"]
    assert [lb.text for lb in t.visible_labels(1900)] == ["DUNA"]


def test_a_dwell_on_the_final_year_holds_the_end_of_the_film():
    """konkurencia-kritika 1.: az „AMI MA IS ÁLL” zárókép a 2025-ös képen áll pár s-ig."""
    keys = auto_keys(1700, 2000, [1800], frames_per_year=1.0, dwell={2000: 48})
    (f0, y0), (f1, y1) = keys[-2], keys[-1]
    assert y0 == 2000 and f1 - f0 == 48 and int(y1) == 2000


def test_labels_can_carry_their_own_visibility_radius():
    """kritika-5: a városrésznevek áttekintő képen is látsszanak (nem csak 900 m-en belül)."""
    t = Timeline.from_dict({"fps": 10, "keys": [[1, 1700], [101, 2000]],
                            "labels": [{"text": "PISMÁNY", "x": 1.0, "y": 2.0, "near": 3000}]})
    assert t.labels[0].near == 3000


def test_prologue_peels_time_back_after_the_main_frames():
    """A tulajdonos: a visszatekerés követhetetlen és ronda – helyette egy kameraállásban
    visszafelé eltűnő város (CityEons 0:04–0:06,5), a fő kockák után renderelve."""
    t = Timeline.from_dict({"fps": 10, "keys": [[1, 1700], [101, 2000]],
                            "prologue_seconds": 4,
                            "captions": [{"year": 1990, "title": "X", "subtitle": ""}],
                            "caption_seconds": 3})
    assert t.prologue_frames == 40 and t.last_frame == 141
    assert t.year_at(101) == 2000 and t.year_at(141) == 1700
    assert 1700 < t.year_at(121) < 2000 and t.year_at(110) > t.year_at(130)
    assert t.caption_at_frame(141) is None  # a prológus alatt nincs fejezetcím
    assert t.prologue_render_frames() == list(range(102, 142))
    assert t.render_frames(1)[-1] == 101  # a fő render nem változik


def test_early_houses_grow_faster_than_later_ones():
    """Paris PH3: a betelepülés évtizedében gyors kinövés."""
    from citylapse.timeline import GROW_YEARS, grow_years_for, growth_factor

    assert grow_years_for(1695) == 3.0 and grow_years_for(1800) == GROW_YEARS
    assert 3.0 < grow_years_for(1725) < GROW_YEARS
    assert growth_factor(1693.5, 1695) == 0.5
    assert growth_factor(1794, 1800) == 0.5


def test_closing_tail_clears_captions_but_keeps_the_chapter_window():
    """Paris PE1 + Codex iter2: az utolsó 3 s felirat nélküli, de a fejezet ablaka (kamera,
    szürkítés) nem rövidül; a záróképes fejezet nélkül nincs levágás."""
    from citylapse.timeline import CLOSING_CLEAR_S

    d = {"fps": 10, "keys": [[1, 1700], [101, 2000]], "caption_seconds": 4.0,
         "captions": [{"year": 1990, "title": "END", "subtitle": "", "heritage": True,
                       "dwell_seconds": 9}]}
    tl = Timeline.from_dict(d)
    clear = tl.closing_clear_frame()
    assert clear == 101 + 1 - CLOSING_CLEAR_S * 10
    assert tl.caption_at_frame(clear + 1) is None
    assert tl.caption_window(tl.captions[0])[1] == 102
    plain = Timeline.from_dict({**d, "captions": [{**d["captions"][0], "heritage": False}]})
    assert plain.closing_clear_frame() is None


def test_hidden_captions_keep_time_but_show_no_title_and_lead_starts_early():
    """KF1/KE1: a rejtett fejezet nem látszik és nem vágja el az előzőt; a lead korábban indít."""
    tl = Timeline.from_dict({"fps": 10, "keys": [[1, 1700], [1001, 2000]], "caption_seconds": 4.0,
                             "captions": [
        {"year": 1700, "title": "A", "subtitle": ""},
        {"year": 1701, "title": "HIDDEN", "subtitle": "", "show": False},
        {"year": 1800, "title": "FIRE", "subtitle": "", "lead_s": 2.0}]})
    f1701 = tl.frame_at(1701)
    assert tl.caption_at_frame(f1701 + 1)[0].title == "A"
    fire = tl.frame_at(1800)
    assert tl.caption_at_frame(fire - 15)[0].title == "FIRE"
    assert tl.title_window(tl.captions[2])[0] == fire - 20
    # a fejezet (kamera, fotó, kiemelés) ablaka nem változik (Codex iter3)
    assert tl.caption_window(tl.captions[2])[0] == fire
    assert tl.caption_window(tl.captions[0])[1] == f1701


def test_labels_with_chapters_show_only_during_those_chapters():
    """5. kör: a címke csak akkor látszik, amikor vele történik valami."""
    tl = Timeline.from_dict({"fps": 10, "keys": [[1, 1700], [1001, 2000]], "caption_seconds": 4.0,
        "captions": [{"year": 1800, "title": "FIRE", "subtitle": ""},
                     {"year": 1900, "title": "X", "subtitle": "", "show": False}],
        "labels": [{"text": "DANUBE", "x": 0, "y": 0, "chapters": [1800]},
                   {"text": "OLD", "x": 0, "y": 0, "from_year": 1700}]})
    f = tl.frame_at(1800)
    assert [lb.text for lb in tl.visible_labels_at(f + 5)] == ["DANUBE", "OLD"]
    assert [lb.text for lb in tl.visible_labels_at(f + 100)] == ["OLD"]


def test_auto_keys_dwell_also_at_the_first_year():
    """7. kör: a film első fejezeténél (a római tábor) is megáll az idő."""
    from citylapse.timeline import DWELL_YEARS, auto_keys

    keys = auto_keys(100, 1690, [100, 1146], frames_per_segment=50, dwell={100: 30})
    assert keys[:2] == [(1, 100.0), (31, 100.0 + DWELL_YEARS)]


def test_a_landmark_rises_whole_out_of_the_ground():
    """12. kör (a tulajdonos, issue #22: „a templomok tornya minden szintnél, ami felépül, másik
    színű, ez villódzó hatást kelt … jobb, hogy már megvan az épület készen, és kinő a
    földből”): a műemlék is egyben emelkedik ki; a csúcsok nem lapulnak egy vágósíkra (ott a
    lapított szintek színe váltakozott), a talaj alatti rész rejtve marad."""
    import inspect

    from citylapse.timeline import building_z

    kw = {"base": 100.0, "height": 40.0, "year": 1800.0, "gone": 1e6, "rebuild": 1800.0}
    half = 1800.0 - 0.5 * 12.0  # félig kész (GROW_YEARS 12)
    top, ridge = (building_z(140.0, now=half, rise=True, **kw),
                  building_z(136.0, now=half, rise=True, **kw))
    assert (top, ridge) == (120.0, 116.0)  # a szintek egymáshoz képest a helyükön
    # k29 (#344, rendező 2026-11-06: „a templom végénél egy rész kilóg a földből kiemelkedés
    # közben”): a még föld alatti rész RISE_BURY_M-rel a talp alatt lapul (eddig a talpon, a
    # talajjal egy síkban látszott) – mélyebbre nem süllyed
    from citylapse.timeline import RISE_BURY_M

    assert building_z(110.0, now=half, rise=True, **kw) == 100.0 - RISE_BURY_M
    assert "landmark" not in inspect.signature(building_z).parameters


def test_auto_keys_pad_stretches_only_the_segment_after_its_year():
    """8. kör (kritika-k8 P1-1): a `pad` az év UTÁNI szakaszt nyújtja (a kamera a cím végéig
    áll, utána kell ideje az útra); az előtte lévő kulcsok nem mozdulnak, a későbbiek
    ugyanannyival tolódnak."""
    plain = auto_keys(1700, 1900, [1750, 1800], frames_per_segment=100)
    padded = auto_keys(1700, 1900, [1750, 1800], frames_per_segment=100, pad={1750: 30})
    assert plain == [(1, 1700.0), (101, 1750.0), (201, 1800.0), (301, 1900.0)]
    assert padded == [(1, 1700.0), (101, 1750.0), (231, 1800.0), (331, 1900.0)]
    # a köztes szakasz hossza (1750 → 1800) nő, a többi változatlan
    assert auto_keys(1700, 1900, [1750, 1800], frames_per_segment=100, pad={1600: 30}) == plain


def test_auto_keys_pad_of_the_last_year_stretches_the_end_of_the_film():
    """Az utolsó év padja a film végét (a nagytotálba vezető utat) nyújtja: dwell nélkül új
    záró kulcs (+DWELL_YEARS), dwell-lel a záró megállás hosszabb."""
    from citylapse.timeline import DWELL_YEARS

    keys = auto_keys(1700, 1900, [1750, 1800], frames_per_segment=100, pad={1900: 30})
    assert keys == [(1, 1700.0), (101, 1750.0), (201, 1800.0), (301, 1900.0),
                    (331, 1900.0 + DWELL_YEARS)]
    dwelt = auto_keys(1700, 1900, [1750, 1800], frames_per_segment=100, dwell={1900: 50})
    both = auto_keys(1700, 1900, [1750, 1800], frames_per_segment=100, dwell={1900: 50},
                     pad={1900: 30})
    assert dwelt[-1] == (351, 1900.0 + DWELL_YEARS)
    assert both[:-1] == dwelt[:-1] and both[-1] == (381, 1900.0 + DWELL_YEARS)
    Timeline.from_dict({"fps": 24, "keys": [list(k) for k in both]})  # szigorúan növekvő


def test_auto_keys_min_frames_per_era():
    """9. kör: a `min_frames` évszakaszonként is megadható ((év, kocka) párok, a köz
    kezdőéve szerint): a római és a középkori közök rövidebbek, 1690 után a régi minimum."""
    years = [150, 300, 1146, 1541, 1690, 1700, 1750]
    keys = auto_keys(100, 1800, years, frames_per_year=0.01,
                     min_frames=[(100, 60), (1690, 112)])
    for (f0, y0), (f1, _y1) in zip(keys, keys[1:], strict=False):
        assert f1 - f0 >= (112 if y0 >= 1690 else 60)
    assert keys[1][0] - keys[0][0] == 60  # 100 → 150: a rövid minimum dönt
    assert dict((y, f) for f, y in keys)[1700.0] - dict((y, f) for f, y in keys)[1690.0] == 112


def test_auto_keys_integer_min_frames_keeps_the_old_behaviour():
    years = [150, 1690, 1750]
    old = auto_keys(100, 1800, years, frames_per_year=0.01, min_frames=80)
    assert old == auto_keys(100, 1800, years, frames_per_year=0.01, min_frames=[(100, 80)])
    assert all(b[0] - a[0] == 80 for a, b in zip(old, old[1:], strict=False))


def test_rewind_paces_by_appearing_elements_not_by_years():
    """Issue #26 (a tulajdonos: „amikor oda-vissza szalad az idő az elején és a végén, ne az idő
    egyenletessége számítson … hanem az elemek megjelenésének egyenletessége”): a prológus
    évszáma a `prologue_curve` szerint fut – sűrű évtizedekben lassan, üres századokon gyorsan."""
    from citylapse.timeline import Timeline, prologue_curve

    years = [1700.0 + k * 0.1 for k in range(1000)] + [100.0, 1146.0]  # 1700–1800 sűrű
    curve = prologue_curve(years, first=100.0, last=2000.0, n=41)
    assert curve[0] == 2000.0 and curve[-1] == 100.0
    assert all(a >= b for a, b in zip(curve, curve[1:], strict=False))  # visszafelé fut
    in_dense = sum(1 for y in curve if 1700.0 <= y <= 1800.0)
    assert in_dense > 0.5 * len(curve)  # az idő több mint fele ott telik, ahol épül valami
    tl = Timeline.from_dict({"fps": 24, "keys": [[1, 100.0], [100, 2000.0]],
                             "prologue_seconds": 10.0, "prologue_curve": curve})
    mid = tl.frame_end + tl.prologue_frames // 2
    assert 1700.0 <= tl.year_at(mid) <= 1800.0
    assert tl.year_at(tl.frame_end + 1) > 1990.0 and tl.year_at(tl.last_frame) < 110.0


def test_route_ghost_shows_before_the_route_draws():
    """Issue #17 (konkurencia-k11, NYC: az 1811-es rácsterv halvány „szellemként” látszik az
    építés előtt): a kiemelt út halvány nyomvonala ROUTE_GHOST_S-mal a kirajzolás előtt úszik be,
    és a kiemelés végéig marad; a film eleje előtt nem kezdődhet."""
    from citylapse.timeline import ROUTE_GHOST_ALPHA, ROUTE_GHOST_S, route_ghost_keys

    keys = route_ghost_keys(start=500.0, end=800.0, fps=24, first=1)
    assert keys[0] == (500.0 - ROUTE_GHOST_S * 24, 0.0)
    assert keys[1][1] == ROUTE_GHOST_ALPHA and keys[-1] == (800.0, 0.0)
    assert 0.0 < ROUTE_GHOST_ALPHA < 0.5
    assert route_ghost_keys(start=10.0, end=100.0, fps=24, first=1)[0][0] >= 1
    # k21 (kritika-k21 P3-8): a szellemterv a címmel együtt úszik be, legfeljebb 0,5 s-mal előtte
    from citylapse.plan_check import MAX_EVENT_LEAD_S
    assert ROUTE_GHOST_S <= MAX_EVENT_LEAD_S


def test_prologue_curve_edge_cases():
    """Review k12: üres évlista → üres görbe (az időarányos ág fut); azonos évek → nincs lépcső:
    az elemek a növekedésük alatt (grow_years_for) számítanak, a görbe azon át egyenletesen fut."""
    from citylapse.timeline import grow_years_for, prologue_curve

    assert prologue_curve([], first=100.0, last=2000.0) == []
    curve = prologue_curve([1500.0] * 50, first=100.0, last=2000.0, n=41)
    grow = grow_years_for(1500.0)
    inside = [y for y in curve if 1500.0 - grow <= y <= 1500.0]
    assert len(inside) >= 0.5 * len(curve)  # a növekedés ideje kapja az idő nagyját
    assert all(a >= b for a, b in zip(curve, curve[1:], strict=False))


def test_route_ghost_keys_stay_monotonic_on_a_short_window():
    """Review k12: rövid kiemelésnél (end − start < 2 × beúszás) a kulcsok is sorrendben."""
    from citylapse.timeline import route_ghost_keys

    keys = route_ghost_keys(start=100.0, end=110.0, fps=24, first=1)
    frames = [f for f, _ in keys]
    assert frames == sorted(frames)


def test_the_fire_burns_at_night_and_dawn_follows():
    """Issue #32 (a tulajdonos: éjszakai tűz; konkurencia-k12: a lángok az egyetlen fény, hajnalra
    az újjáépült házak): a tűz előtt NIGHT_DUSK_S alatt alkonyodik, a tűz alatt éjszaka (1), utána
    NIGHT_DAWN_S alatt hajnalodik; tűz nélkül nincs éjszaka; a prológusban sincs."""
    from citylapse.timeline import NIGHT_DAWN_S, NIGHT_DUSK_S, Timeline, night_factor, night_keys

    tl = Timeline.from_dict({
        "fps": 24, "keys": [[1, 1700.0], [481, 1900.0]], "prologue_seconds": 2.0,
        "effects": [{"kind": "fire", "year": 1800, "years": 2, "radius": 50, "x": 0, "y": 0}]})
    from citylapse.timeline import FIRE_OUT_FALLBACK_SHARE

    e = tl.effects[0]
    start, end = tl.effect_frames(e)
    end = start + FIRE_OUT_FALLBACK_SHARE * (end - start)  # k16 (#90): az utolsó láng kialvása
    keys = night_keys(tl)
    assert keys[0] == (start - NIGHT_DUSK_S * tl.fps, 0.0)
    assert night_factor(tl, (start + end) / 2) == 1.0
    assert night_factor(tl, end + NIGHT_DAWN_S * tl.fps + 1) == 0.0
    assert 0.0 < night_factor(tl, end + NIGHT_DAWN_S * tl.fps / 2) < 1.0
    assert night_factor(tl, tl.frame_end + 5) == 0.0
    assert night_keys(Timeline.from_dict({"fps": 24, "keys": [[1, 1700.0], [481, 1900.0]]})) == []


def test_overlapping_fires_in_any_order_keep_the_night():
    """Codex/Google k13: két átfedő tűznél az első hajnala a második tűz alatt világosított, és
    fordított sorrendben a kulcsok rendezetlenek voltak."""
    from citylapse.timeline import Timeline, night_factor, night_keys

    fires = [{"kind": "fire", "year": y, "years": 2, "radius": 50, "x": 0, "y": 0}
             for y in (1832, 1830)]  # fordított sorrend
    tl = Timeline.from_dict({"fps": 24, "keys": [[1, 1800.0], [961, 1860.0]], "effects": fires})
    keys = night_keys(tl)
    assert [f for f, _ in keys] == sorted(f for f, _ in keys)
    from citylapse.timeline import FIRE_OUT_FALLBACK_SHARE

    s2, e2 = tl.effect_frames(tl.effects[0])
    e2 = s2 + FIRE_OUT_FALLBACK_SHARE * (e2 - s2)  # k16 (#90): az utolsó láng kialvásáig
    assert all(night_factor(tl, f) == 1.0 for f in range(round(s2) + 1, round(e2)))


def test_dusk_is_long_and_dawn_short():
    """k14 (#61, a tulajdonos döntése): hosszú alkony (kb. 4,5 s) a tűz előtt, gyors hajnal. k20
    (#184, kritika-k20 P2-7: a fény 1,5 s alatt jött vissza): a hajnal rámpája legalább 2,5 s, de
    az alkonynál továbbra is jóval rövidebb."""
    from citylapse.timeline import NIGHT_DAWN_S, NIGHT_DUSK_S

    assert NIGHT_DUSK_S >= 4.0 and 2.5 <= NIGHT_DAWN_S <= 3.0
    assert NIGHT_DUSK_S >= 1.5 * NIGHT_DAWN_S


def test_film_seconds_helpers():
    """k14 Fowler #2 (#70): a „filmidő a kockából / az évből” képlet egy helyen."""
    from citylapse.timeline import Timeline

    tl = Timeline.from_dict({"fps": 10, "keys": [[1, 1700], [1001, 1800]]})
    assert tl.seconds_at(1) == 0.0 and tl.seconds_at(101) == 10.0
    assert tl.film_seconds(1750.0) == tl.seconds_at(tl.frame_at(1750.0))
    assert tl.film_length() == 100.0


def test_cloud_clock_meets_the_film_start_after_the_rewind():
    """k15 (a k14 render nyitása, 12,96 s: villanás): a felhők órája a prológus végén 280 s-on
    állt, a film első kockáján 0-n – a nyitás varratán a felhőárnyékok egy kockán ugrottak. A
    prológusban az óra lineárisan visszafut 0-ra (mint minden más a visszatekerésben)."""
    from citylapse.timeline import Timeline, cloud_clock

    tl = Timeline.from_dict({"fps": 24, "keys": [[1, 100], [2401, 2026]],
                             "prologue_seconds": 10, "prologue_curve": [2026, 100]})
    assert cloud_clock(tl, tl.frame_start) == 0.0
    assert cloud_clock(tl, tl.frame_end) == pytest.approx(tl.film_length())
    assert cloud_clock(tl, tl.last_frame) == pytest.approx(0.0)
    frames = range(tl.frame_start, tl.last_frame + 1)
    clocks = [cloud_clock(tl, f) for f in frames]
    steps = [abs(b - a) for a, b in zip(clocks, clocks[1:], strict=False)]
    # TikTok-k7 (#322): a prológus első kockája a film utolsóé (prologue_t = 0), a lépés N − 1-ed
    assert cloud_clock(tl, tl.frame_end + 1) == pytest.approx(tl.film_length())
    assert max(steps) <= tl.film_length() / (tl.prologue_frames - 1) + 1e-9


def test_prologue_label_shows_for_the_first_seconds_of_the_rewind():
    """k15 (#71, kritika-k14 P1-1: az ÓVÁROS 9 kockán villant, a SZIGET nem látszott – az évablak
    (2018–2026) a visszatekerésben 0,4 s, és a nyitás 2026,5-ös állóképe kívül esett rajta): a
    `prologue_s` címke a prológus első `prologue_s` másodpercében az évtől függetlenül látszik,
    a végén LABEL_OUT_S alatt elhalványul; a filmben az évszabály marad."""
    from citylapse.timeline import LABEL_OUT_S, Label, Timeline

    tl = Timeline.from_dict({"fps": 24, "keys": [[1, 100], [2401, 2026.5]],
                             "prologue_seconds": 10, "prologue_curve": [2026.5, 1500, 100],
                             "labels": [{"text": "ÓVÁROS", "x": 0, "y": 0, "from_year": 2018,
                                         "to_year": 2026, "prologue_s": 1.5}]})
    lb = tl.labels[0]
    assert isinstance(lb, Label) and lb.prologue_s == 1.5
    first = tl.frame_end + 1
    assert lb in tl.visible_labels_at(first)
    assert lb in tl.visible_labels_at(tl.frame_end + 1.4 * 24)
    assert lb not in tl.visible_labels_at(tl.frame_end + 2 * 24)
    assert tl.label_weight(lb, first) == 1.0
    end = tl.frame_end + 1.5 * 24
    assert tl.label_weight(lb, end - LABEL_OUT_S * 24 / 2) == pytest.approx(0.5)
    assert lb in tl.visible_labels_at(tl.frame_at(2020))  # a filmben az évszabály
    assert tl.label_weight(lb, tl.frame_at(2020)) == 1.0


def test_dawn_starts_when_the_last_house_has_burnt():
    """k16 (#90, kritika-k15 P3-7: a tűz után 3,5 s üres, sötét éjszaka maradt a cím alatt): az
    éjszaka a tűzablak végéig tartott; a hajnal a valódi ütemezés (ruins.ruin_schedule) utolsó
    lángjának kialvásakor (összedőlés + FLAME_TAIL) indul – Codex k16 #1, Fowler k16 #1: a
    képlet másolata helyett az ütemezéshez mérve."""
    from dataclasses import replace

    from citylapse.ruins import burn_clock, fire_out_years, ruin_schedule
    from citylapse.timeline import (
        FLAME_TAIL,
        NIGHT_DAWN_S,
        SMOKE_TAIL,
        Timeline,
        night_factor,
    )

    tl = Timeline.from_dict({"fps": 24, "keys": [[1, 1790], [2401, 1810]], "effects": [
        {"kind": "fire", "year": 1800, "years": 3, "x": 0, "y": 0, "radius": 100}],
        "caption_seconds": 4.5})
    rows = [{"id": i, "year": 1750, "base_z": 110.0,
             "footprint": [[x, 0], [x + 5, 0], [x + 5, 5], [x, 5]]}
            for i, x in enumerate(range(-90, 90, 6))]
    sched = ruin_schedule(rows, tl.effects, 100.0, window=tl.effect_window_years,
                          detailed=True)
    # k18 (#126, Codex k18 #3): a prepare_scene a valódi utolsó láng és füst évét az effektbe írja
    # (fire_out_years), a hajnal a Blender lángjainak óráján (ruins.burn_clock) indul
    (flame, smoke), = fire_out_years(tl, sched).values()
    assert flame == max(t.gone + FLAME_TAIL * (t.gone - t.burn_from) for t in sched.values())
    tl = replace(tl, effects=[replace(tl.effects[0], out_year=flame, smoke_year=smoke)])
    frames = list(range(1, 2402))
    clock = burn_clock(tl, frames, [(t.burn_from, t.gone) for t in sched.values()],
                       tail=SMOKE_TAIL)
    out = next(f for f, y in zip(frames, clock, strict=True) if y >= flame)  # a lángok vége
    assert night_factor(tl, out - 2) == 1.0
    assert night_factor(tl, out + NIGHT_DAWN_S * tl.fps + 2) == 0.0
    assert NIGHT_DAWN_S >= 2.5  # kritika-k17 P2-5: 1 s alatt; kritika-k20 P2-7: 1,5 s (#184)
    assert night_factor(tl, out + 2.4 * tl.fps) > 0.0


def test_growing_house_is_squashed_not_buried():
    """2026-11-02 (a tulajdonos a végleges filmről, a Belgrád-székesegyház mellett: „a cserepes
    tetős házak … a földben vannak javarészt, csak a tetejük lóg ki”): a kinövő ház a talajtól
    felfelé nyúlik (a fal is, a tető is arányosan kisebb), nem a föld alól emelkedik, így egyetlen
    kockán sem látszik félig a földben ülő ház. A műemlék (`rise`) a 12. kör óta egyben emelkedik
    ki (issue #22), az marad."""
    from citylapse.timeline import building_z

    house = {"base": 100.0, "height": 10.0, "year": 1830.0, "gone": 1e6, "rebuild": 1e6}
    early, half = 1830.0 - 12.0 * 0.9, 1830.0 - 6.0  # GROW_YEARS 10%-ánál, felénél
    part = 0.19 / 0.6  # k24 (#253): a gyorsan induló görbén a fal ennyi része
    assert building_z(110.0, now=early, **house) == pytest.approx(100.0 + 10.0 * part)
    assert building_z(104.0, now=early, **house) == pytest.approx(100.0 + 4.0 * part)
    # a műemlék a föld alól jön; k29 (#344): a talp alatt RISE_BURY_M-ig lapul (104 − 5 = 99)
    assert building_z(104.0, now=half, rise=True, **house) == 99.0


def test_own_grow_times_of_rebuilds_and_sinks():
    """A végleges filmben az újjáépülés a saját idejét nem kapta meg (mindig GROW_YEARS): a
    templomszakaszon 30 s-ig állt félkész ház. A kinövés, az újjáépülés és a süllyedés ideje
    soronként megadható (scene.cap_rise)."""
    from citylapse.timeline import solid_factor

    kw = {"year": 1700.0, "gone": 1800.0, "rebuild": 1830.0, "wall": False}
    assert solid_factor(1829.5, regrow=1.0, **kw) == pytest.approx(0.5)
    assert solid_factor(1800.25, sink=0.5, **kw) == pytest.approx(0.5)
    assert solid_factor(1699.5, grow=1.0, **kw) == pytest.approx(0.5)


def _grow_cases():
    import json
    from pathlib import Path

    path = Path(__file__).resolve().parent / "fixtures" / "grow_cases.json"
    return json.loads(path.read_text())["cases"]


@pytest.mark.parametrize("case", _grow_cases(), ids=lambda c: c["name"])
def test_building_z_matches_the_shared_grow_cases(case):
    """Fowler/Google k23 #9: a Python-modell a közös esetlistán (tests/fixtures/grow_cases.json;
    a Blender Grow node-ja ugyanezt a tests/test_grow_node.py-ban futtatja)."""
    from citylapse.timeline import building_z

    r = case["row"]
    for z, want in zip(case["z"], case["expect"], strict=True):
        got = building_z(z, now=case["now"], base=100.0, height=10.0, year=r["year"],
                         gone=r.get("gone", 1e9), rebuild=r.get("rebuild", 1e9),
                         wall=not r.get("abandoned", False), rise=r.get("rise", False),
                         grow=r.get("grow"), regrow=r.get("regrow"), sink=r.get("sink"),
                         eave=r.get("eave"))
        assert got == pytest.approx(want, abs=1e-4)


def _lid_cases():
    import json
    from pathlib import Path

    path = Path(__file__).resolve().parent / "fixtures" / "grow_cases.json"
    return json.loads(path.read_text())["lid_cases"]


@pytest.mark.parametrize("case", _lid_cases(), ids=lambda c: c["name"])
def test_lid_shown_matches_the_shared_cases(case):
    """k24 (#253): a tetőlapok láthatósága a közös esetlistán (a Blender Grow node-ja ugyanezt
    a tests/test_grow_node.py-ban futtatja)."""
    from citylapse.timeline import lid_shown

    r = case["row"]
    got = lid_shown(now=case["now"], base=100.0, height=10.0, year=r["year"],
                    gone=r.get("gone", 1e9), rebuild=r.get("rebuild", 1e9),
                    wall=not r.get("abandoned", False), rise=r.get("rise", False),
                    grow=r.get("grow"), regrow=r.get("regrow"), sink=r.get("sink"),
                    eave=r.get("eave"), slope_top=r.get("slope_top", 0.0))
    assert got is case["expect"]


def test_a_growing_house_shows_its_wall_before_its_roof():
    """k24 (#253, kritika-k23 P2-1: „a ház az első fél másodpercben lapos tetőként fekszik a
    füvön”): a talajtól arányosan nyúló házon a tető végig lapított volt, a talp pedig a lejtő
    felső pontja alatt (a szentendrei terven medián 1,7 m) – a 11 610 kinövő házból 11 607-nél
    átlag 14 kockán át látszott a tető, miközben a fal a terep fölött 1 m-nél alacsonyabb volt.
    Most: a tetőlapok csak akkor látszanak, ha a fal a lejtő felől is legalább WALL_FIRST_M
    (vagy kész); a görbe gyorsan indul; a tető a fal után emelkedik, alakja nem a talajon lapul."""
    from citylapse.timeline import WALL_FIRST_M, building_z, lid_shown

    # lejtős telek: talp 100 m, a lejtő felső pontja 102 m (lábazat), eresz 106, gerinc 109
    row = {"base": 100.0, "height": 9.0, "year": 1830.0, "gone": 1e6, "rebuild": 1e6,
           "grow": 1.0, "eave": 106.0}
    shown = 0
    for k in range(1, 100):
        now = 1829.0 + k / 100
        if lid_shown(now=now, slope_top=2.0, **row):
            shown += 1
            assert building_z(106.0, now=now, **row) - 102.0 >= WALL_FIRST_M, k
    assert shown > 60  # a kinövés nagy részében a tető látszik
    assert not lid_shown(now=1829.05, slope_top=2.0, **row)  # az elején csak a fal
    assert lid_shown(now=1830.0, slope_top=2.0, **row)
    # gyorsan induló görbe: a kinövés 20%-ánál a sík telken már legalább 1 m fal
    assert building_z(106.0, now=1829.2, **row) - 100.0 >= 1.0
    # előbb a fal: amíg a fal nincs kész, a tető az eresz síkjában (fedél), utána emelkedik
    assert building_z(109.0, now=1829.1, **row) == pytest.approx(building_z(106.0, now=1829.1,
                                                                             **row))
    assert building_z(106.0, now=1829.5, **row) == pytest.approx(106.0)
    assert 106.0 < building_z(109.0, now=1829.5, **row) < 109.0
    assert building_z(109.0, now=1830.0, **row) == 109.0
    # a műemlék tetője végig látszik; a romon nincs tető, amíg az új ház a romfal alatt jár
    assert lid_shown(now=1829.05, slope_top=2.0, rise=True, **row)
    ruin = {**row, "gone": 1800.0, "rebuild": 1830.0, "regrow": 1.0}
    assert not lid_shown(now=1810.0, **{k: v for k, v in ruin.items() if k != "grow"})


def test_dwell_on_close_events_stays_before_the_next_one():
    """Fowler k2 #10: a megállás alatt eltelő év (`held`) a következő eseményév előtt marad
    (Sydney k2: 1788, 1788,12 és 1788,85 egymás után)."""
    from citylapse.timeline import DWELL_YEARS

    keys = auto_keys(1788, 1800, [1788.12, 1788.85], frames_per_year=100,
                     dwell={1788: 48, 1788.12: 48})
    years = [y for _, y in keys]
    assert years == sorted(years)
    assert years[1] == pytest.approx(1788.06)  # a 0,12 év fele, nem DWELL_YEARS
    assert years[3] == pytest.approx(1788.12 + (1788.85 - 1788.12) / 2)
    keys = auto_keys(1788, 1800, [1795], frames_per_year=100, dwell={1788: 48})
    assert keys[1][1] == pytest.approx(1788 + DWELL_YEARS)
