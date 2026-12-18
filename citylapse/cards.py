"""Nyitó- és záróképernyő szövegei: a cím, és a forrásmegjelölések (OpenStreetMap: ODbL,
zene: CC BY, fotók: CC BY-SA/CC0), amelyeket a licencek a videóban is megkövetelnek.

A Blender-oldal (blender/render_cards.py) ebből renderel PNG-t; stílus: "big", "mid",
"small", "head" (fejléc), "line" (forrássor).
"""

DATA_CREDITS = [
    "Térkép, épületek, utak: © OpenStreetMap közreműködők (ODbL)",
    "Domborzat: AWS Terrain Tiles (Mapzen, terrarium)",
]


def _short(credit: str) -> str:
    """A forrássor a képen URL nélkül (a teljes forrás a videó leírásában áll)."""
    return ", ".join(p for p in credit.split(", ") if not p.startswith("http")).strip()


def format_year(year: int) -> str:
    """Évszám a kártyán: az első évezred évei „I. SZ.” előtaggal (7. kör: a római előzmény
    miatt a „100 – 2026” félreérthető volt)."""
    return f"I. SZ. {year}" if year < 1000 else str(year)


def year_span(cfg: dict) -> str:
    """Az idővonal első és utolsó éve („1690 – 2026”, „I. SZ. 100 – 2026”): ugyanez áll a
    címkártyán, a YouTube-címben és a HUD utolsó évszámaként (kritika-2: eltérő évszámok)."""
    keys = cfg["timeline"]["keys"]
    # a záró megállás (2026,5) is 2026
    return f"{format_year(int(keys[0][1]))} – {format_year(int(keys[-1][1]))}"


def hook_card_lines(cfg: dict, events: list[str]) -> list[tuple[str, str]]:
    """A hook-nyitás szövege a mai városon (konkurencia-kritika 2., kritika-5): a város
    neve, az időtáv nagyban (a TikTok-vágásban külön cím nincs), az események és a mai
    lakosság."""
    pop = cfg["timeline"].get("population", [])
    # a Cinzelben nincs nyíl; az évek száma („1926 ÉV”) nem kerül ki (a tulajdonos kérése,
    # 2026-10-29: évszámnak látszik)
    if (sub := card_subtitle(cfg)) is not None:  # Szfv k16 (#550): évszámsor és lakosság helyett
        return [(cfg["title"], "big"), (sub, "big"),
                *([(" · ".join(events), "mid")] if events else [])]
    lines = [(cfg["title"], "big"), (year_span(cfg), "big")]
    if events:
        lines.append((" · ".join(events), "mid"))
    if pop:
        lines.append((f"MA {pop[-1][1]:,} LAKOS".replace(",", " "), "small"))
    return lines


def card_subtitle(cfg: dict) -> str | None:
    """Szfv k16 (#550, rendező: „intrónál a »fejedelem« kevés infó, milyen fejedelem”): a nyitó- és
    a címkártya második sora (`output.intro.card_subtitle`) az időtáv és a mai lakosság helyett –
    szám nélküli, beszédes szöveg; alapból nincs (a többi város változatlan)."""
    return ((cfg.get("output") or {}).get("intro") or {}).get("card_subtitle")


def title_card_lines(cfg: dict, events: list[str] = ()) -> list[tuple[str, str]]:
    """A címkártya; az események sora itt áll, ha a hook-kártya elmarad (kritika-ej2: a
    0,8 s-os hook olvashatatlan volt, a cím szó szerint megismételte)."""
    # 5. kör (a tulajdonos): csak a város neve és az időtáv – az események sora és a
    # „3D TIMELAPSE” nem kell; az `events` a TikTok-hookban marad
    return [(cfg["title"], "big"), (card_subtitle(cfg) or year_span(cfg), "mid")]


def end_card_lines(cfg: dict, captions: list[dict]) -> list[tuple[str, str]]:
    audio = cfg.get("audio", {})
    lines: list[tuple[str, str]] = [("FORRÁSOK", "big"), ("Adatok", "head")]
    lines += [(t, "line") for t in DATA_CREDITS]
    if music := audio.get("music"):
        lines.append(("Zene", "head"))
        lines += [(_short(m["credit"]), "line") for m in music if m.get("credit")]
    sounds = [*audio.get("sfx", []), *([audio["ambience"]] if audio.get("ambience") else [])]
    if sounds:
        authors = sorted({s["credit"].split(":")[0] for s in sounds if s.get("credit")})
        lines += [("Hangeffektek", "head"),
                  ("freesound.org (CC0): " + ", ".join(authors), "line")]
    photos = [c["photo"]["credit"] for c in captions if c.get("photo")]
    if photos:
        lines.append(("Fotók", "head"))
        lines += [(p, "line") for p in photos]
    lines.append(("A teljes forráslista a videó leírásában.", "small"))
    return lines


def wrap_card(lines: list[tuple[str, str]], width: dict[str, int]) -> list[tuple[str, str]]:
    """A stílusonként megadott karakterszélességnél hosszabb sorok szóhatáron tördelve (a
    záróképernyő bal hasábja keskeny, a jobb oldal a YouTube-zárólemezeké)."""
    out: list[tuple[str, str]] = []
    for text, style in lines:
        limit = width.get(style)
        if limit is None:
            out.append((text, style))
            continue
        row = ""
        for word in text.split():
            if row and len(row) + 1 + len(word) > limit:
                out.append((row, style))
                row = word
            else:
                row = f"{row} {word}" if row else word
        out.append((row, style))
    return out


# --- borítókép (tools/thumbnail.py) ---------------------------------------------------------
# a felső (időtáv) és az alsó (városnév) felirat betűmérete a kép rövidebb oldalához mérve
COVER_SPAN_SIZE, COVER_CITY_SIZE = 0.12, 0.14
# TikTok-k5 (#311, kritika-tiktok-k4 P3-5): a TikTok profilrácsa a függőleges borító középső
# 3:4-es kivágását mutatja (1080 × 1920-on y 240–1680 px), a videó alatt a leírássáv az alsó kb.
# 22%-ot takarja – a feliratok ebbe a sávba kerülnek, a sáv szélétől COVER_BAND_INSET-tel beljebb
COVER_DESCRIPTION_SHARE = 0.22
COVER_BAND_INSET = 0.04  # a kép magasságának arányában
# fekvő borító (a régi helyek): a felső felirat teteje módonként, a városnév alja
COVER_TOP_HORIZONTAL = {"before": 0.05, "arrow": 0.05, "plain": 0.04}
COVER_CITY_HORIZONTAL = 0.95
COVER_MODES = tuple(COVER_TOP_HORIZONTAL)


def cover_base(w: int, h: int) -> int:
    """A borító betűméreteinek alapja (a régi tools/thumbnail.py `base`-e)."""
    return min(w, h * 16 // 9)


def cover_safe_band(w: int, h: int) -> tuple[float, float]:
    """Függőleges borítón a feliratok sávja (a kép magasságának arányában): a középső 3:4-es
    kivágás teteje, és a kivágás alja vagy a leírássáv teteje, amelyik feljebb van."""
    crop = min(1.0, w * 4 / 3 / h)
    return (1 - crop) / 2, min((1 + crop) / 2, 1 - COVER_DESCRIPTION_SHARE)


def cover_anchors(w: int, h: int, mode: str = "before") -> tuple[float, float]:
    """A felső felirat tetejének és a városnév aljának helye (a kép magasságának arányában) a
    borító módja szerint (`before`: előtte–utána, `arrow`: nyíllal, `plain`: sima). Függőleges
    képen a cover_safe_band-ből (a sávon belül COVER_BAND_INSET-tel), fekvő képen a régi helyek;
    a sima fekvő borító felső felirata 0,04-en (review Fowler P2-4, Google P3-4: a kivétel itt
    él, nem a rajzolóban)."""
    if mode not in COVER_TOP_HORIZONTAL:
        raise ValueError(f"ismeretlen borítómód: {mode!r} ({', '.join(COVER_MODES)})")
    if h > w:
        lo, hi = cover_safe_band(w, h)
        return lo + COVER_BAND_INSET, hi - COVER_BAND_INSET
    return COVER_TOP_HORIZONTAL[mode], COVER_CITY_HORIZONTAL


def cover_rows(w: int, h: int, mode: str = "before") -> list[tuple[int, int]]:
    """A borító két feliratának (időtáv fent, városnév lent) függőleges kiterjedése px-ben
    (tető, alj; a betűméret teljes magasságával, felülbecslés): a felső a tetejéhez, az alsó az
    aljához igazítva – a tools/thumbnail.py ezek tetejére és aljára rajzol."""
    base = cover_base(w, h)
    top, bottom = cover_anchors(w, h, mode)
    y0, y1 = round(h * top), round(h * bottom)
    return [(y0, y0 + round(base * COVER_SPAN_SIZE)), (y1 - round(base * COVER_CITY_SIZE), y1)]
