from citylapse.cards import end_card_lines, title_card_lines

CFG = {"title": "SZENTENDRE", "year_range": [1690, 2025],
       "timeline": {"keys": [[1, 1690], [100, 2023]]},
       "audio": {"music": [{"credit": "Kevin MacLeod: Dark Times (incompetech.com), CC BY 4.0, https://x"}],
                 "sfx": [{"credit": "laptaper: fire roar (freesound.org/s/1), CC0"},
                         {"credit": "craigsmith: R12 (freesound.org/s/2), CC0"}]}}


def test_title_card_has_city_and_year_span():
    lines = [t for t, _ in title_card_lines(CFG)]
    assert lines[0] == "SZENTENDRE" and "1690" in lines[1] and "2023" in lines[1]


def test_end_card_credits_data_music_sounds_and_photos():
    caps = [{"photo": {"credit": "DimiTalen · CC0 · Wikimedia Commons"}}]
    text = "\n".join(t for t, _ in end_card_lines(CFG, caps))
    assert "OpenStreetMap" in text and "ODbL" in text
    assert "Kevin MacLeod: Dark Times (incompetech.com), CC BY 4.0" in text
    assert "https://x" not in text  # a hosszú URL a leírásba kerül, a képre nem
    assert "laptaper" in text and "craigsmith" in text and "DimiTalen" in text


def test_wrap_card_breaks_long_credit_lines_at_word_boundaries():
    from citylapse.cards import wrap_card

    lines = [("FORRÁSOK", "big"), ("egy kettő három négy öt hat hét nyolc", "line")]
    out = wrap_card(lines, {"line": 15})
    assert out[0] == ("FORRÁSOK", "big")
    assert [t for t, s in out[1:]] == ["egy kettő három", "négy öt hat hét", "nyolc"]
    assert all(s == "line" for _, s in out[1:])


def test_end_card_heading_says_photos_only():
    from citylapse.cards import end_card_lines

    cfg = {"audio": {}}
    caps = [{"year": 1, "title": "A", "photo": {"credit": "X · CC0 · Wikimedia Commons"}}]
    assert ("Fotók", "head") in end_card_lines(cfg, caps)


def test_hook_card_states_the_present_and_the_span():
    from citylapse.cards import hook_card_lines

    cfg = {"title": "SZENTENDRE", "timeline": {"keys": [[1, 1690], [100, 2025.5]],
                                               "population": [[1785, 3522], [2021, 27534]]}}
    lines = hook_card_lines(cfg, events=["FIRE", "FLOOD", "WAR"])
    assert lines[:2] == [("SZENTENDRE", "big"), ("1690 – 2025", "big")]
    assert ("MA 27 534 LAKOS", "small") in lines
    assert ("FIRE · FLOOD · WAR", "mid") in lines


def test_title_card_is_only_city_and_year_span():
    """5. kör (a tulajdonos): az események sora és a „3D TIMELAPSE” nem kell."""
    lines = [t for t, _ in title_card_lines(CFG, ["FIRE", "FLOOD"])]
    assert lines == ["SZENTENDRE", "1690 – 2023"]


def test_first_millennium_years_get_a_prefix_and_no_year_count():
    """7. kör: „I. SZ. 100 – 2026”; az évek száma („1926 ÉV”) sehol nem kerül ki (a
    tulajdonos kérése: évszámnak látszik)."""
    from citylapse.cards import hook_card_lines, year_span

    cfg = {"title": "SZENTENDRE", "timeline": {"keys": [[1, 100], [500, 2026.5]]}}
    assert year_span(cfg) == "I. SZ. 100 – 2026"
    lines = hook_card_lines(cfg, ["TŰZVÉSZ"])
    assert lines[2] == ("TŰZVÉSZ", "mid")
    assert not any("ÉV" in text.split() for text, _ in lines)
