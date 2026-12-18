"""Az árvíz vízfelülete: a magassága és az átlátszósága képkockánként – a Blender
(blender/scenekit/effects.py) és a render előtti ellenőrzés (plan_check.check_flood_water) közös
képlete, valamint a meder és a part faragása (blender/scenekit/terrain.py), amin a víz átlép.

Vízmaszkkal a meder lapos és vízszínűre festett (a vízszint alatt WET_DEPTH_M-rel), a part
legalább SHORE_MARGIN_M-rel a vízszint fölött, a vízsík pedig WATER_PLANE_DROP_M-rel a meder
alatt rejtőzik. Árvízkor a sík felemelkedik: átlép a medren (ott a sima, festett partvonalat a
rács szerinti lépcsős metszés váltja) és a lapos parti sávon (ez egyszerre kerül víz alá).
9. kör (próbarender, 2:24,2): ez az apadáskor egy kockán történt – most a sík az átlépés alatt
fokozatosan válik láthatóvá (water_alpha)."""

import math

from .interp import smoothstep

SHORE_MARGIN_M = 0.5  # ennél alacsonyabb terep a víz alá kerül (z-fighting ellen)
SHORE_SOFT_M = 0.5  # a száraz part e sáv alatt simul a SHORE_MARGIN_M-hez (#248: nincs lapos sáv)
UNDERWATER_DEPTH_M = 2.0
WET_DEPTH_M = 0.3  # vízmaszkkal: a meder lapos, ennyivel a vízszint alatt, vízszínűre festve
# vízmaszkkal a vízsík jóval a meder alá kerül (csak az árvíz emeli fel): 0,6 m-nél távolról
# a két felület csíkosan átvillant (kritika-5, z-fighting)
WATER_PLANE_DROP_M = 3.0


def flood_frames(timeline, frames) -> list[int]:
    """Az árvizes képkockák (a vízszint ezeken mozog, a vízsík ezeken kap kulcsot), egy-egy kocka
    ráhagyással (Szfv k12, #529: az effects-ből, hogy a plan_check is ugyanezt lássa)."""
    floods = [e for e in timeline.effects if e.kind == "flood"]
    return sorted({f for e in floods for f in frames
                   if timeline.effect_intensity(e, f) > 0
                   or timeline.effect_intensity(e, f - 1) > 0
                   or timeline.effect_intensity(e, f + 1) > 0})


def plane_alpha(timeline, frame: float, exaggeration: float, plane_drop: float) -> float:
    """A vízsík kulcsolt átlátszatlansága a kockán (effects.build_effects ezt írja): maszk nélkül
    1, maszkkal az emelkedésből (water_alpha) és a visszahúzódásból (recede_alpha) – nyugalomban
    0 (Szfv k12, #529: a plan_check ugyanebből mér)."""
    if plane_drop <= 0:
        return 1.0
    offset = water_offset(timeline, frame, exaggeration, plane_drop)
    return water_alpha(offset, plane_drop) * recede_alpha(timeline, frame)


def plane_hidden(timeline, plane_drop: float, frames=None) -> bool:
    """k11 (#516, kritika-szekesfehervar-k10 P1-1: a 25–34 km-es visszapörgetésben a vízsík a
    sötétre színezett meder helyén csíkosan átvillant): vízmaszkkal (`plane_drop` > 0) a vízsík
    nyugalomban a meder alatt van (water_alpha: 0), és csak árvízkor kap kulcsot; árvíz nélkül
    kulcs sincs, így teljes alfával renderelődne, és a távoli képeken a mélységpuffer nem
    választja el a medertől. Ilyenkor rejtett (effects.build_effects; plan_check
    „a víz nem villog kockánként”). Szfv k12 (#521): csak a kamera elől (`visible_camera`) – a
    renderből kivett síkkal (`hide_render`, k11) a földre vetett árnyékok halványak és szemcsések
    lettek (tests/test_repo_rules.py). Szfv k12 (#529, Codex k11 flood.py:35): a döntés a valódi
    kulcsokból – ha a deklarált árvíznek a film kockáin (`frames`, alapból a film) nincs árvizes
    kockája, a sík kulcs nélkül teljes alfával renderelődne, ezért ilyenkor is rejtett."""
    if frames is None:
        frames = range(timeline.frame_start, timeline.frame_end + 1)
    return plane_drop > 0 and not flood_frames(timeline, frames)
# a vízsík a mederszinttől eddig a vízszint fölötti magasságig válik láthatóvá: a parti sáv
# (SHORE_MARGIN_M) átlépése így áttetsző, a lépcsős partvonal fokozatosan jelenik meg. k24 (#248):
# 4 → 5 m – a szintgörbe a part alján gyorsabban emeli a vizet, 4 m-rel a beúszás 5 kockára
# sűrűsödött (helyi 25%-os render, tools/frame_diff.py: 1,17-es csúcs a 0,5-ös átlag mellett); 6 m
# fölött a rövidebb TikTok-árvíz „árvíz vize” tervtesztje (check_flood_water) 10% fölé ment
WATER_FADE_TOP_M = 5.0


def water_offset(timeline, frame: float, exaggeration: float, plane_drop: float) -> float:
    """A vízsík emelkedése a nyugalmi helyzetéhez képest: a túlzott terep miatt a víz is a
    túlzás szorzójával emelkedik, és a sík süllyesztését is ledolgozza – így pontosan azok a
    házak kerülnek víz alá, amelyeket a ruins összedönt (Codex k4). Az emelkedés üteme az
    árvíz szintgörbéje (`level_curve`, #248) szerint: a szárazföld egyenletesen kerül víz alá."""
    floods = [e for e in timeline.effects if e.kind == "flood"]
    if not floods:
        return 0.0
    q = [curve_fraction(e.level_curve, timeline.effect_intensity(e, frame)) for e in floods]
    return sum(exaggeration * e.rise * v for e, v in zip(floods, q, strict=True)) \
        + plane_drop * max(q)


# #248 (a tulajdonos a k23-as renderről: „tud-e a duna egy picit kisebb lépésekben,
# folyamatosabban kiönteni és visszamenni, főleg a pataknál látványos ez”): a vízszint az
# erősséggel lineárisan emelkedett, így a lapos völgyek (a Bükkös-patak torkolata) egy-két kocka
# alatt kerültek víz alá. A szintgörbe a terep magasságeloszlásából (az árvíz körüli
# LEVEL_CURVE_RADIUS_M sugarú négyzetben) úgy osztja be a szintet, hogy az elöntött szárazföld az
# erősséggel közel egyenletesen nőjön; a súly LEVEL_CURVE_LINEAR része a szinttel lineáris
# (ahol nincs mit elönteni, ott is halad, és a meder fölötti rejtett emelkedés sem egy kocka).
LEVEL_CURVE_STEPS = 256  # 64-gyel egy pontköz (7 ha) egy kockán ment víz alá a part alján
LEVEL_CURVE_RADIUS_M = 1500.0
LEVEL_CURVE_LINEAR = 0.15
LEVEL_CURVE_SUB = 2  # a rács celláit ennyiszer ennyi bilineáris mintával bontjuk


def curve_fraction(curve, k: float) -> float:
    """A szintgörbe értéke az erősségnél (0..1): a teljes emelkedés hányada, a görbe egyenletes
    erősség-pontjai közt lineárisan; görbe nélkül maga az erősség (a régi, lineáris szint)."""
    if not curve:
        return k
    u = min(max(k, 0.0), 1.0) * (len(curve) - 1)
    i = min(int(u), len(curve) - 2)
    return curve[i] + (curve[i + 1] - curve[i]) * (u - i)


def curve_intensity(curve, q: float) -> float:
    """A curve_fraction inverze: melyik erősségnél éri el a szint a teljes emelkedés `q`
    hányadát (a görbe szigorúan nő; görbe nélkül maga `q`)."""
    import bisect

    q = min(max(q, 0.0), 1.0)
    if not curve:
        return q
    i = min(max(bisect.bisect_right(curve, q) - 1, 0), len(curve) - 2)
    span = curve[i + 1] - curve[i]
    u = (q - curve[i]) / span if span > 0 else 0.0
    return min((i + min(max(u, 0.0), 1.0)) / (len(curve) - 1), 1.0)


def reach_intensity(e, height: float, exaggeration: float, plane_drop: float) -> float:
    """Az árvíz erőssége, amikor a vízsík eléri a vízszint fölött `height` méterrel (túlzás
    nélkül) álló pontot: a sík a nyugalmi helyzetéből (vízszint − plane_drop) a csúcsig
    (vízszint + exaggeration × rise) a szintgörbe szerint emelkedik (water_offset)."""
    total = exaggeration * e.rise + plane_drop
    return curve_intensity(e.level_curve, (exaggeration * height + plane_drop) / total)


def level_curve(heights, low: float, high: float, steps: int = LEVEL_CURVE_STEPS,
                linear: float = LEVEL_CURVE_LINEAR) -> list[float]:
    """A szintgörbe: `steps` + 1 egyenletes erősségpontban a teljes emelkedés hányada (0 → a
    nyugalmi `low`, 1 → a csúcs `high`), úgy, hogy a súly – az elöntött szárazföld aránya
    (`heights`: a rendezett partminták, land_heights) (1 − linear)-szeresen, a szint aránya
    linear-szorosan – az erősséggel egyenletesen nőjön. Szárazföld nélkül lineáris."""
    import bisect

    span = high - low
    land = [h for h in heights if low < h < high]
    if not land or span <= 0:
        return [i / steps for i in range(steps + 1)]
    n = len(land)

    def weight(level: float) -> float:
        return (1 - linear) * bisect.bisect_left(land, level) / n \
            + linear * (level - low) / span

    out = [0.0]
    for i in range(1, steps):
        target, a, b = i / steps, low, high
        for _ in range(48):  # felezés: a súly a szintben monoton
            mid = (a + b) / 2
            a, b = (mid, b) if weight(mid) < target else (a, mid)
        # szigorúan nő, de a hátralévő pontoknak is marad hely 1 alatt (Codex k24 #4)
        room = 1.0 - (steps - i) * 1e-5
        out.append(round(min(max((b - low) / span, out[-1] + 1e-5), room), 5))
    return [*out, 1.0]


WATER_MASK_MIN = 0.5  # a vízmaszk (vörös, 0..1) ettől víz; a Blender Landcover.has_water is


def mask_red(png: bytes):
    """A vízmaszk-PNG vörös csatornája `red_at(i, j)` (0..1, j alulról, mint a Blender
    képpixelei), a mérete, és hogy nem üres-e (WATER_MASK_MIN; a Blender Landcover.has_water
    ugyanígy) – a wet_fraction_lookup bemenete a Blenderen kívül."""
    from .png import decode_png

    im = decode_png(png)
    w, h, c = im.width, im.height, im.channels
    return ((lambda i, j: im.data[((h - 1 - j) * w + i) * c] / 255.0), (w, h),
            max(im.data[0::c], default=0) / 255.0 >= WATER_MASK_MIN)


def plane_drop(water_png: bytes | None) -> float:
    """A vízsík süllyesztése (m): nem üres vízmaszknál WATER_PLANE_DROP_M (a sík a meder alá
    kerül, terrain.build_terrain), különben 0 (Fowler/Google k24 #10: eddig a
    flood_level_curves mellékterméke volt)."""
    return WATER_PLANE_DROP_M if water_png is not None and mask_red(water_png)[2] else 0.0


def carved_terrain(grid, water_level: float, water_png: bytes | None, extent):
    """(z_at(i, j), a vízsík süllyesztése): a `grid` (túlzott rács) csúcspontjainak magassága a
    Blenderrel azonos faragás után (terrain.build_terrain: carved_height_frac a rácslépésnyi
    sugarú maszkaránnyal; üres vagy hiányzó maszknál carved_height, süllyesztés nélkül)."""
    frac = None
    if water_png is not None:
        red, size, any_wet = mask_red(water_png)
        if any_wet:
            frac = wet_fraction_lookup(red, size, extent, True, radius_m=grid.step)

    def z_at(i: int, j: int) -> float:
        h = grid.at(i, j)
        if frac is None:
            return carved_height(h, water_level, None)
        return carved_height_frac(h, water_level, frac(grid.x0 + i * grid.step,
                                                       grid.y0 + j * grid.step))
    return z_at, (WATER_PLANE_DROP_M if frac is not None else 0.0)


def flood_level_curves(effects: list[dict], grid, water_level: float, exaggeration: float,
                       water_png: bytes | None, extent) -> dict[int, list[float]]:
    """Az árvizek szintgörbéje (`level_curve`, #248) effekt-indexenként: a faragott terepen
    (carved_terrain) a nyugalmi síktól a csúcsig. A hívó írja az effektekbe (Fowler/Google k24
    #10: eddig helyben írta, és mellékesen a süllyesztést adta vissza – az a plane_drop)."""
    floods = [i for i, e in enumerate(effects) if e["kind"] == "flood" and e.get("rise")]
    if not floods:
        return {}
    z_at, drop = carved_terrain(grid, water_level, water_png, extent)
    out = {}
    for i in floods:
        e = effects[i]
        hs = land_heights(z_at, grid, (e["x"], e["y"]), LEVEL_CURVE_RADIUS_M, water_level)
        out[i] = level_curve(hs, water_level - drop, water_level + exaggeration * e["rise"])
    return out


def land_heights(z_at, grid, center: tuple[float, float], radius: float, water_level: float,
                 sub: int = LEVEL_CURVE_SUB) -> list[float]:
    """A faragott terep rendezett mintamagasságai a víz fölött (a meder nem új víz) a `center`
    körüli `radius` félszélességű négyzetben: a rács celláit `sub`×`sub` bilineáris mintával
    (`z_at(i, j)`: a csúcspont faragott magassága, mint a Blender terepén)."""
    cx, cy = center
    i0 = max(int((cx - radius - grid.x0) / grid.step), 0)
    i1 = min(int((cx + radius - grid.x0) / grid.step) + 1, grid.nx - 1)
    j0 = max(int((cy - radius - grid.y0) / grid.step), 0)
    j1 = min(int((cy + radius - grid.y0) / grid.step) + 1, grid.ny - 1)
    zs = {(i, j): z_at(i, j) for j in range(j0, j1 + 1) for i in range(i0, i1 + 1)}
    fs = [(s + 0.5) / sub for s in range(sub)]
    out = []
    for j in range(j0, j1):
        for i in range(i0, i1):
            a, b, c, d = zs[i, j], zs[i + 1, j], zs[i, j + 1], zs[i + 1, j + 1]
            for fv in fs:
                for fu in fs:
                    h = (a * (1 - fu) + b * fu) * (1 - fv) + (c * (1 - fu) + d * fu) * fv
                    if h > water_level:
                        out.append(h)
    out.sort()
    return out


def water_alpha(offset: float, plane_drop: float) -> float:
    """A vízsík átlátszatlansága az emelkedéséből: maszk nélkül (plane_drop = 0) a sík maga a
    víz, mindig látszik; maszkkal a medertől (−WET_DEPTH_M) WATER_FADE_TOP_M-ig úszik be."""
    if plane_drop <= 0:
        return 1.0
    height = offset - plane_drop  # a sík a vízszinthez képest
    span = WATER_FADE_TOP_M + WET_DEPTH_M
    return smoothstep(min(max((height + WET_DEPTH_M) / span, 0.0), 1.0))


def wet_lookup(red_at, size: tuple[int, int], extent, any_wet: bool):
    """(x, y) → vízen van-e a pont a vízmaszk szerint (legközelebbi pixel; `red_at(i, j)` 0..1,
    j alulról), vagy None, ha a maszk üres (pl. hiányzik az OSM-ből a folyó): ilyenkor a
    magasság szerinti szabály marad, különben a folyó szárazfölddé válna. A Blender
    (terrain.Landcover.wet) és a render előtti ellenőrzés (plan_check) közös szabálya."""
    if not any_wet:
        return None
    (w, h), (x0, y0, x1, y1) = size, extent

    def wet(x: float, y: float) -> bool:
        i = min(max(int((x - x0) / (x1 - x0) * w), 0), w - 1)
        j = min(max(int((y - y0) / (y1 - y0) * h), 0), h - 1)
        return red_at(i, j) > 0.5
    return wet


def wet_fraction_lookup(red_at, size: tuple[int, int], extent, any_wet: bool,
                        radius_m: float = 0.0):
    """(x, y) → a vízmaszk aránya (0..1) a pont körüli `radius_m` sugarú négyzetben (összegzett
    területtáblával, O(1)), sugár nélkül bilineárisan; üres maszknál None (#70: a csúcspontonkénti
    igen/nem kivájás a 30 m-es rácson lépcsőt rajzolt; a ~10 m-es pixelű bináris maszk bilineáris
    mintája a rácspontok kétharmadán 0 vagy 1 maradt – Fowler/Google k14)."""
    if not any_wet:
        return None
    (w, h), (x0, y0, x1, y1) = size, extent
    if radius_m <= 0:
        def frac(x: float, y: float) -> float:
            u = min(max((x - x0) / (x1 - x0) * w - 0.5, 0.0), w - 1.0)
            v = min(max((y - y0) / (y1 - y0) * h - 0.5, 0.0), h - 1.0)
            i, j = min(int(u), max(w - 2, 0)), min(int(v), max(h - 2, 0))
            fu, fv = u - i, v - j
            i1, j1 = min(i + 1, w - 1), min(j + 1, h - 1)
            top = red_at(i, j) * (1 - fu) + red_at(i1, j) * fu
            bottom = red_at(i, j1) * (1 - fu) + red_at(i1, j1) * fu
            return top * (1 - fv) + bottom * fv
        return frac
    sat = [[0.0] * (w + 1) for _ in range(h + 1)]  # összegzett területtábla
    for j in range(h):
        acc, row, prev = 0.0, sat[j + 1], sat[j]
        for i in range(w):
            acc += red_at(i, j)
            row[i + 1] = prev[i + 1] + acc
    rx = max(round(radius_m / (x1 - x0) * w), 1)
    ry = max(round(radius_m / (y1 - y0) * h), 1)

    def mean(x: float, y: float) -> float:
        ci = int((x - x0) / (x1 - x0) * w)
        cj = int((y - y0) / (y1 - y0) * h)
        a, b = min(max(ci - rx, 0), w), min(max(ci + rx + 1, 0), w)
        c, d = min(max(cj - ry, 0), h), min(max(cj + ry + 1, 0), h)
        if a >= b or c >= d:
            return 0.0
        total = sat[d][b] - sat[c][b] - sat[d][a] + sat[c][a]
        return total / ((b - a) * (d - c))
    return mean


def carved_height_frac(h: float, water_level: float, frac: float) -> float:
    """A kivájt terep a vízmaszk aránya (`frac`, 0..1) szerint: 0,5 alatt a száraz part (a rajta
    álló épületek, töltések talpa nem mozdul), fölötte a part széléről (vízszint + SHORE_MARGIN_M)
    a mederig lineárisan – a part lejt, nem lépcsőzik (#70)."""
    bank = carved_height(h, water_level, False)
    if frac < 0.5:  # a száraz pont marad (Codex k14: a part süllyedt, az épületek nem)
        return bank
    bed = carved_height(h, water_level, True)
    shore = min(bank, water_level + SHORE_MARGIN_M)  # a vizes pont a part széléről lejt
    return shore + (bed - shore) * min((frac - 0.5) / 0.5, 1.0)


def carved_height(h: float, water_level: float, wet: bool | None) -> float:
    """A terep magassága a faragás után (blender/scenekit/terrain.build_terrain): vízmaszkkal
    a meder WET_DEPTH_M-rel a vízszint alatt, a part legalább SHORE_MARGIN_M-rel fölötte;
    maszk nélkül (wet = None) a vízszint közeli terep a víz alá kerül."""
    if wet is not None:
        return water_level - WET_DEPTH_M if wet else dry_bank(h, water_level)
    return h if h > water_level + SHORE_MARGIN_M else water_level - UNDERWATER_DEPTH_M


def dry_bank(h: float, water_level: float) -> float:
    """A száraz part magassága: legalább SHORE_MARGIN_M-rel a vízszint fölött, de nem egy
    lapos sávban (#248: a vízszint közeli terep egy szintre került, és egy kockán ment víz alá),
    hanem SHORE_SOFT_M alatt exponenciálisan simulva – szigorúan nő, a tetején az eredeti."""
    top = water_level + SHORE_MARGIN_M + SHORE_SOFT_M
    return h if h >= top else top - SHORE_SOFT_M + SHORE_SOFT_M * math.exp((h - top) / SHORE_SOFT_M)


# iszap az árvíz után (issue #35, konkurencia-k12: Grachtengordel – a víz után a talaj néhány
# másodpercig iszapszínű): az árvíz alatt (víz alatt) és utána MUD_HOLD_S-ig teljes, majd
# MUD_FADE_S alatt eltűnik; a Blender a terep színét az árvíz csúcsszintje alatt keveri
MUD_RGB = (0.22, 0.17, 0.11)  # nedves iszap: a fényben a 0,36 homoknak hatott
MUD_HOLD_S, MUD_FADE_S = 1.5, 3.0


MUD_STEP_FRAMES = 6  # a felfutás kulcsai ennyi kockánként (a víz emelkedését követik)


def mud_keys(timeline) -> list[tuple[float, float]]:
    """(kocka, iszap 0..1) kulcsok az első árvíz körül; árvíz nélkül üres. A felfutás az árvíz
    erősségét követi (a víz előtt nincs iszap – review k13: egy kockán az egész ártér barnult),
    a csúcstól MUD_HOLD_S-ig az árvíz vége után teljes, majd MUD_FADE_S alatt eltűnik."""
    floods = [e for e in timeline.effects if e.kind == "flood"]
    if not floods:
        return []
    e = floods[0]
    start, end = timeline.effect_frames(e)
    keys, f = [(start - 1, 0.0)], math.ceil(start)
    while f < end and (v := timeline.effect_intensity(e, f)) < 0.999:
        keys.append((f, v))
        f += MUD_STEP_FRAMES
    hold = end + MUD_HOLD_S * timeline.fps
    return [*keys, (min(f, end), 1.0), (hold, 1.0), (hold + MUD_FADE_S * timeline.fps, 0.0)]


def peak_offset(timeline, frames, exaggeration: float, plane_drop: float) -> float:
    """A vízsík legnagyobb emelkedése (a nyugalmi helyzetéhez képest) az árvíz alatt."""
    return max((water_offset(timeline, f, exaggeration, plane_drop) for f in frames),
               default=0.0)



MUD_EDGE_M = 0.8  # az iszapsáv széle ennyi méter alatt lágyul el (k14, #60)


def mud_band(z: float, *, above: float, below: float, edge: float = MUD_EDGE_M) -> float:
    """Az iszap ereje a terep `z` magasságán (0..1): az `above` fölött (az alsó él ott kezdődik,
    alatta 0 – a meder nem barnul; a shader ide a vízszint + a zaj felét adja, Google k14) és a
    `below` (árvízcsúcs) alatt 1, a széleken `edge` méteres smoothstep-átmenettel (k14, #60,
    kritika-k13 P2-5: az éles küszöb a terep rácsát rajzolta ki). A terep-shader
    (blender/scenekit/terrain.add_flood_mud) ugyanezt számolja, zajjal megtörve."""
    from . import formulas

    return formulas.mud_band(formulas.NUM, z, above=above, below=below, edge=edge)


def recede_alpha(timeline, frame: float) -> float:
    """A vízsík átlátszatlanságának szorzója a csúcs után: a visszahúzódó víz az erősséggel
    együtt el is halványul (k14, #60, helyi állókép: a süllyedő sík a durva terepráccsal metszve
    lépcsős partvonalat rajzolt); a csúcsig és árvíz nélkül 1."""
    out = 1.0
    for e in (e for e in timeline.effects if e.kind == "flood"):
        start, end = timeline.effect_frames(e)
        if not start <= frame <= end:
            continue
        peak = max(range(round(start), round(end) + 1),
                   key=lambda f, e=e: timeline.effect_intensity(e, f))
        if frame > peak:
            out = min(out, smoothstep(timeline.effect_intensity(e, frame)))
    return out
