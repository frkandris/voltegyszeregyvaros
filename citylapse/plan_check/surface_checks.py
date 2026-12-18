"""A felszín és a rét ellenőrzései (#447): üres rét, a beépült talaj kontrasztja és
világossága, a közeli zóna talajszíne, a felső harmad, tető és talaj, földfoltok, az utak
kiépülése és lüktetése, telkek és udvarok.
"""

import math
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass

from .. import far
from ..config import MAX_MEADOW, pc_entries, pc_limit
from ..rhythm import mmss
from .core import Plan, _aspect, _clock, _extent_pixel, _first_stock_year, _surface
from .measure import record

MEADOW_GRID = (16, 9)


def _marsh_ground(plan: Plan):
    """A mocsár (a `marsh` effektek, wet_ground.WetGround.marsh_at) a rétméréshez; None, ha a
    jelenetben nincs mocsár (gyorsítótárazva)."""
    if "meadow_marsh" not in plan.cache:
        from ..marsh import marsh_effects
        from ..wet_ground import WetGround

        marshes = marsh_effects(plan.timeline)
        plan.cache["meadow_marsh"] = WetGround(
            plan.grid, plan.meta["water_level"], plan.meta.get("vertical_exaggeration", 1.0),
            marshes) if marshes else None
    return plan.cache["meadow_marsh"]


def meadow_share(plan: Plan, frame: int) -> float:
    """A kép rácspontjainak mekkora része beépítetlen szárazföld (nem tető, nem víz, és egy
    tetőcellányira sincs ház – az udvar már beépített). Szfv k16 (#554 mellékhatása): a mocsár
    (az évében álló `marsh` effekt) nem rét – a vizes talajra ház nem nőhet, így a mocsár
    kitöltése nem házzal oldható meg; a mocsár a fejezet témája (1543: a mocsárvár ostroma)."""
    from ..screen_motion import ROOF_CELL_M, WEIGHT_LAND, hit, ray

    k = plan.track.get(frame)
    if k is None:
        return 0.0
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    surf = _surface(plan, frame)
    marsh, year = _marsh_ground(plan), plan.timeline.year_at(frame)
    hits = meadow = 0
    nx, ny = MEADOW_GRID
    for i in range(nx):
        for j in range(ny):
            p = hit(*ray(k, (i + 0.5) / nx, (j + 0.5) / ny, lens_mm=lens, aspect=aspect),
                    surf.floor, surf.top)
            if p is None:
                continue
            hits += 1
            if surf.weight(p) == WEIGHT_LAND and not any(
                    surf.roof(p[0] + dx * ROOF_CELL_M, p[1] + dy * ROOF_CELL_M) > -1e8
                    for dx in (-1, 0, 1) for dy in (-1, 0, 1)) \
                    and not (marsh is not None and marsh.marsh_at(p[0], p[1], year)):
                meadow += 1
    return meadow / hits if hits else 0.0


def check_meadow(plan: Plan, cfg: dict | None = None, share=None) -> list[str]:
    """A fejezetkép nem üres rét (kritika-k9 P1-2, P2-4: „a HÉV-kép kétharmada üres rét”): a
    cím közepén legfeljebb MAX_MEADOW. A házak évtartománya előtti (római, középkori) fejezetek
    kimaradnak – azok építményei nincsenek a tetőrácsban –, és a kezdetén álló is (TikTok-k3,
    #286: a betelepülés fejezete, a falu a cím alatt épül; a hosszú filmben az 1690-es fejezet a
    házak első éve, 1690,28 előtt áll, így eddig is kimaradt): erre check_settling_size mér.
    A `plan_check.meadow_accepted` (k3, #437) fejezetenként indokolt, magasabb
    határt ad (`max`); a határ alatti vagy ki nem értékelt fejezet kivétele elavult, az hiba.
    A `share` (plan, kocka) → rétarány a mérés varrata (alapból meadow_share; a tesztek
    álmérést adnak, Fowler/Google k3 P3-2)."""
    from ..shot_checks import is_chapter_year

    tl, out = plan.timeline, []
    accepted = pc_entries(cfg, "meadow_accepted")
    used: set[int] = set()
    first = _first_stock_year(plan, plan.buildings)
    for cap in tl.captions:
        if not cap.show or cap.year <= first:
            continue
        a, b = tl.caption_window(cap)
        f = round((a + b) / 2)
        got = (share or meadow_share)(plan, f)
        record("meadow", year=cap.year, frame=f, share=got)  # #448: a mért szám
        if got <= MAX_MEADOW:
            continue
        k = next((k for k, e in enumerate(accepted) if is_chapter_year(e["year"], [cap.year])),
                 None)
        limit = MAX_MEADOW if k is None else accepted[k]["max"]
        if k is not None:
            used.add(k)
        if got > limit + 1e-9:
            out.append(f"{_clock(plan, f)} {cap.title}: a kép {got:.0%}-a üres rét "
                       f"(legfeljebb {limit:.0%})")
    for k, e in enumerate(accepted):
        if k not in used:
            out.append(f"plan_check.meadow_accepted: a {e['year']:g}-es fejezet képe nem lépi "
                       f"túl a {MAX_MEADOW:.0%}-ot (vagy nem mért fejezet) – elavult kivétel")
    return out


# Sydney k3 (docs/sydney-k3-szerkezet-es-kontraszt.md 2. rész): a nagytotálon a beépült terület
# elválik a földtől – a beépült és a beépítetlen szárazföld talajszínének átlagai közt legalább
# `plan_check.built_contrast_min` ΔE (CIE76). Render nélkül: a kamera sugarai a terepen, a pont
# színe a talajrétegből (udvar, tér, beépült cella, ha az adott időre megjelent), különben a
# felszínborításból. Beépült a pont, ha a cellájában már áll ház – ugyanazon a rácson, amelyen a
# rajz a távoli dobozok udvarát festi (far.CellGrid: a talajréteg pixelrácsa, `yard_cell_m`-es
# cellák, meta.landcover.far_yards.cell_px), a doboz a ±half négyzetével, a közeli ház az alaprajza
# befoglaló téglalapjával és az udvar (scene.YARD_M) szélével (Fowler/Google P1-1: a mérés eddig
# a ház középpontjával és 40 m-es cellával dolgozott, a rajz ±half-fal és 30 m-rel).
BUILT_CONTRAST_ALT_M = 10000.0  # nagytotál: a kamera legalább ennyivel a terep fölött
BUILT_CONTRAST_STEP_S = 4.0  # ennyi filmidőnként egy kocka
BUILT_CONTRAST_GRID = (32, 18)
BUILT_MIN_POINTS = 20  # a kockán mindkét osztályból legalább ennyi pont (különben kimarad)


def built_grid(plan: Plan) -> "far.CellGrid | None":
    """A beépült cellák rácsa (far.CellGrid) a talajréteg kiterjedéséből és pixelrácsából, a
    rajz cellaméretével (meta.landcover.far_yards.cell_px; udvar nélkül a
    far.DEFAULT_YARD_CELL_M-ből, mint a scene.far_yard_cells). Talajréteg nélkül (nincs mire
    rajzolni) a felszínborítás rácsa; None, ha az sincs."""
    if (ground := ground_layer(plan)) is not None:
        img, extent = ground.img, ground.extent
    elif (imgs := _landcover_images(plan)) is not None:
        img, extent = imgs[0], imgs[2]
    else:
        return None
    lc = plan.meta.get("landcover") or {}
    px = ((lc.get("far_yards") or {}).get("cell_px")
          or far.cell_px(far.DEFAULT_YARD_CELL_M, extent, img.width))
    return far.CellGrid(extent, img.width, img.height, px)


def far_missing(plan: Plan) -> bool:
    """A jelenetnek van távoli rétege (meta.far), de a far.bin nincs a scene.json mellett (a
    git nem tárolja: data/*/far.bin)."""
    return bool((fm := plan.meta.get("far")) and not (plan.scene_dir / fm["file"]).exists())


def _built_years(plan: Plan, grid: "far.CellGrid") -> dict[tuple[int, int], float]:
    """A rács cellája → a cellát fedő legkorábbi ház éve (a távoli dobozok és a közeli házak
    udvarral; gyorsítótárazva)."""
    if (cells := plan.cache.get("built_years")) is not None:
        return cells
    from ..scene import YARD_M

    def near_rects():
        for b in plan.buildings:
            xs, ys = [p[0] for p in b["footprint"]], [p[1] for p in b["footprint"]]
            yield ((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2,
                   (max(xs) - min(xs)) / 2 + YARD_M, (max(ys) - min(ys)) / 2 + YARD_M, b["year"])
    cells = grid.cover(near_rects())
    if (fm := plan.meta.get("far")) and (path := plan.scene_dir / fm["file"]).exists():
        for cell, year in grid.cover(far.box_rects(path.read_bytes())).items():
            if cells.get(cell, math.inf) > year:
                cells[cell] = year
    plan.cache["built_years"] = cells
    return cells


def _landcover_images(plan: Plan):
    """(felszínborítás, vízmaszk, a rácsuk kiterjedése, talajréteg), gyorsítótárazva; None, ha a
    felszínborítás hiányzik."""
    if "landcover_images" in plan.cache:
        return plan.cache["landcover_images"]
    from ..png import decode_png

    lc, out = plan.meta.get("landcover") or {}, None
    if lc.get("file") and (path := plan.scene_dir / lc["file"]).exists():
        water = (decode_png((plan.scene_dir / lc["water"]).read_bytes())
                 if lc.get("water") and (plan.scene_dir / lc["water"]).exists() else None)
        out = (decode_png(path.read_bytes()), water, tuple(lc["extent"]), ground_layer(plan))
    plan.cache["landcover_images"] = out
    return out


def built_contrast(plan: Plan) -> list[tuple[int, float, float, int, int]]:
    """A nagytotál kockáin (a kamera BUILT_CONTRAST_ALT_M-rel a terep fölött, BUILT_CONTRAST_STEP_S
    filmidőnként): (kocka, ΔE a beépült és a beépítetlen szárazföld átlagszíne közt, ΔL, a beépült
    és a beépítetlen pontok száma). A kevés pontú kocka kimarad."""
    from ..screen_motion import WEIGHT_WATER, hit, ray

    if (imgs := _landcover_images(plan)) is None or (grid := built_grid(plan)) is None \
            or far_missing(plan):
        return []
    ground = imgs[3]
    tl, built = plan.timeline, _built_years(plan, grid)
    lens, aspect = plan.meta["camera"]["lens_mm"], _aspect(plan)
    step = max(1, round(BUILT_CONTRAST_STEP_S * tl.fps))
    nx, ny = BUILT_CONTRAST_GRID
    out = []
    for f in sorted(plan.track)[::step]:
        k = plan.track[f]
        if k.location[2] - plan.grid.sample(k.location[0], k.location[1]) < BUILT_CONTRAST_ALT_M:
            continue
        year = tl.year_at(f)
        now = tl.film_seconds(year) if ground and ground.code.name == "clock" else year
        surf = _surface(plan, f)
        labs: dict[bool, list] = {True: [], False: []}
        for i in range(nx):
            for j in range(ny):
                p = hit(*ray(k, (i + 0.5) / nx, (j + 0.5) / ny, lens_mm=lens, aspect=aspect),
                        surf.floor, surf.top, max_t=200000.0)
                if p is None or surf.weight(p) == WEIGHT_WATER:
                    continue
                if (rgb := _ground_rgb(imgs, p, now)) is None:
                    continue
                is_built = built.get(grid.cell_of(p[0], p[1]), math.inf) <= year
                labs[is_built].append(_lab([c / 255 for c in rgb[:3]]))
        a, b = labs[True], labs[False]
        if len(a) < BUILT_MIN_POINTS or len(b) < BUILT_MIN_POINTS:
            continue
        ma, mb = _mean_lab(a), _mean_lab(b)
        out.append((f, math.dist(ma, mb), ma[0] - mb[0], len(a), len(b)))
    return out


def _ground_rgb(imgs, p, now: float) -> bytes | None:
    """A talaj színe a `p` szárazföldi ponton (built_contrast): a talajréteg (udvar, tér,
    beépült cella), ha a `now` időre (a réteg kódjában) már megjelent, különben a
    felszínborítás; None a vízmaszkon és a képen kívül."""
    land, water, extent, ground = imgs
    if water is not None and (w := _extent_pixel(water, extent, p[0], p[1])) and w[0] > 127:
        return None
    if (rgb := _extent_pixel(land, extent, p[0], p[1])) is None:
        return None
    if ground is not None and (t := ground.shown_at(p[:2])) is not None and t <= now:
        rgb = _extent_pixel(ground.img, ground.extent, p[0], p[1])
    return rgb


def _mean_lab(labs: list) -> list[float]:
    """A Lab-színek átlaga (komponensenként)."""
    return [sum(v[i] for v in labs) / len(labs) for i in range(3)]


def check_built_contrast(plan: Plan, cfg: dict | None) -> list[str]:
    """A nagytotálon a város elválik a földtől (Sydney k3; built_contrast): a mért kockák
    mindegyikén legalább `plan_check.built_contrast_min` ΔE; egy összesítő sor, ha nem."""
    if (lo := pc_limit(cfg, "built_contrast_min")) is None:
        return []
    if far_missing(plan):  # a beépült cellák nélküle nem ismertek: hamis számot nem adunk
        return [f"nem mérhető: hiányzik a {plan.meta['far']['file']} a scene.json mellől "
                "(scripts/prepare_scene.py)"]
    rows = built_contrast(plan)
    bad = [r for r in rows if r[1] < lo]
    if not bad:
        return []
    worst = min(bad, key=lambda r: r[1])
    return [f"{len(bad)} nagytotál-kockán (a {len(rows)} mértből) a beépült és a beépítetlen föld "
            f"színe közel van: legrosszabb {_clock(plan, worst[0])} ΔE {worst[1]:.1f}, ΔL "
            f"{worst[2]:+.1f} (legalább ΔE {lo:g})"]


# Sydney k3 P1-3 (kritika-sydney-k3: Green Valley-ben 1961-ben „egybefüggő, egyenletes szürkésbarna
# mező”, a házak csak később töltik ki): a közeli zónákban (`far_buildings.near`) a talaj „beépült”
# színe – a talajréteg udvarszíne, vagy az udvarszínhez közeli állandó felszínborítás (pl. a szürke
# residential) – csak a házzal együtt jelenhet meg. A mérés a beépült cellák rácsán (far.CellGrid,
# built_grid) fut: a színezett cellában álljon közeli ház (alaprajz + scene.YARD_M), és a szín ne
# jelenjen meg többel a ház kinövése előtt, mint a telek megengedett előfutása.
# az állandó felszínborítás ennyin belül (ΔE) az udvarszínhez: beépültnek látszik
NEAR_BUILT_LIKE_DE = 15.0


@dataclass(frozen=True)
class NearGroundIssue:
    zone: str
    cell: tuple[int, int]
    shown: float  # a szín megjelenése a talajréteg kódjában (-inf: állandó felszínborítás)
    house: float | None  # a cella legkorábbi házának kinövése ugyanabban a kódban (None: nincs ház)


def near_ground_issues(plan: Plan, cfg: dict | None) -> tuple[list[NearGroundIssue], int] | None:
    """A közeli zónák színezett cellái közül azok, ahol a szín ház nélkül vagy a ház előtt
    (a telek előfutásánál korábban) jelenik meg, és a színezett cellák száma. None, ha a
    konfignak nincs közeli zónája vagy a jelenetnek talajrétege."""
    from ..geo import LocalProjection
    from ..landuse import HOUSELESS_LEAD_MAX_S, LEAD_TOL_S, YARD_RGB
    from ..scene import PLOT_LEAD_YEARS, YARD_M
    from ..timeline import grow_start_year

    fb = (cfg or {}).get("far_buildings") or {}
    if not fb.get("near") or "center" not in (cfg or {}):
        return None
    if (ground := ground_layer(plan)) is None or (grid := built_grid(plan)) is None:
        return None
    imgs = _landcover_images(plan)
    tl, clock = plan.timeline, ground.code.name == "clock"
    to_code = tl.film_seconds if clock else (lambda y: y)
    tol = HOUSELESS_LEAD_MAX_S + LEAD_TOL_S if clock else PLOT_LEAD_YEARS

    def rects():
        for b in plan.buildings:
            xs, ys = [p[0] for p in b["footprint"]], [p[1] for p in b["footprint"]]
            yield ((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2,
                   (max(xs) - min(xs)) / 2 + YARD_M, (max(ys) - min(ys)) / 2 + YARD_M,
                   to_code(grow_start_year(b)))
    houses = grid.cover(rects())
    yard = ground.yard_rgb or YARD_RGB
    yard_lab = _lab([c / 255 for c in yard])
    img, w = ground.img, ground.img.width
    ch = img.channels
    proj = LocalProjection(cfg["center"]["lat"], cfg["center"]["lon"])
    seen: set[tuple[int, int]] = set()
    out, coloured = [], 0
    for spec, zone in zip(fb["near"], far.near_zones(fb["near"], proj), strict=True):
        for cell in grid.cells_in(zone):
            if cell in seen:
                continue
            seen.add(cell)
            shown = None
            if imgs is not None:  # állandó felszínborítás a cella közepén (vízen nem)
                cx, cy = grid.centre(*cell)
                land, water, extent, _g = imgs
                wet = water is not None and (v := _extent_pixel(water, extent, cx, cy)) \
                    and v[0] > 127
                rgb = _extent_pixel(land, extent, cx, cy)
                if rgb is not None and not wet and math.dist(
                        _lab([c / 255 for c in rgb[:3]]), yard_lab) < NEAR_BUILT_LIKE_DE:
                    shown = -math.inf
            if shown is None:  # a talajréteg udvarszínű pixelei a cellában
                i0, j0 = cell[0] * grid.cell_px, cell[1] * grid.cell_px
                for j in range(max(j0, 0), min(j0 + grid.cell_px, img.height)):
                    for i in range(max(i0, 0), min(i0 + grid.cell_px, w)):
                        o = (j * w + i) * ch
                        px = img.data[o:o + ch]
                        if px[3] == 0 or tuple(px[:3]) != tuple(yard):
                            continue
                        if ground.fine is not None:
                            t = ground.code.decode_fine(px[3], ground.fine.data[
                                (j * ground.fine.width + i) * ground.fine.channels])
                        else:
                            t = ground.code.decode(px[3])
                        shown = t if shown is None else min(shown, t)
            if shown is None:
                continue
            coloured += 1
            house = houses.get(cell)
            if house is None or shown < house - tol:
                out.append(NearGroundIssue(spec.get("name", "?"), cell, shown, house))
    return out, coloured


def check_near_ground_with_house(plan: Plan, cfg: dict | None) -> list[str]:
    """A közeli zónákban a beépült talajszín a házzal együtt jelenik meg (Sydney k3 P1-3;
    near_ground_issues): a „szín ház nélkül” és a „szín a ház előtt” cellák aránya 0.
    Zónánként egy sor."""
    if (res := near_ground_issues(plan, cfg)) is None:
        return []
    issues, coloured = res
    by_zone: dict[str, list[NearGroundIssue]] = {}
    for it in issues:
        by_zone.setdefault(it.zone, []).append(it)
    out = []
    for zone, items in by_zone.items():
        bare = sum(it.house is None for it in items)
        static = sum(it.shown == -math.inf for it in items)
        early = [it for it in items if it.house is not None and it.shown != -math.inf]
        worst = max((it.house - it.shown for it in early), default=0.0)
        out.append(f"{zone}: {len(items)} cella (a {coloured} színezettből) beépültnek látszik "
                   f"a háza előtt – {bare} ház nélkül, {static} az állandó felszínborítástól "
                   f"(az udvarszínhez ΔE < {NEAR_BUILT_LIKE_DE:g}), {len(early)} a háza előtt "
                   f"(legrosszabb {worst:.1f})")
    return out


# Sydney k3 P2-5 (kritika-sydney-k3: a beépült terület és a szántó „színben elválik, világosságban
# alig”): a beépült talaj (az udvarszín) világossága (CIE L*) legalább `plan_check.
# built_lightness_min`-nel eltér a beépítetlen szárazföld minden számottevő felszínborítási
# színétől. Render előtt, a felszínborítás képéből (a konfig `ground_colors`-ával festett
# landcover.png) és az udvarszínből: a szárazföldi pixelek legalább BUILT_LIGHTNESS_SHARE részét
# adó színek számítanak (a vékony patak- vagy erdőszél nem).
BUILT_LIGHTNESS_SHARE = 0.02
BUILT_LIGHTNESS_STEP = 7  # minden ennyiedik pixel sorban és oszlopban (a 4096-os kép 1/49-e)


def built_lightness(plan: Plan) -> list[tuple[tuple[int, int, int], float, float]] | None:
    """A beépítetlen szárazföld számottevő színei: (RGB, a szárazföldi pixelek aránya, L*(udvar)
    − L*(szín)), az aránnyal csökkenő sorrendben. None felszínborítás nélkül."""
    from ..landuse import YARD_RGB

    if (imgs := _landcover_images(plan)) is None:
        return None
    land, water, _extent, _g = imgs
    yard = ((plan.meta.get("landcover") or {}).get("yard_rgb")) or YARD_RGB
    l_yard = _lab([c / 255 for c in yard])[0]
    counts: dict[tuple[int, int, int], int] = {}
    total = 0
    for j in range(0, land.height, BUILT_LIGHTNESS_STEP):
        for i in range(0, land.width, BUILT_LIGHTNESS_STEP):
            if water is not None and water.width == land.width and water.height == land.height \
                    and water.data[(j * water.width + i) * water.channels] > 127:
                continue
            o = (j * land.width + i) * land.channels
            rgb = tuple(land.data[o:o + 3])
            counts[rgb] = counts.get(rgb, 0) + 1
            total += 1
    if not total:
        return []
    rows = [(rgb, n / total, l_yard - _lab([c / 255 for c in rgb])[0])
            for rgb, n in counts.items() if n / total >= BUILT_LIGHTNESS_SHARE]
    return sorted(rows, key=lambda r: -r[1])


def check_built_lightness(plan: Plan, cfg: dict | None) -> list[str]:
    """A beépült talaj (udvar, beépült cella) és a beépítetlen szárazföld (rét, szántó, …)
    világosság-különbsége legalább `plan_check.built_lightness_min` (ΔL*, Sydney k3 P2-5)."""
    if (lo := pc_limit(cfg, "built_lightness_min")) is None:
        return []
    if (rows := built_lightness(plan)) is None:
        return ["nem mérhető: nincs felszínborítás (landcover.png)"]
    return [f"a(z) {rgb} felszínborítás (a szárazföld {share:.0%}-a) világossága az udvarétól "
            f"csak ΔL* {dl:+.1f}-re van (legalább {lo:g})"
            for rgb, share, dl in rows if abs(dl) < lo]


# Sydney k3 P3-4 (kritika-sydney-k3: „a közeli képek felső harmada erősen elmosott és sötét, a
# sarkokban erős a vignetta”): a fejezetcímek közepén (közeli kép: a kamera BUILT_CONTRAST_ALT_M
# alatt) a kép felső harmadának (1) átlagos vignetta-szorzója (post.vignette_gain a megállás
# szögével, post.spotlight_angle) legalább `plan_check.top_third_gain_min`, és (2) az elmosás
# (a mélységélesség szórási köre a felső harmad sugarainak terepi találatán, 1920 px széles képre)
# átlaga legfeljebb `plan_check.top_coc_max_px`. Vékony lencse: c = (f/N)·f·|d − s| / (d·(s − f)),
# N a Blender f-száma a megállásban (camera_plan.dof_fstop, utazás nélkül), s a célpont távolsága.
TOP_THIRD_POINTS = [(x, y) for x in (0.1, 0.3, 0.5, 0.7, 0.9) for y in (0.05, 1 / 6, 0.28)]
COC_REF_PX = 1920  # a hosszabb képoldal (a Blender 36 mm-es érzékelője erre illeszkedik)
COC_SENSOR_MM = 36.0


def coc_px(location, target, point, lens_mm: float, fstop: float) -> float:
    """A `point` szórási köre px-ben (COC_REF_PX széles képre), vékony lencsével: a fókusz a
    célpont (`target`) távolsága, és mindkét távolság az optikai tengely menti mélység (a
    nézési irányra vett vetület), ahogy a Blender is számol – a fókuszsík a nézésre merőleges,
    a célponton átmenő sík (k3 review P2-3: az euklideszi távolság a kép szélén elmosást mért a
    fókuszsíkon is)."""
    axis = [t - c for t, c in zip(target, location, strict=True)]
    s = math.hypot(*axis)
    axis = [v / s for v in axis]
    d = sum((q - c) * u for q, c, u in zip(point, location, axis, strict=True))
    if d <= 0:
        return math.inf
    d_mm, s_mm = d * 1000.0, s * 1000.0
    coc_mm = (lens_mm / fstop) * lens_mm * abs(d_mm - s_mm) / (d_mm * (s_mm - lens_mm))
    return coc_mm / COC_SENSOR_MM * COC_REF_PX


def top_third(plan: Plan, cfg: dict | None) -> list[tuple[int, str, float, float | None]]:
    """Fejezetenként (a közeli képek címének közepén): (kocka, cím, a felső harmad átlagos
    vignetta-szorzója, a felső harmad átlagos szórási köre px-ben vagy None, ha nem ér terepet)."""
    from ..blender_contract import DEFAULT_DOF_FSTOP
    from ..camera_plan import dof_fstop
    from ..post import spotlight_angle, vignette_gain
    from ..screen_motion import hit, ray

    tl, cam = plan.timeline, plan.meta["camera"]
    lens, aspect = cam["lens_mm"], _aspect(plan)
    base = cam.get("dof_fstop", DEFAULT_DOF_FSTOP)
    angle = spotlight_angle((cfg or {}).get("output"))
    gain = sum(vignette_gain(angle, x, y, aspect) for x, y in TOP_THIRD_POINTS) \
        / len(TOP_THIRD_POINTS)
    out = []
    for c in tl.captions:
        if not c.show:
            continue
        a, b = tl.caption_window(c)
        f = round((a + b) / 2)
        if (k := plan.track.get(f)) is None:
            continue
        if k.location[2] - plan.grid.sample(k.location[0], k.location[1]) >= BUILT_CONTRAST_ALT_M:
            continue
        s = math.dist(k.location, k.target)
        n = dof_fstop(base, s, 0.0)
        surf, cocs = _surface(plan, f), []
        for x, y in TOP_THIRD_POINTS:
            p = hit(*ray(k, x, y, lens_mm=lens, aspect=aspect), surf.floor, surf.top,
                    max_t=200000.0)
            if p is None:
                continue
            cocs.append(coc_px(k.location, k.target, p, lens, n))
        out.append((f, c.title, gain, sum(cocs) / len(cocs) if cocs else None))
    return out


def check_top_third(plan: Plan, cfg: dict | None) -> list[str]:
    """A közeli képek felső harmada nem esik a sötétbe és nem mosódik szét (Sydney k3 P3-4;
    top_third): a `plan_check.top_third_gain_min` és a `top_coc_max_px` határral; egyik határ
    nélkül sem mér."""
    lo, hi = pc_limit(cfg, "top_third_gain_min"), pc_limit(cfg, "top_coc_max_px")
    if lo is None and hi is None:
        return []
    out = []
    for f, title, gain, coc in top_third(plan, cfg):
        if lo is not None and gain < lo:
            out.append(f"{_clock(plan, f)} {title}: a felső harmad vignettája {gain:.2f} "
                       f"(legalább {lo:g})")
        if hi is not None and coc is not None and coc > hi:
            out.append(f"{_clock(plan, f)} {title}: a felső harmad elmosása {coc:.1f} px "
                       f"(1920 px-en; legfeljebb {hi:g})")
    return out


MIN_LIFT_GAP_M = 0.1  # az egyszerre látszó, egymást fedő földfoltok ennyire eltérő magasságon


def ground_patches(plan: Plan) -> list[tuple[str, tuple[float, float], float, float, float, float]]:
    """A földfoltok (név, középpont, sugár, emelés, első év, utolsó év) a Blenderrel azonosan
    (effects.build_settlement_ground, build_house_yards; citylapse.roman)."""
    from ..geo import centroid
    from ..roman import (
        CASTRUM_GROUND_M,
        CASTRUM_GROUND_UNTIL,
        GROUND_LIFT_M,
        VILLAGE_LANE_LIFT_M,
        YARD_PATCH_M,
        castrum_ground_since,
        house_order,
        village_lanes_of,
        village_start,
        village_yard_window,
        yard_lifts,
    )

    water = plan.meta["water_level"]
    out = []
    for i, e in enumerate(plan.timeline.effects):
        if e.kind == "castrum" and e.paths:
            out.append((f"CastrumGround{i}", centroid(e.paths[0]), CASTRUM_GROUND_M,
                        GROUND_LIFT_M, castrum_ground_since(e.year), CASTRUM_GROUND_UNTIL))
        elif e.kind == "village":
            from ..roman import village_blocks

            blocks = village_blocks(e, plan.grid.sample, water)
            centres = [centroid(b.line) for b in blocks]
            lifts = yard_lifts(centres)
            order = house_order(blocks, (e.x, e.y))
            # a fejezete előtt kezd nőni (#73; Google k15 #8), a ház összeomlásával tűnik el (#77)
            first = plan.timeline.year_at(village_start(plan.timeline, e.year))
            out += [(f"VillageYard{i}_{k}", c, YARD_PATCH_M, lifts[k], first,
                     village_yard_window(order[k], e.year + e.years)[1])
                    for k, c in enumerate(centres)]
            # k24 (#246): a földutak (effects.build_village_lanes, egy háló) a középvonaluk
            # pontjain, a földsáv ottani félszélességével (Google k24 #16: eddig egyetlen, az
            # egész hálózatot befoglaló, BLOB_MAX-szal visszaosztott kör – minden udvar „fedte”);
            # egy háló részei: a `#` előtti név közös, egymással nem mérjük (check_ground_patches)
            end = village_yard_window(0.0, e.year + e.years)[1]
            for li, lane in enumerate(village_lanes_of(e, plan.grid.sample, water)):
                out += [(f"VillageLanes{i}#{li}_{k}", p,
                         max(lane.left[k], lane.right[k]),
                         VILLAGE_LANE_LIFT_M, first, end) for k, p in enumerate(lane.line)]
    return out


def check_ground_patches(plan: Plan) -> list[str]:
    """Az egyszerre látszó, egymást fedő földfoltok nem esnek egy magasságba (azonos magasságon
    villognak – z-fighting, mint a 2026-10-26-os vízcsíkok; 9. kör: az udvarfoltok egymásba
    érnek)."""
    from ..roman import BLOB_MAX

    patches, out = ground_patches(plan), []
    for i, (n1, c1, r1, z1, a1, b1) in enumerate(patches):
        for n2, c2, r2, z2, a2, b2 in patches[i + 1:]:
            if "#" in n1 and n1.split("#")[0] == n2.split("#")[0]:
                continue  # egy háló részei (a falu földútjai)
            if math.dist(c1, c2) < (r1 + r2) * BLOB_MAX and a1 < b2 and a2 < b1 \
                    and abs(z1 - z2) < MIN_LIFT_GAP_M:
                out.append(f"{n1} és {n2} fedi egymást azonos magasságon ({z1:.2f} m)")
    return out


def check_layer_rewind_tail(plan: Plan) -> list[str]:
    """A filmidő-kódos rétegek (utak, udvarok) a visszatekerés végén nem ugranak (k15: a k14
    epilógusában 298,9 s-nál a tábor udvara egy kockán ugrott elő – az utolsó visszatekert lépés
    a film első 4,5 s-át egy kockára sűrítette): a lefutás második felében (landuse.rewind_tail,
    a töréspont után) a réteg órája kockánként legfeljebb a fade felét lép. Az első felében az
    év szerinti óra is lép (a visszatekert évek fejezetmegállói, pl. 1146), ott nincs határ."""
    from .. import landuse

    lc = plan.meta.get("landcover") or {}
    tl = plan.timeline
    if lc.get("code") != "clock" or (tail := landuse.rewind_tail(tl)) is None:
        return []
    code = landuse.layer_code_from_meta(lc)
    first = round(tail.knee)
    clocks = [(f, landuse.layer_clock(tl, f, code)) for f in range(first, tl.last_frame + 1)]
    worst = max(((abs(b - a), f) for (_, a), (f, b) in zip(clocks, clocks[1:], strict=False)),
                default=(0.0, 0))
    if worst[0] > code.fade / 2:
        return [f"a rétegek órája a visszatekerés végén a(z) {worst[1]}. kockán "
                f"{worst[0]:.1f} s-ot ugrik (legfeljebb {code.fade / 2:.1f}; landuse.layer_clock)"]
    return []
# az udvarok a házakkal együtt jönnek, azokat a check_mass_growth korlátozza: a lakótelepi és a
# 2000-es évekbeli gyors növekedésben egy lépés 5,x% (Google k14 után mérve)
GROUND_STEP_MAX = 0.08


def _hidden_columns(img, extent, inner):
    """Sor → (első, utolsó utáni) oszlop, ahol a durva útréteget a finomabb városi réteg takarja
    (terrain.grass_material: a `ground_extent` belsejében a `streets` nem látszik; Codex k14:
    a rejtett pixelek is hibát jeleztek); a sor kívül esik: None."""
    if not inner:
        return lambda j: None
    x0, y0, x1, y1 = extent
    gx0, gy0, gx1, gy1 = inner
    w, h = img.width, img.height
    a = round((gx0 - x0) / (x1 - x0) * w)
    b = round((gx1 - x0) / (x1 - x0) * w)

    def cols(j: int):
        y = y1 - (j + 0.5) / h * (y1 - y0)  # a PNG felülről lefelé
        return (a, b) if gy0 <= y <= gy1 else None
    return cols


def code_histogram(img, hidden: Callable | None = None) -> list[int]:
    """A filmidő-kódos réteg (alfa = kód) hisztogramja: kódonként a pixelek száma; `hidden(j)`
    a j. sorban kihagyandó oszlopok [tól, ig) tartománya (vagy None). A 0 üres, az 1-es kód a film
    elején már álló elem, a 2–255 megjelenés. A check_street_growth és a tools/segment_pace.py
    közös mérése (TikTok-k1 review #6), hogy a nevező (sum(hist[1:])) ne térjen el."""
    hist = [0] * 256
    alpha = img.data[3::img.channels]
    for j in range(img.height):
        row = alpha[j * img.width:(j + 1) * img.width]
        skip = hidden(j) if hidden else None
        for i, v in enumerate(row):
            if skip is None or not skip[0] <= i < skip[1]:
                hist[v] += 1
    return hist


PULSE_GAP_S = 0.5  # ennél rövidebb szünet két megjelenés között: lüktetés (nem megállás)


def layer_gaps(plan: Plan, layer: str = "city_streets") -> list[tuple[int, float]]:
    """A filmidő-kódos réteg (alapból a városi utak) megjelenésének rövid szünetei: kockánként
    beúszik-e valami (a kód a beúszás ideje alatt, mint a terep-shader rámpája), és a két
    megjelenés közti, PULSE_GAP_S-nál rövidebb szünetek (film-kocka, s). A hosszabb szünet (egy
    fejezet megállása) nem lüktetés. Nem filmidő-kódos rétegnél üres."""
    from ..landuse import layer_code_from_meta
    from ..png import decode_png

    lc = plan.meta.get("landcover") or {}
    path = plan.scene_dir / lc.get(layer, "")
    if lc.get("code") != "clock" or not lc.get(layer) or not path.exists():
        return []
    code, tl = layer_code_from_meta(lc), plan.timeline
    hist = code_histogram(decode_png(path.read_bytes()))
    fps, n = tl.fps, tl.frame_end - tl.frame_start + 1
    on = [False] * n
    for k in range(2, 256):
        if hist[k]:
            a = round(code.decode(k) * fps)
            for f in range(max(a, 0), min(a + max(round(code.fade * fps), 1), n)):
                on[f] = True
    active = [f for f in range(n) if on[f]]
    return [(tl.frame_start + a, (b - a - 1) / fps)
            for a, b in zip(active, active[1:], strict=False) if 1 < b - a <= PULSE_GAP_S * fps]


def check_layer_pulse(plan: Plan) -> list[str]:
    """TikTok-k2 (#276, kritika-tiktok-k1 P3-5: a növekedés lüktet): ha a terv saját beúszást ad a
    filmidő-kódos rétegeknek (`meta.landcover.clock_fade`, a `terrain.clock_fade_full`
    változatból), a városi utak megjelenése nem szakad meg rövid szünetekre (layer_gaps). Review
    F1: a terv adatából, nem külön konfigkulcsból; a hosszú film (alapbeúszás, 1 s az 1,25 s-os
    lépésben) szándékosan lépcsős, ott nem fut."""
    if "clock_fade" not in (plan.meta.get("landcover") or {}):
        return []
    gaps = layer_gaps(plan)
    return [f"az utak lüktetve jelennek meg: {len(gaps)} rövid szünet, az első "
            f"{_clock(plan, gaps[0][0])} ({gaps[0][1]:.2f} s; terrain.clock_fade_full)"] \
        if gaps else []


def check_street_growth(plan: Plan, cfg: dict | None = None) -> list[str]:
    """Az utak és udvarok folyamatosan épülnek ki, nem egyszerre (k14, #55; kritika-k13:
    0:37,3-kor a teljes szerb utcaháló, a városi útréteg 14%-a egy kockán ugrott be): a
    filmidő-kódos rétegekben (városi utak, udvarok, a teljes útréteg – Google k14) egy
    kódlépés alatt legfeljebb STREET_STEP_MAX-nyi jelenik meg; a teljes útrétegé a változatban
    `plan_check.street_step_max` (k29: a TikTok rövid idővonalán a vasutak – WHOLE_ROAD_KINDS,
    egyben – egy lépésben a réteg 5,2%-a, az időzítéstől függetlenül)."""
    from ..landuse import layer_code_from_meta
    from ..png import decode_png

    lc = plan.meta.get("landcover") or {}
    if lc.get("code") != "clock":
        return []
    code, out = layer_code_from_meta(lc), []
    for key, what, limit in (("city_streets", "az utak", pc_limit(cfg, "city_street_step_max")),
                             ("ground", "az udvarok és terek", GROUND_STEP_MAX),
                             ("streets", "a teljes útréteg", pc_limit(cfg, "street_step_max"))):
        if not lc.get(key) or not (path := plan.scene_dir / lc[key]).exists():
            continue
        img = decode_png(path.read_bytes())
        hidden = (_hidden_columns(img, lc["extent"], lc.get("ground_extent"))
                  if key == "streets" and lc.get("city_streets") else None)
        hist = code_histogram(img, hidden)
        total = sum(hist[1:])
        for k in range(2, 256):  # az 1-es kód: a film elején már álló elemek (nem megjelenés)
            if total and hist[k] / total > limit:
                t = code.decode(k)
                out.append(f"{int(t // 60)}:{t % 60:04.1f}: {what} {hist[k] / total:.0%}-a "
                           f"egyszerre jelenik meg (legfeljebb {limit:.0%})")
    return out


STREET_EMPTY_MAX = 0.06  # egy pillanatban a városi utcák legfeljebb ennyi része üres (#72; a k14-es
# szabállyal 9–12%, az újjal legfeljebb 3%)


def check_streets_have_houses(plan: Plan) -> list[str]:
    """Az utcák nem állnak sokáig házak nélkül (k15, #72, kritika-k14 P1-2: a HÉV-ív mentén
    1857–1888 között 15 s-ig zsákutcák és telekkeretek): a scene.json `landcover.empty_streets`
    (landuse.empty_streets, a prepare_scene számolja az útdarabokból) legrosszabb pillanatában a
    városi utcák legfeljebb STREET_EMPTY_MAX része áll ház nélkül. Filmidő-kódnál a mérés
    hiánya hiba (Google k15 #11: régi scene.json mellett csendben zöld volt)."""
    from ..landuse import STREET_EMPTY_WAIT_S

    lc = plan.meta.get("landcover") or {}
    if not (empty := lc.get("empty_streets")):
        return (["nincs landcover.empty_streets mérés – futtasd újra a prepare_scene-t"]
                if lc.get("code") == "clock" else [])
    share, t = empty
    if share > STREET_EMPTY_MAX:
        return [f"{int(t // 60)}:{t % 60:04.1f}: a látható városi utcák {share:.0%}-a "
                f"{STREET_EMPTY_WAIT_S:g} s-nál tovább ház nélkül áll (legfeljebb "
                f"{STREET_EMPTY_MAX:.0%}; landuse.empty_streets)"]
    return []


PLOT_CELL_M = 50.0  # a telek-mérés rácsa (plot_leads, landuse.RingGrid)


@dataclass(frozen=True)
class GroundLayer:
    """A talajréteg (ground.png + ground_fine.png) a terep-shaderrel azonos dekódolással
    (Fowler/Google k24 #18: a plot_leads, a check_yard_under_house és a tools/grow_measure
    ugyanazt a pixelkeresést másolta)."""

    code: object  # landuse.LayerCode
    img: object
    fine: object  # a finom kód képe, vagy None
    extent: tuple
    yard_rgb: tuple = None  # az udvar színe (meta.landcover.yard_rgb, Sydney k3); None: YARD_RGB

    def shown_at(self, point) -> float | None:
        """A talajréteg (udvar, tér, beépült cella) megjelenésének ideje a `point` helyen (a
        réteg kódjában: filmidő vagy év), vagy None, ha ott nincs semmi (vagy a képen kívül)."""
        px = _extent_pixel(self.img, self.extent, *point)
        if px is None or px[3] == 0:
            return None
        if self.fine is None or (f := _extent_pixel(self.fine, self.extent, *point)) is None:
            return self.code.decode(px[3])
        return self.code.decode_fine(px[3], f[0])

    def yard_shown(self, point) -> float | None:
        """Az udvar megjelenésének filmideje a `point` helyen (az alfakód a finom kóddal
        pontosítva, landuse.LayerCode.decode_fine); None a képen kívül, a film elején már álló
        telken (1-es kód) és a téren (nem udvarszín)."""
        from ..landuse import YARD_RGB

        px = _extent_pixel(self.img, self.extent, *point)
        if px is None or px[3] <= 1 or tuple(px[:3]) != (self.yard_rgb or YARD_RGB):
            return None
        if self.fine is None or (f := _extent_pixel(self.fine, self.extent, *point)) is None:
            return self.code.decode(px[3])
        return self.code.decode_fine(px[3], f[0])


def ground_layer(plan: Plan) -> GroundLayer | None:
    """A scene talajrétege, vagy None, ha hiányzik (a meta.landcover `ground`, `ground_extent`)."""
    from ..landuse import layer_code_from_meta
    from ..png import decode_png

    lc = plan.meta.get("landcover") or {}
    if not lc.get("ground") or not lc.get("ground_extent"):
        return None
    if not (path := plan.scene_dir / lc["ground"]).exists():
        return None
    fine = None
    if (name := lc.get("ground_fine")) and (fpath := plan.scene_dir / name).exists():
        fine = decode_png(fpath.read_bytes())
    yard = tuple(lc["yard_rgb"]) if lc.get("yard_rgb") else None
    return GroundLayer(layer_code_from_meta(lc), decode_png(path.read_bytes()), fine,
                       tuple(lc["ground_extent"]), yard)


YARD_SLACK_MIN_M = 1.0  # a telek-mérés legkisebb ráhagyása az udvar szélén (plot_leads)


def yard_slack_m(ground: "GroundLayer") -> float:
    """A telek-mérés ráhagyása az udvar (YARD_M) szélén: a talajréteg pixelének fél átlója, de
    legalább YARD_SLACK_MIN_M (a finom, ~1 m-es pixelű rétegen a régi 1 m marad)."""
    x0, y0, x1, y1 = ground.extent
    px = (x1 - x0) / ground.img.width
    py = (y1 - y0) / ground.img.height
    return max(YARD_SLACK_MIN_M, math.hypot(px, py) / 2)


def plot_leads(plan: Plan) -> list[tuple[float, float, dict]] | None:
    """k20 (#187): a házak telke (udvar, ground.png) mennyivel látszik a ház kinövése előtt, ahogy
    a terep rétege rajzolja. A ház középpontjában kiolvasott kódot (átfedésnél a korábbi udvaré,
    landuse.render_ground) azokhoz a házakhoz mérjük, amelyeknek az udvara (alaprajz + YARD_M)
    ezt a pontot fedi – a legkorábban kinövőhöz (timeline.grow_start_year, a Grow node-dal
    azonosan); a tér (kövezet, nem udvarszín) nem számít. Eredmény: (előfutás s, a telek
    megjelenésének filmideje, a ház) – csak a film elején még nem álló telkek (1-es kód: már
    áll). None, ha a ground réteg hiányzik (Fowler k21-1 #6: filmidő-kódnál ez hiba)."""
    from ..geo import centroid
    from ..landuse import RingGrid
    from ..scene import YARD_M
    from ..timeline import grow_start_year

    if (ground := ground_layer(plan)) is None:
        return None
    tl = plan.timeline
    # a pixel és a vonalvastagság ráhagyása: legalább 1 m, de a talajréteg pixelének fél átlója
    # is (a középpontban kiolvasott pixel közepe ennyire lehet a ponttól). Székesfehérvár k2
    # (#419): a 4,3 m-es pixelen a szomszéd ház 11,1–11,6 m-re érő udvara fedte a késői ház
    # középpontját, és a mérés a késői háznak tulajdonította (250 ház, a legrosszabb 90,5 s)
    yards = RingGrid([([tuple(p) for p in b["footprint"]], tl.film_seconds(grow_start_year(b)))
                      for b in plan.buildings], reach=YARD_M + yard_slack_m(ground),
                     cell=PLOT_CELL_M)
    out = []
    for b in plan.buildings:
        centre = centroid([tuple(p) for p in b["footprint"]])
        if (shown := ground.yard_shown(centre)) is None:
            continue  # a képen kívül, a film elején már álló telek (1-es kód), vagy tér
        if (first := yards.earliest(centre)) is not None:
            out.append((first - shown, shown, b))
    return out


# k8 (#498, kritika-szekesfehervar-k7 P2-1: a k7-es „sima udvarszegély” a forrásban kész volt, a
# kockán pixelre a k6-os lépcső): a jelenetbe kerülő ground_fine.png G csatornáját a terep-shader
# modelljével (bilineáris minta, formulas.COVER_EDGE közepe) mintavételezzük, és a szegély
# irányát mérjük. A pixellépcső szegélye tengelyirányú (vízszintes vagy függőleges); az udvar a ház
# alaprajzát követi. A k7-es bináris G-n a szegély 46%-a tengelyirányú, az alaprajzok éleinek 8%-a.
YARD_STAIR_TOL_DEG = 5.0  # ennyi fokon belül számít tengelyirányúnak a szegély
YARD_STAIR_MARGIN = 0.10  # a szegély tengelyirányú része legfeljebb ennyivel több az alaprajzokénál
YARD_STAIR_CELLS = 40000  # legfeljebb ennyi szegélycellát mintavételez (egyenletes lépéssel)
_SUB = (0.125, 0.375, 0.625, 0.875)  # a cellán belüli minták (4 × 4)


def yard_edge_axis_share(fine, step_cells: int = YARD_STAIR_CELLS) -> tuple[float, int]:
    """(a szegély tengelyirányú része, a mért szegélycellák száma): a ground_fine.png G-jének
    bilineáris szintvonala (a terep-shader `cover` ága: formulas.cover_edge közepe) cellánként
    4 × 4 mintán, ahol a minta a szintvonal közelében van; az irány a bilineáris gradiensből."""
    from ..formulas import COVER_EDGE

    level = (COVER_EDGE[0] + COVER_EDGE[1] / 2) * 255.0
    w, h, ch, data = fine.width, fine.height, fine.channels, fine.data
    rows = [bytes(data[j * w * ch + 1:(j + 1) * w * ch:ch]) for j in range(h)]
    cut = bytes(1 if v >= level else 0 for v in range(256))
    bits = [int.from_bytes(r.translate(cut), "big") for r in rows]
    full = int.from_bytes(b"\x01" * (w - 1) + b"\x00", "big")  # a cella (i, i+1) bal oszlopa
    cells = []
    for j in range(h - 1):
        a, b = bits[j], bits[j + 1]
        vert = a ^ b  # a cella (i, i+1) a bal és a jobb oszlopa
        diff = (((a ^ (a >> 8)) | (b ^ (b >> 8)) | vert) << 8 | vert) & full
        if diff:
            row = diff.to_bytes(w, "big")
            i = row.find(1)
            while i != -1:
                cells.append((j, i))
                i = row.find(1, i + 1)
    if not cells:
        return 0.0, 0
    stride = max(1, len(cells) // step_cells)
    tan = math.tan(math.radians(YARD_STAIR_TOL_DEG))
    axis = n = 0
    for j, i in cells[::stride]:
        r0, r1 = rows[j], rows[j + 1]
        g00, g10, g01, g11 = r0[i], r0[i + 1], r1[i], r1[i + 1]
        # a szintvonal metszéspontjai a cella 4 vízszintes és 4 függőleges mintavonalán (a
        # bilineáris mező a vonalon lineáris), az irány a gradiens ott
        points = []
        for t in _SUB:
            left, right = g00 + (g01 - g00) * t, g10 + (g11 - g10) * t  # fy = t sor
            if (left - level) * (right - level) < 0:
                points.append(((level - left) / (right - left), t))
            top, bottom = g00 + (g10 - g00) * t, g01 + (g11 - g01) * t  # fx = t oszlop
            if (top - level) * (bottom - level) < 0:
                points.append((t, (level - top) / (bottom - top)))
        for fx, fy in points:
            gx = (1 - fy) * (g10 - g00) + fy * (g11 - g01)
            gy = (1 - fx) * (g01 - g00) + fx * (g11 - g10)
            ax, ay = abs(gx), abs(gy)
            if ax == ay == 0:
                continue
            n += 1
            axis += min(ax, ay) <= tan * max(ax, ay)
    return (axis / n if n else 0.0), len(cells)


# k9 (#505, kritika-szekesfehervar-k8 P2-1: a k8-as G-mező után is lépcsős a 2012-es szegély; a
# felhős jelölt próba – probe-k9c – szerint a Closest évkód vág, a G sima): két eltérő évű elem
# határán a látszó szélt a t időben látszó elemek lefedettsége adja. A jelenetbe kerülő
# ground_steps.png + ground_fine.png lépcsőfüggvényét (formulas.cover_steps) a shader modelljével
# (négy texel bilineáris mosása, cover_edge közepe) értékeljük ki több időpontban, és a vegyes
# (több kódú) texelek szegélyének irányát mérjük, mint a yard_edge_axis_share. A lépcsők nélküli
# modell (minden texel a saját kódjával: a k8-as Closest vágás bilineáris változata) is mérve.


def cover_steps_texel(fine, steps, code, fade: float, at: int, t: float,
                      flat: bool = False) -> float:
    """Egy texel lefedettsége (0..255) a `t` időben (formulas.cover_steps, a shader
    cover_steps_present tagja). `flat`: a lépcsők nélkül (a texel teljes mezője a saját
    kódjával)."""
    from ..formulas import NUM, cover_steps

    f, q = fine.data, steps.data
    p = at * 4
    early, own, late = texel_step_times(fine, steps, code, at)
    if flat:
        return f[p + 1] * (1.0 if t >= own + fade else max(0.0, (t - own) / fade))
    return cover_steps(NUM, t, early, q[p + 1], own, q[p + 3], late, f[p + 1], fade)


def texel_step_times(fine, steps, code, at: int) -> tuple[float, float, float]:
    """Egy texel lépcsőinek ideje (korai, saját, késői), ahogy a shader cover_steps_present-je
    számolja: a saját a finom idő, a korai és a késői a kódjuk ideje + a ground_fine alfájában
    tárolt finom részük (k11 #518, formulas.step_fracs), a saját kódú lépcső a saját finom idő
    (formulas.own_code_time)."""
    from ..formulas import NUM, own_code_time, step_fracs

    f, q = fine.data, steps.data
    p = at * 4
    own = code.decode_fine(f[p + 2], f[p])
    coarse = code.decode(f[p + 2])
    fe, fl = step_fracs(NUM, f[p + 3] / 255.0)
    return (own_code_time(NUM, code.decode(q[p]), coarse, own, code.step, fe), own,
            own_code_time(NUM, code.decode(q[p + 2]), coarse, own, code.step, fl))


def yard_cut_axis_share(fine, steps, code, fade: float, flat: bool = False,
                        step_cells: int = YARD_STAIR_CELLS,
                        phases: tuple[float, ...] = ()) -> tuple[float, int]:
    """(a vegyes texelek szegélyének tengelyirányú része, a mért cellák száma) YARD_CUT_TIMES
    időpontban: a cellák, ahol a négy sarok lefedettsége (cover_steps_texel) átlépi a cover_edge
    közepét, és legalább egy sarok vegyes (a steps R-je ≠ B-je)."""
    from ..formulas import COVER_EDGE

    nonzero = bytes([0] + [1] * 255)
    level = (COVER_EDGE[0] + COVER_EDGE[1] / 2) * 255.0
    w, h, q = steps.width, steps.height, steps.data
    mixed = []
    for j in range(h - 1):
        r = bytes(q[j * w * 4:(j + 1) * w * 4:4])
        b = bytes(q[j * w * 4 + 2:(j + 1) * w * 4:4])
        diff = (int.from_bytes(r, "big") ^ int.from_bytes(b, "big")).to_bytes(w, "big")
        diff = diff.translate(nonzero)
        i = diff.find(1)
        while i != -1 and i < w - 1:
            mixed.append((j, i))
            i = diff.find(1, i + 1)
    if not mixed:
        return 0.0, 0
    # k10 (#514, Codex k9 P2, surface_checks.py:922): nem 8 globális időpont (a rövid helyi
    # átmenetet átugorhatta), hanem cellánként a sarkai minden lépcsője (korai, saját finom,
    # késői idő; formulas.own_code_time) után, amikor egyik sarok sem úszik éppen be (a
    # lépcsők közti álló állapotok)
    stride = max(1, len(mixed) * 3 // step_cells)
    tan = math.tan(math.radians(YARD_STAIR_TOL_DEG))
    axis = n = cells = 0
    for j, i in mixed[::stride]:
        corners = [(y * w + x) for y, x in ((j, i), (j, i + 1), (j + 1, i), (j + 1, i + 1))]
        steps_at = {round(v, 4) for at in corners
                    for v in texel_step_times(fine, steps, code, at)}
        # k11 (#518, Codex k10 P2, surface_checks.py:945): az áttűnések belseje is (`phases`: a
        # beúszás ennyiedrészénél minden lépcső után), nem csak az álló állapotok
        times = []
        for u0 in sorted(steps_at):
            settled = u0 + fade + 0.01
            if not any(u0 < u < settled for u in steps_at):
                times.append(settled)
            times += [u0 + fade * p for p in phases]
        for t in times:
            g00, g10, g01, g11 = (cover_steps_texel(fine, steps, code, fade, at, t, flat)
                                  for at in corners)
            if min(g00, g10, g01, g11) >= level or max(g00, g10, g01, g11) < level:
                continue
            cells += 1
            a, m = _cell_axis(g00, g10, g01, g11, level, tan)
            axis, n = axis + a, n + m
    return (axis / n if n else 0.0), cells


def _cell_axis(g00, g10, g01, g11, level: float, tan: float) -> tuple[int, int]:
    """Egy cella bilineáris mezőjének `level` szintvonala a 4 vízszintes és 4 függőleges
    mintavonalon (_SUB): (tengelyirányú metszéspontok, összes metszéspont), az irány a
    gradiensből (YARD_STAIR_TOL_DEG)."""
    points = []
    for t in _SUB:
        left, right = g00 + (g01 - g00) * t, g10 + (g11 - g10) * t  # fy = t sor
        if (left - level) * (right - level) < 0:
            points.append(((level - left) / (right - left), t))
        top, bottom = g00 + (g10 - g00) * t, g01 + (g11 - g01) * t  # fx = t oszlop
        if (top - level) * (bottom - level) < 0:
            points.append((t, (level - top) / (bottom - top)))
    axis = n = 0
    for fx, fy in points:
        gx = (1 - fy) * (g10 - g00) + fy * (g11 - g01)
        gy = (1 - fx) * (g01 - g00) + fx * (g11 - g10)
        ax, ay = abs(gx), abs(gy)
        if ax == ay == 0:
            continue
        n += 1
        axis += min(ax, ay) <= tan * max(ax, ay)
    return axis, n


def footprint_axis_share(buildings: list[dict]) -> float:
    """Az alaprajzok éleinek tengelyirányú része (hosszal súlyozva, YARD_STAIR_TOL_DEG)."""
    tot = axis = 0.0
    for b in buildings:
        ring = b["footprint"]
        for (x0, y0), (x1, y1) in zip(ring, ring[1:] + ring[:1], strict=True):
            length = math.hypot(x1 - x0, y1 - y0)
            a = math.degrees(math.atan2(y1 - y0, x1 - x0)) % 90.0
            tot += length
            axis += length * (a <= YARD_STAIR_TOL_DEG or a >= 90.0 - YARD_STAIR_TOL_DEG)
    return axis / tot if tot else 0.0


def check_yard_edge_steps(plan: Plan) -> list[str]:
    """k8 (#498): az udvarszegély nem pixellépcső. A jelenetbe kerülő ground_fine.png G-je
    (a build_scene ezt csomagolja a .blend-be, a terep-shader `cover` ága ezt mintázza) a
    shader modelljével mintázva (yard_edge_axis_share) legfeljebb YARD_STAIR_MARGIN-nel
    tengelyirányúbb, mint a házak alaprajza. Csak a lefedettség-ágat kérő jeleneten
    (`meta.landcover.ground_cover`); hiányzó kép mellett hiba."""
    from ..png import decode_png

    lc = plan.meta.get("landcover") or {}
    if not lc.get("ground_cover"):
        return []
    if not lc.get("ground_fine") or not (path := plan.scene_dir / lc["ground_fine"]).exists():
        return ["a jelenet a lefedettség-ágat kéri (landcover.ground_cover), de nincs "
                "ground_fine.png – futtasd újra a prepare_scene-t"]
    share, cells = yard_edge_axis_share(decode_png(path.read_bytes()))
    ref = footprint_axis_share(plan.data.get("buildings") or [])
    record("yard_edge_steps", share=round(share, 4), footprints=round(ref, 4), cells=cells,
           limit=round(ref + YARD_STAIR_MARGIN, 4))
    if share > ref + YARD_STAIR_MARGIN:
        return [f"az udvarszegély {share:.0%}-a tengelyirányú (az alaprajzoké {ref:.0%}, "
                f"legfeljebb +{YARD_STAIR_MARGIN:.0%}): pixellépcső; a ground_fine.png G-je az "
                "elmosott lefedettség legyen (landuse.soften_ground_edges, cover_field), ne "
                "bináris maszk"]
    return []


# a vegyes szegély tengelyirányú része legfeljebb ennyivel az alaprajzoké fölött
YARD_CUT_MARGIN = 0.04
YARD_CUT_PHASES = (0.25, 0.5, 0.75)  # k11 (#518): a beúszás ezen részeinél is mérve


def steps_source_mismatch(ground, fine, steps) -> tuple[int, int]:
    """k10 (#514, Codex k9 P2, surface_checks.py:922: az egyforma R/B lépcsőkép nulla vegyes
    cellával átment): a ground_steps.png R/B-je a forrásidőzítéssel összevetve – a talajkép alfája
    (a lefedett pixelek saját kódja, a soften_ground_edges nem írja) mosóablakának legkorábbi és
    legkésőbbi kódja a lefedett mezőn (a ground_fine G-je nem 0). (eltérő texelek, vegyes
    texelek a forrás szerint)."""
    from ..landuse import _blur_kernel, _lanes, _window_max

    w, h = ground.width, ground.height
    half = len(_blur_kernel()) // 2
    codes = [bytes(ground.data[j * w * 4 + 3:(j + 1) * w * 4:4]) for j in range(h)]
    inv = bytes([0] + [256 - c for c in range(1, 256)])
    hi = _window_max([_lanes(r, w) for r in codes], w, half)
    lo = _window_max([_lanes(r.translate(inv), w) for r in codes], w, half)
    bad = mixed = 0
    f, q = fine.data, steps.data
    for j in range(h):
        hj, lj = hi[j], lo[j]
        for i in range(w):
            if not hj[i] or hj[i] == 256 - lj[i]:
                continue
            p = (j * w + i) * 4
            if not f[p + 1]:
                continue
            mixed += 1
            bad += (q[p], q[p + 2]) != (256 - lj[i], hj[i])
    return bad, mixed


STEP_FRAC_SAMPLES = 20000  # ennyi vegyes texel finom lépcsőidejét vetjük össze a forrással


def step_fracs_mismatch(ground, fine, steps, samples: int = STEP_FRAC_SAMPLES) -> tuple[int, int]:
    """k11 (#518): a ground_fine.png alfája (a korai és a késői lépcső finom ideje,
    formulas.step_fracs) a forrással összevetve: a vegyes texelek (steps R ≠ B, lefedett mező)
    egyenletes mintáján a mosóablak R-kódú elemeinek legkisebb és a B-kódúak legnagyobb finom
    kódja (a ground_fine R-je a talajkép lefedett pixelein). (eltérő, mért texelek)."""
    from ..formulas import STEP_FRAC_LEVELS, step_frac_level
    from ..landuse import _blur_kernel

    w, h = ground.width, ground.height
    half = len(_blur_kernel()) // 2
    g, f, q = ground.data, fine.data, steps.data
    mixed = [p for p in range(0, w * h * 4, 4) if q[p] != q[p + 2] and f[p + 1]]
    bad = n = 0
    for p in mixed[::max(1, len(mixed) // samples)]:
        j, i = divmod(p // 4, w)
        fa, fb = 255, 0
        for y in range(max(0, j - half), min(h, j + half + 1)):
            for x in range(max(0, i - half), min(w, i + half + 1)):
                o = (y * w + x) * 4
                if g[o + 3] == q[p]:
                    fa = min(fa, f[o])
                if g[o + 3] == q[p + 2]:
                    fb = max(fb, f[o])
        n += 1
        bad += f[p + 3] != step_frac_level(fa) * STEP_FRAC_LEVELS + step_frac_level(fb)
    return bad, n


def check_yard_cut_steps(plan: Plan) -> list[str]:
    """k9 (#505): két eltérő évű udvar (beépült cella) határán sem pixellépcső a szegély. A
    lefedettség-ágat kérő jelenet (`meta.landcover.ground_cover`) a ground_steps.png-t is
    csomagolja (landuse.cover_steps_layer; nélküle a shader a Closest évkód texelhatárán vág –
    a k8-as lépcső), és a vegyes texelek szegélye (yard_cut_axis_share) legfeljebb
    YARD_CUT_MARGIN-nel tengelyirányúbb, mint az alaprajzoké. A lépcsők nélküli modell értéke
    (`flat`) a mérésben."""
    from ..landuse import layer_code_from_meta
    from ..png import decode_png

    lc = plan.meta.get("landcover") or {}
    if not lc.get("ground_cover") or lc.get("code") != "clock":
        return []
    names = [lc.get("ground_fine"), lc.get("ground_steps")]
    if not all(n and (plan.scene_dir / n).exists() for n in names):
        return ["a jelenet a lefedettség-ágat kéri (landcover.ground_cover), de nincs "
                "ground_steps.png: a terep-shader a Closest évkód texelhatárán vágja az eltérő évű "
                "udvarok határát (pixellépcső) – futtasd újra a prepare_scene-t "
                "(landuse.cover_steps_layer)"]
    fine, steps = (decode_png((plan.scene_dir / n).read_bytes()) for n in names)
    code, fade = layer_code_from_meta(lc), float(lc.get("ground_fade") or 0.25)
    ground = decode_png((plan.scene_dir / lc["ground"]).read_bytes()) if lc.get("ground") else None
    same = ground is not None and ground.width == steps.width
    bad, want = steps_source_mismatch(ground, fine, steps) if same else (0, -1)
    bad_frac, sampled = step_fracs_mismatch(ground, fine, steps) if same else (0, 0)
    # k11 (#518, Codex k10 P2, surface_checks.py:945): az áttűnések belseje is mintázva
    share, cells = yard_cut_axis_share(fine, steps, code, fade, phases=YARD_CUT_PHASES)
    flat, _cells = yard_cut_axis_share(fine, steps, code, fade, flat=True)
    ref = footprint_axis_share(plan.data.get("buildings") or [])
    record("yard_cut_steps", share=round(share, 4), flat=round(flat, 4), cells=cells,
           footprints=round(ref, 4), limit=round(ref + YARD_CUT_MARGIN, 4), source_mixed=want,
           mismatch=bad, frac_mismatch=bad_frac, frac_sampled=sampled,
           phases=list(YARD_CUT_PHASES))
    if want < 0:
        return ["a ground_steps.png nem vethető össze a forrásidőzítéssel (a talajkép hiányzik, "
                "vagy más méretű) – futtasd újra a prepare_scene-t"]
    if bad:
        return [f"a ground_steps.png {bad} texele (a forrás szerint {want} vegyes) nem a mosóablak "
                "legkorábbi és legkésőbbi kódját hordozza: a lépcsőkép elavult vagy hibás – "
                "futtasd újra a prepare_scene-t (landuse.cover_steps_layer)"]
    if bad_frac:
        return [f"a ground_fine.png alfája {bad_frac} vegyes texelen (a {sampled} mértből) nem a "
                "korai és a késői lépcső elemének finom idejét hordozza (formulas.step_fracs): a "
                "szomszéd texelek az elemet más időben úsztatnák be – futtasd újra a "
                "prepare_scene-t (landuse.cover_steps_layer)"]
    if share > ref + YARD_CUT_MARGIN:
        return [f"az eltérő évű udvarok határán a szegély {share:.0%}-a tengelyirányú (az "
                f"alaprajzoké {ref:.0%}, legfeljebb +{YARD_CUT_MARGIN:.0%}): pixellépcső; a "
                "ground_steps.png a mosóablak kódjaival számolt lefedettség legyen "
                "(landuse.cover_steps_layer), ne a texel saját kódja"]
    return []


# k10 (#513, kritika-szekesfehervar-k9 P2-3: „lépcsős utcasávok”, 2012): az útréteg szegélye a
# shader modelljével (a lefedettség lineáris mintájának formulas.STREET_EDGE-szintvonala). Ahol a
# környék (STREET_TENSOR_PX sugarú ablak szerkezeti tenzora) szerint az út ferde (legalább
# 2 · YARD_STAIR_TOL_DEG-re a tengelytől), a szintvonal helyi iránya legfeljebb
# STREET_STAIR_MAX részben tengelyirányú. A Closest alfa (k9) bináris lépcsője ugyanígy mérve
# bukik (`binary`).
STREET_STAIR_MAX = 0.15
STREET_TENSOR_PX = 3
STREET_STAIR_CELLS = 40000


def street_stair_share(field: list[bytes], w: int, h: int, level: float,
                       cells_max: int = STREET_STAIR_CELLS) -> tuple[float, int]:
    """(a ferde utak szegélyének tengelyirányú része, a mért cellák száma) a soronkénti 0..255-ös
    `field`-en (a lefedettség) a `level` szintvonalán, bilineárisan (_cell_axis)."""
    from ..landuse import _ones

    th = bytes(1 if v >= level else 0 for v in range(256))
    rows = [int.from_bytes(r.translate(th), "big") for r in field]
    cand = []
    for j in range(h - 1):
        a, b = rows[j], rows[j + 1]
        edge = (a ^ b) | (a ^ (a >> 8)) | (b ^ (b >> 8))
        if edge:
            cand += [(j, i - 1) for i in _ones(edge.to_bytes(w, "big")) if i >= 1]
    if not cand:
        return 0.0, 0
    tan = math.tan(math.radians(YARD_STAIR_TOL_DEG))
    axis = n = cells = 0
    for j, i in cand[::max(1, len(cand) // cells_max)]:
        if not _oblique(field, j, i, w, h):
            continue  # tengelyirányú út (vagy a kép széle): a lépcső itt nem mérhető
        g00, g10 = field[j][i], field[j][i + 1]
        g01, g11 = field[j + 1][i], field[j + 1][i + 1]
        if min(g00, g10, g01, g11) >= level or max(g00, g10, g01, g11) < level:
            continue
        cells += 1
        a, m = _cell_axis(g00, g10, g01, g11, level, tan)
        axis, n = axis + a, n + m
    return (axis / n if n else 0.0), cells


def _oblique(field: list[bytes], j: int, i: int, w: int, h: int) -> bool:
    """A (j, i) cella környéke (STREET_TENSOR_PX sugarú ablak szerkezeti tenzora) szerint az út
    ferde: legalább 2 · YARD_STAIR_TOL_DEG-re a tengelytől (a kép szélén False)."""
    r = STREET_TENSOR_PX
    if not (r < j < h - r - 2 and r < i < w - r - 2):
        return False
    sxx = syy = sxy = 0
    for y in range(j - r, j + r + 2):
        row, up, dn = field[y], field[y - 1], field[y + 1]
        for x in range(i - r, i + r + 2):
            gx, gy = row[x + 1] - row[x - 1], dn[x] - up[x]
            sxx, syy, sxy = sxx + gx * gx, syy + gy * gy, sxy + gx * gy
    theta = math.degrees(0.5 * math.atan2(2 * sxy, sxx - syy)) % 90.0
    return min(theta, 90.0 - theta) >= 2 * YARD_STAIR_TOL_DEG


# k11 (#518, Codex k10 P2, surface_checks.py:1177: a k10-es mérés csak a lefedettség R-jét nézte,
# az alfa-dátummaszkot nem, és az üres kép nulla cellával átment): a shader teljes időfüggő
# tényezője (terrain.year_layer street_cover-ága) = S · street_edge(R), ahol R a lefedettség
# lineáris mintája, S a négy szomszéd texel látszásának (formulas.street_shown: a kód beúszása, a
# kód nélküli texel 0) bilineáris mosása. A k10-es shader a látszást a Closest kódból vette: két
# eltérő idejű út határán a beúszás alatt a szegély a texelhatáron ugrott (a Szfv streets
# rétegén a teljes tényező szegélyének 17%-a tengelyirányú, a határ 15%). Mintázott idők
# cellánként: a sarkai minden kódjára a beúszás közepe és vége.
STREET_FACTOR_LEVEL = 0.5


def street_cell_axis(g: tuple[float, float, float, float], s: tuple[float, float, float, float],
                     tan: float, closest: bool = False) -> tuple[int, int]:
    """Egy cella (sarkai g00, g10, g01, g11: a lefedettség 0..255; `s` ugyanígy a látszás 0..1)
    teljes tényezőjének (S · street_edge(R)) STREET_FACTOR_LEVEL-szintvonala a _SUB
    mintavonalakon: (tengelyirányú metszéspontok, összes), az irány a tényező gradienséből.
    `closest`: a k10-es shader (S negyedenként a legközelebbi sarok látszása; a negyedhatáron
    átlépő ugrás tengelyirányú metszéspont) – a mérésben összevetésül."""
    from ..formulas import STREET_EDGE

    g00, g10, g01, g11 = g
    s00, s10, s01, s11 = s
    lo, width = STREET_EDGE[0] * 255.0, STREET_EDGE[1] * 255.0
    level = STREET_FACTOR_LEVEL

    def edge(r: float) -> float:
        return min(max((r - lo) / width, 0.0), 1.0)

    def bil(c00, c10, c01, c11, fx, fy):
        return (c00 + (c10 - c00) * fx) * (1 - fy) + (c01 + (c11 - c01) * fx) * fy

    def grad(c00, c10, c01, c11, fx, fy):
        return ((1 - fy) * (c10 - c00) + fy * (c11 - c01),
                (1 - fx) * (c01 - c00) + fx * (c11 - c10))

    def shown(fx, fy):
        if closest:
            return s[(2 if fy >= 0.5 else 0) + (1 if fx >= 0.5 else 0)]
        return bil(s00, s10, s01, s11, fx, fy)

    axis = n = 0
    for t in _SUB:
        for horizontal in (True, False):
            def at(u, t=t, horizontal=horizontal):
                return (u, t) if horizontal else (t, u)

            # a mintavonal darabjai: a lefedettség sávhatárai (lo, lo + width) és a Closest
            # negyedhatára mentén a tényező darabonként másodfokú – a gyökei a metszéspontok
            ra = bil(g00, g10, g01, g11, *at(0.0))
            rb = bil(g00, g10, g01, g11, *at(1.0))
            cuts = {0.0, 1.0} | ({0.5} if closest else set())
            for r_cut in (lo, lo + width):
                if (ra - r_cut) * (rb - r_cut) < 0:
                    cuts.add((r_cut - ra) / (rb - ra))
            cuts = sorted(cuts)
            for u0, u1 in zip(cuts, cuts[1:], strict=False):
                um = (u0 + u1) / 2
                if closest:  # a darabon állandó látszás
                    sa = sb = shown(*at(um))
                else:
                    sa, sb = shown(*at(0.0)), shown(*at(1.0))
                s0, s1 = sa, sb - sa  # S(u) = s0 + s1·u
                r0, r1 = ra, rb - ra
                if lo < r0 + r1 * um < lo + width:  # E(u) = e0 + e1·u
                    e0, e1 = (r0 - lo) / width, r1 / width
                else:
                    e0, e1 = edge(r0 + r1 * um), 0.0
                qa, qb, qc = s1 * e1, s0 * e1 + s1 * e0, s0 * e0 - level
                if abs(qa) > 1e-12:
                    disc = qb * qb - 4 * qa * qc
                    roots = [] if disc < 0 else [(-qb + sg * math.sqrt(disc)) / (2 * qa)
                                                 for sg in (-1, 1)]
                elif abs(qb) > 1e-12:
                    roots = [-qc / qb]
                else:
                    roots = []
                for u in roots:
                    if not u0 < u < u1:
                        continue
                    fx, fy = at(u)
                    r = bil(g00, g10, g01, g11, fx, fy)
                    de = 1.0 / width if lo < r < lo + width else 0.0
                    sv = shown(fx, fy)
                    grx, gry = grad(g00, g10, g01, g11, fx, fy)
                    gx, gy = sv * de * grx, sv * de * gry
                    if not closest:
                        ssx, ssy = grad(s00, s10, s01, s11, fx, fy)
                        gx, gy = gx + edge(r) * ssx, gy + edge(r) * ssy
                    ax, ay = abs(gx), abs(gy)
                    if ax or ay:
                        n += 1
                        axis += min(ax, ay) <= tan * max(ax, ay)
            if closest:  # az ugrás a negyedhatáron (a kódhatár): tengelyirányú szegély
                r = bil(g00, g10, g01, g11, *at(0.5))
                fa, fb = shown(*at(0.49)) * edge(r), shown(*at(0.51)) * edge(r)
                if (fa - level) * (fb - level) < 0:
                    n += 1
                    axis += 1
    return axis, n


def street_factor_share(img, code, fade: float, closest: bool = False,
                        cells_max: int = STREET_STAIR_CELLS) -> tuple[float, int]:
    """(a ferde utak látszó szegélyének tengelyirányú része, a mért cella-időpontok száma) a
    lefedettségképen (R: lefedettség, A: kód), a shader teljes időfüggő tényezőjével
    (street_cell_axis; `closest`: a k10-es Closest látszás), cellánként a sarkok kódjainak
    beúszása közepén és végén."""
    from ..formulas import NUM, STREET_EDGE, street_shown
    from ..landuse import _ones

    w, h, c = img.width, img.height, img.channels
    d = img.data
    field = [bytes(d[j * w * c:(j + 1) * w * c:c]) for j in range(h)]
    codes = [bytes(d[j * w * c + 3:(j + 1) * w * c:c]) for j in range(h)]
    lo = STREET_EDGE[0] * 255.0
    hi = (STREET_EDGE[0] + STREET_EDGE[1]) * 255.0
    th_lo = bytes(1 if v > lo else 0 for v in range(256))
    th_hi = bytes(1 if v >= hi else 0 for v in range(256))
    nz = bytes([0] + [1] * 255)
    rows_lo = [int.from_bytes(r.translate(th_lo), "big") for r in field]
    rows_hi = [int.from_bytes(r.translate(th_hi), "big") for r in field]
    cand = []
    for j in range(h - 1):
        e = 0
        for rows in (rows_lo, rows_hi):
            a, b = rows[j], rows[j + 1]
            e |= (a ^ b) | (a ^ (a >> 8)) | (b ^ (b >> 8))
        ca, cb = int.from_bytes(codes[j], "big"), int.from_bytes(codes[j + 1], "big")
        diff = ((ca ^ cb) | (ca ^ (ca >> 8)) | (cb ^ (cb >> 8))).to_bytes(w, "big").translate(nz)
        e |= int.from_bytes(diff, "big") & (rows_lo[j] | rows_lo[j + 1]
                                              | rows_lo[j] >> 8 | rows_lo[j + 1] >> 8)
        if e:
            cand += [(j, i - 1) for i in _ones(e.to_bytes(w, "big")) if i >= 1]
    if not cand:
        return 0.0, 0
    tan = math.tan(math.radians(YARD_STAIR_TOL_DEG))
    axis = n = cells = 0
    for j, i in cand[::max(1, len(cand) // cells_max)]:
        if not _oblique(field, j, i, w, h):
            continue
        g = (field[j][i], field[j][i + 1], field[j + 1][i], field[j + 1][i + 1])
        if max(g) <= lo:
            continue
        ks = (codes[j][i], codes[j][i + 1], codes[j + 1][i], codes[j + 1][i + 1])
        own = [code.decode(k) for k in ks]
        for tau in sorted({v for v, k in zip(own, ks, strict=True) if k}):
            for t in (tau + fade / 2, tau + fade + 0.01):  # a beúszás közepe és vége
                s = tuple(street_shown(NUM, t, v, k / 255.0, fade)
                          for v, k in zip(own, ks, strict=True))
                a, m = street_cell_axis(g, s, tan, closest)
                if m:
                    cells += 1
                    axis, n = axis + a, n + m
    return (axis / n if n else 0.0), cells


# k11 (#520, kritika-szekesfehervar-k10 P3-3: 5713–5904-en a 20–220 × 110–250-es mezőben a világos
# vonalpixelek 1,4–2,2-szerese a k9-nek): a shader Σ street_edge(R) / Σ R aránya – mennyivel
# erősebben rajzolja az utat a valódi (élsimított) lefedettségénél. A k10-es 0,25-ös küszöb 1,20.
STREET_STRENGTH_MAX = 1.05


def street_strength(cover, source_px: int | None = None) -> float:
    """A lefedettségkép (R) utainak shaderbeli látszása (formulas.STREET_EDGE) a valódi
    lefedettséghez képest (1 = valódi szélesség; üres képen 1). Szfv k12 (#529, Codex k11
    surface_checks.py:1376: `STREET_EDGE` = (0, 1) mellett a kép önmagához mérve mindig 1 volt, a
    kiszélesedett lefedettség átment): a mérce a forrás útrétegének független rasztere
    (`source_px`: a `streets.png` alfa > 0 pixeleinek száma; Szfv: a lefedettség összege ennek
    0,98–0,99-e); nélküle a lefedettség összege."""
    from ..formulas import STREET_EDGE

    lo, width = STREET_EDGE[0] * 255.0, STREET_EDGE[1] * 255.0
    hist = Counter(bytes(cover.data[0::cover.channels]))
    real = source_px or sum(v * n for v, n in hist.items()) / 255.0
    shown = sum(min(max((v - lo) / width, 0.0), 1.0) * n for v, n in hist.items())
    return shown / real if real else 1.0


STREET_COVER_MIN = 0.95  # Codex k12 (P2): a forrás útpixeleinek legalább ekkora része látszik
# Szfv k14 (#537, Codex k13 P2, surface_checks.py:1397: `STREET_EDGE[0]` = 0 mellett az egyenletesen
# gyengített lefedettség – mindenhol R = 1 – a STREET_COVER_MIN-t 100%-kal teljesítette, pedig az
# utak szinte eltűntek): a látszás erőssége (street_strength, a forrás útpixeleihez mérve) alulról
# is korlátos. A Szfv két útrétege 0,98–0,99 (a forrás alfa > 0 pixelei közt az élsimított szél
# része 1-nél kisebb); a fele erősségű kép 0,49
STREET_STRENGTH_MIN = 0.9


def street_cover_share(cover, streets) -> float:
    """A forrás útpixeleinek (a `streets` alfa > 0) az a része, ahol a lefedettségkép (R) a
    látszás alsó szintje (formulas.STREET_EDGE) fölött van; útpixel nélkül 1. Codex k12 (P2,
    surface_checks.py:1472): az üres-kép őr csak a teljesen üres képet fogta, a részben törölt
    (elavult) lefedettségkép átment."""
    from ..formulas import STREET_EDGE

    lo = STREET_EDGE[0] * 255.0
    c, sc = cover.channels, streets.channels
    s, r = streets.data[3::sc], cover.data[0::c]
    own = shown = 0
    for x, y in zip(s, r, strict=True):
        if x:
            own += 1
            shown += y > lo
    return shown / own if own else 1.0


def street_cover_source(cover, streets) -> tuple[int, int, int]:
    """(a forrás útpixelei, ahol a lefedettségkép kódja más, a látszó lefedettség kód nélkül, a
    forrás útpixelei): a lefedettségkép (render_street_cover) a forrás útrétegével
    (render_streets, a `streets.png`/`city_streets.png` alfája) összevetve – a vonal saját
    pixelein a kódja azonos (k11, #518/1), és ahol a lefedettség a látszás alsó szintje fölött
    van, ott kód is van (a 0 kód a shaderben a film eleje: korai megjelenés)."""
    from ..formulas import STREET_EDGE

    lo = STREET_EDGE[0] * 255.0
    c, sc = cover.channels, streets.channels
    a, r, s = cover.data[3::c], cover.data[0::c], streets.data[3::sc]
    bad = sum(1 for x, y in zip(s, a, strict=True) if x and x != y)
    missing = sum(1 for x, y in zip(r, a, strict=True) if x > lo and not y)
    return bad, missing, sum(1 for x in s if x)


def check_street_steps(plan: Plan) -> list[str]:
    """k10 (#513): az útsáv széle nem pixellépcső. A lefedettség-ágat kérő jelenet
    (`meta.landcover.ground_cover`) mindkét útrétegéhez élsimított lefedettségkép tartozik
    (`streets_cover`, `city_streets_cover`: landuse.render_street_cover; nélküle a shader a
    Closest alfa > 0 lépcsőjén vág, a k9-es lépcső), és a ferde utak szegélyének tengelyirányú
    része (street_stair_share) legfeljebb STREET_STAIR_MAX; a bináris alfa értéke a mérésben.

    k11 (#518, Codex k10 P2): a kép kódja a forrás útrétegéé (street_cover_source: a vonal saját
    pixelein azonos, a látszó lefedettségnek van kódja), a kép nem üres (Szfv k12: a nulla
    ferde szegélycella nem hiba), és
    a shader teljes időfüggő tényezőjének (street_factor_share: a négy texel bilineárisan mosott
    látszása · street_edge) szegélye a beúszások alatt is legfeljebb STREET_STAIR_MAX
    tengelyirányú."""
    from ..formulas import STREET_EDGE
    from ..landuse import layer_code_from_meta
    from ..png import decode_png

    lc = plan.meta.get("landcover") or {}
    if not lc.get("ground_cover"):
        return []
    out = []
    code = layer_code_from_meta(lc)
    fade = code.fade
    level = (STREET_EDGE[0] + STREET_EDGE[1] / 2) * 255.0  # a látszás 0,5-ös szintje
    for layer, key in (("streets", "streets_cover"), ("city_streets", "city_streets_cover")):
        if not lc.get(layer):
            continue
        if not lc.get(key) or not (path := plan.scene_dir / lc[key]).exists():
            out.append(f"a jelenet a lefedettség-ágat kéri (landcover.ground_cover), de a {layer} "
                       f"rétegnek nincs {key} képe: a terep-shader a Closest alfa > 0 lépcsőjén "
                       "vágja az utcasávot – futtasd újra a prepare_scene-t "
                       "(landuse.render_street_cover)")
            continue
        img = decode_png(path.read_bytes())
        w, h, c = img.width, img.height, img.channels
        field = [bytes(img.data[j * w * c:(j + 1) * w * c:c]) for j in range(h)]
        share, cells = street_stair_share(field, w, h, level)
        src = decode_png((plan.scene_dir / lc[layer]).read_bytes())
        sc = src.channels
        binary = [bytes(src.data[j * w * sc + 3:(j + 1) * w * sc:sc]).translate(
            bytes([0] + [255] * 255)) for j in range(src.height)]
        flat, _cells = street_stair_share(binary, src.width, src.height, 127.5)
        # k11 (#518): a forrással összevetve és a teljes időfüggő tényezővel
        if (src.width, src.height) != (w, h):
            out.append(f"a {key} ({w}×{h}) nem a {layer} rácsán van ({src.width}×{src.height})"
                       " – futtasd újra a prepare_scene-t")
            continue
        bad, missing, own = street_cover_source(img, src)
        f_share, f_cells = street_factor_share(img, code, fade)
        f_closest, _cells = street_factor_share(img, code, fade, closest=True)
        strength = street_strength(img, own)
        record("street_steps", layer=layer, share=round(share, 4), cells=cells,
               binary=round(flat, 4), limit=STREET_STAIR_MAX, factor=round(f_share, 4),
               factor_cells=f_cells, factor_closest=round(f_closest, 4), source_px=own,
               source_mismatch=bad, missing_code=missing, strength=round(strength, 4),
               strength_limit=STREET_STRENGTH_MAX, strength_min=STREET_STRENGTH_MIN)
        if strength > STREET_STRENGTH_MAX:
            out.append(f"a {layer} útjai a valódi lefedettségüknél {strength:.2f}-szer erősebben "
                       f"látszanak (legfeljebb {STREET_STRENGTH_MAX:g}): a távoli képen sűrű, "
                       "világos úthálózat – a látszás a lefedettség legyen "
                       "(formulas.STREET_EDGE = (0, 1)), ne küszöb")
        elif strength < STREET_STRENGTH_MIN:
            out.append(f"a {layer} útjai a valódi lefedettségüknek csak {strength:.0%}-ával "
                       f"látszanak (legalább {STREET_STRENGTH_MIN:.0%}): gyengített, elavult "
                       f"{key} kép – futtasd újra a prepare_scene-t "
                       "(landuse.render_street_cover)")
        if bad or missing:
            out.append(f"a {key} kódja nem a forrásé: {bad} útpixelén (a {own}-ból) más a dátum, "
                       f"{missing} látszó pixelén nincs kód (a shaderben a film eleje) – a "
                       "párna csak gazdátlan pixelre kerüljön (landuse.render_street_cover), "
                       "futtasd újra a prepare_scene-t")
        # Szfv k12 (#529, Codex k11 surface_checks.py:1464): a nulla ferde szegélycella nem hiba
        # (csak vízszintes/függőleges utcák) – az üres vagy elavult kép külön mérés: a forrásnak
        # van útpixele, a lefedettségképnek nincs
        if own and not any(img.data[0::c]):
            out.append(f"a {key} kép üres, a {layer} forrásnak {own} útpixele van: elavult "
                       "lefedettségkép – futtasd újra a prepare_scene-t")
        elif (cover_share := street_cover_share(img, src)) < STREET_COVER_MIN:
            # Codex k12 (P2): a részben törölt lefedettség is elavult kép
            out.append(f"a {key} a {layer} forrás {own} útpixelének csak {cover_share:.0%}-án "
                       f"látszik (legalább {STREET_COVER_MIN:.0%}): részben üres, elavult "
                       "lefedettségkép – futtasd újra a prepare_scene-t")
        if share > STREET_STAIR_MAX:
            out.append(f"a {layer} ferde utcáinak szegélye {share:.0%}-ban tengelyirányú "
                       f"(legfeljebb {STREET_STAIR_MAX:.0%}; a bináris alfa {flat:.0%}): "
                       "pixellépcső – a lefedettségkép élsimított legyen "
                       "(landuse.render_street_cover), ne a határt lazítsd")
        if f_share > STREET_STAIR_MAX:
            out.append(f"a {layer} ferde utcáinak látszó szegélye a beúszások alatt "
                       f"{f_share:.0%}-ban tengelyirányú (legfeljebb {STREET_STAIR_MAX:.0%}; a "
                       f"Closest kódból vett látszással {f_closest:.0%}): a kódhatár lépcsője – a "
                       "látszás a négy texel bilineáris mosása legyen "
                       "(terrain.street_shown_present, formulas.street_shown)")
    return out


YARD_MIN_ALPHA = 0.5  # az udvar a ház első kockáján legalább ennyire beúszott (k24, #253)


def check_yard_under_house(plan: Plan) -> list[str]:
    """k24 (#253, kritika-k23 P2-1: a sárga udvarfolt kb. 0,9 s-mal a házak után jelent meg, a
    házak eleinte a puszta füvön ültek – a felfelé kerekített 1,3 s-os kódlépés és az 1 s-os
    beúszás): a ház első látható kockáján (a Grow node a 0,001 alatti házat törli) az udvara a
    középpontjában legalább YARD_MIN_ALPHA-ig beúszott, ahogy a terep rétege rajzolja (ground.png
    + ground_fine.png, a beúszás a `ground_fade`; GroundLayer). Csak filmidő-kódnál; a tér nem
    számít."""
    from ..geo import centroid
    from ..timeline import grow_start_year, grow_times, rises, solid_factor

    lc = plan.meta.get("landcover") or {}
    if lc.get("code") != "clock" or (ground := ground_layer(plan)) is None:
        return []
    tl = plan.timeline
    fade = lc.get("ground_fade") or ground.code.fade
    lo, out, worst = tl.keys[0][1], [], None
    for b in plan.buildings:
        if rises(b) or (start := grow_start_year(b)) <= lo:
            continue
        if (shown := ground.yard_shown(centroid([tuple(p) for p in b["footprint"]]))) is None:
            continue
        f, times = math.floor(tl.frame_at(start)), grow_times(b)
        while f <= tl.frame_end and solid_factor(tl.year_at(f), **times) < 0.001:
            f += 1
        alpha = min(max((tl.seconds_at(f) - shown) / fade, 0.0), 1.0)
        if alpha < YARD_MIN_ALPHA:
            out.append(b)
            if worst is None or alpha < worst[0]:
                worst = (alpha, f, b)
    if not out:
        return []
    alpha, f, b = worst
    return [f"{len(out)} ház udvara a ház első kockáján még nem látszik (legalább "
            f"{YARD_MIN_ALPHA:.0%}); a legrosszabb {_clock(plan, f)} #{b['id']}: {alpha:.0%}"]


def check_plots_with_houses(plan: Plan) -> list[str]:
    """k20 (#187, kritika-k20 P3-10): a telek-körvonal és az utca a házzal együtt jelenik meg,
    legfeljebb landuse.HOUSELESS_LEAD_MAX_S filmidővel előtte (1690-ben az utcák 1 s-mal a házak
    előtt, a templomszakaszban ház nélküli világos telek-téglalapok). A telkek a ground.png-ből
    (plot_leads), az utcák a scene.json `landcover.street_lead` méréséből (landuse.street_lead,
    a prepare_scene számolja az útdarabokból); filmidő-kódnál bármelyik mérés hiánya hiba
    (Fowler k21-1 #6: a hiányzó ground.png csendben zöld volt). A tűrés mindkettőnél
    landuse.LEAD_TOL_S."""
    from ..landuse import HOUSELESS_LEAD_MAX_S, LEAD_TOL_S, StreetLead

    lc = plan.meta.get("landcover") or {}
    if lc.get("code") != "clock":
        return []
    out, limit = [], HOUSELESS_LEAD_MAX_S + LEAD_TOL_S
    if (leads := plot_leads(plan)) is None:
        out.append("nincs ground.png (landcover.ground, ground_extent) – futtasd újra a "
                   "prepare_scene-t")
    elif bad := [x for x in leads if x[0] > limit]:
        lead, shown, b = max(bad, key=lambda x: x[0])
        out.append(f"{mmss(shown)}: {len(bad)} ház telke (a {len(leads)}-ból) több mint "
                   f"{HOUSELESS_LEAD_MAX_S:g} s-mal a ház előtt látszik; a legrosszabb "
                   f"{lead:.1f} s ({b.get('name') or b['id']}, {b['year']:.0f})")
    if (sl := StreetLead.from_json(lc.get("street_lead"))) is None:
        out.append("nincs landcover.street_lead mérés – futtasd újra a prepare_scene-t")
    elif sl.lead_s > limit:
        out.append(f"{mmss(sl.at_s)}: az utca {sl.lead_s:.1f} s-mal a háza előtt látszik "
                   f"(legfeljebb {HOUSELESS_LEAD_MAX_S:g} s); az utcák {sl.share:.0%}-a fut elő "
                   f"jobban (landuse.street_lead)")
    return out


MIN_ROOF_DELTA_E = 20.0  # a tetőszín és a talaj (udvar, döngölt föld) legkisebb eltérése (a
# kritikus 15-öt javasolt; árnyékban az is összeolvadt – 9. kör, állókép)


def _lab(rgb) -> tuple[float, float, float]:
    """sRGB (0..1) → CIE Lab (D65)."""
    lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    x = (0.4124 * lin[0] + 0.3576 * lin[1] + 0.1805 * lin[2]) / 0.95047
    y = 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]
    z = (0.0193 * lin[0] + 0.1192 * lin[1] + 0.9505 * lin[2]) / 1.08883

    def f(t: float) -> float:
        return t ** (1 / 3) if t > 0.008856 else 7.787 * t + 16 / 116
    fx, fy, fz = f(x), f(y), f(z)
    return 116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)


def check_roof_contrast(plan: Plan) -> list[str]:
    """Minden tetőszín és a faházak fala is legalább MIN_ROOF_DELTA_E-vel eltér a talajtól (az
    udvarok döngölt földjétől és a lakott helyek földjétől; kritika-k9 P1-3: a zsindelytetők
    és a faházak a talajjal összefolytak). k24 (#261, kritika-k23 P3-7: az óváros a film
    legfakóbb része): a faház színei legalább NON_PANEL_MIN_CHROMA telítettségűek (max−min sRGB),
    mint a többi magas tető. #545: a „szürke tető csak a panelé” (#119) a lapos tetőre nem
    érvényes – a lapos tetők szürkéi (FLAT_ROOF_RGBS) is elválnak a talajtól, a cserépszínük
    tilalmát a check_flat_roof_colour méri."""
    from ..landuse import YARD_RGB
    from ..style import (
        FLAT_ROOF_RGBS,
        HALL_ROOFS,
        NON_PANEL_MIN_CHROMA,
        ROOF_PALETTES,
        WOOD_ROOF_RGB,
        WOOD_WALL_RGB,
    )

    # Sydney k3: a városonként felülírt udvarszínhez (meta.landcover.yard_rgb)
    yard = ((plan.meta.get("landcover") or {}).get("yard_rgb") if plan is not None
            else None) or YARD_RGB
    ground = _lab([c / 255 for c in yard])
    out = []
    for since, palette in [*ROOF_PALETTES, ("a faházak", [WOOD_WALL_RGB, WOOD_ROOF_RGB]),
                           ("a csarnokok", HALL_ROOFS), ("a lapos tetők", FLAT_ROOF_RGBS)]:
        for rgb in palette:
            d = math.dist(_lab(rgb), ground)
            if d < MIN_ROOF_DELTA_E:
                out.append(f"a(z) {since}-tól használt tetőszín {rgb} a talajtól csak ΔE "
                           f"{d:.1f}-re van (legalább {MIN_ROOF_DELTA_E:g})")
    for rgb in (WOOD_WALL_RGB, WOOD_ROOF_RGB):
        if max(rgb) - min(rgb) < NON_PANEL_MIN_CHROMA - 1e-9:
            out.append(f"a faházak {rgb} színének telítettsége {max(rgb) - min(rgb):.2f} "
                       f"(legalább {NON_PANEL_MIN_CHROMA:g}): fakó, szürke fa")
    return out


def check_flat_roof_colour(plan: Plan, cfg: dict) -> list[str]:
    """#545 (rendező 2026-11-21: „nagy cserepes, de lapos tetejű épületek, ami biztos nem jó”): a
    konfig `roof_forms` kapcsolójával a lapos tetős épület (roofs.building_roof tető nélkül, a
    templommal és a műemlékkel együtt) teteje nem cserépszínű: a style.flat_roof_rgb szürkéi
    (FLAT_ROOF_RGBS, PANEL_ROOF, HALL_LIGHT_ROOF_RGB) közül való, a műemlék felmért színe
    (`landmark.roof`) pedig legfeljebb NON_PANEL_MIN_CHROMA-telítettségű. A fa tető
    (`wood_until`) is cserép-tilalom alá esik. Kapcsoló nélkül üres; a kapcsolóval a `roof_shape`
    nélküli sor elavult scene.json-t jelez. record("flat_roof_colour")."""
    from ..roofs import building_roof
    from ..style import (
        FLAT_ROOF_RGBS,
        HALL_LIGHT_ROOF_RGB,
        NON_PANEL_MIN_CHROMA,
        PANEL_ROOF,
        roof_rgb_of,
    )

    if cfg.get("roof_forms") is None:
        return []
    grey = {tuple(c) for c in (*FLAT_ROOF_RGBS, PANEL_ROOF, HALL_LIGHT_ROOF_RGB)}
    stale, bad, flat = [], [], 0
    for b in plan.buildings:
        if b.get("roof_shape") is None:
            stale.append(b["id"])
            continue
        if building_roof(b)[1] is not None:
            continue
        flat += 1
        lm_roof = (b.get("landmark") or {}).get("roof")
        rgb = tuple(lm_roof) if lm_roof is not None else tuple(roof_rgb_of(b))
        ok = (max(rgb) - min(rgb) < NON_PANEL_MIN_CHROMA if lm_roof is not None
              else rgb in grey)
        if not ok or b.get("wood_until") is not None:
            bad.append((b, rgb))
    record("flat_roof_colour", flat=flat, tiled=len(bad), stale=len(stale))
    out = []
    if stale:
        out.append(f"{len(stale)} épületnek nincs roof_shape mezője (pl. {stale[:3]}): a "
                   "scene.json a roof_forms kapcsoló előtti, futtasd újra a "
                   "scripts/prepare_scene.py-t")
    for b, rgb in bad[:10]:
        what = "fa (wood_until)" if b.get("wood_until") is not None else f"{rgb}"
        out.append(f"a(z) {b['id']} épület ({b.get('kind')}, {b['year']:.0f}) lapos tetős, de a "
                   f"teteje {what}: lapos tető nem kaphat cserép- vagy faszínt – a szürke "
                   "style.flat_roof_rgb-t kapja (templomnál, műemléknél a landmark.roof legyen "
                   "szürke/bádog, vagy a tető magas: OSM roof:shape, roofs.roof_form)")
    if len(bad) > 10:
        out.append(f"… és még {len(bad) - 10} lapos, cserépszínű tető")
    return out
# --- a városhatár (citylapse/boundary.py; Sydney k4, Szfv k16 #553: vonal és tompítás) ---
# a rajzolt határvonal egy kockán átlagosan legfeljebb ennyit léphet kifelé (a terület
# növekménye / a vonal hossza); a vágásnál (az év kockánként ugrik) nem mérjük. A Sydney-film
# 1948-as háború utáni hulláma 2 év/s tempónál ~65 m/kocka (2026-11-13)
BOUNDARY_MAX_STEP_M = 200.0
BOUNDARY_CUT_YEARS = 0.5  # ennél nagyobb évugrás két kocka közt vágás
BOUNDARY_WET_MAX = 0.02  # a rajzolt vonal legfeljebb ennyi része eshet a víz fölé
BOUNDARY_TOP_FRAMES = 25  # a legnagyobb növekményű ennyi kockán méri a vonal hosszát


def city_boundary_field(plan: Plan):
    """A jelenet városhatár-mezője (citylapse.boundary.load_field), vagy None."""
    from ..boundary import load_field

    spec = plan.meta.get("city_boundary")
    if not spec or not (plan.scene_dir / spec["file"]).exists():
        return None
    if "city_boundary" not in plan.cache:
        plan.cache["city_boundary"] = load_field(spec, (plan.scene_dir / spec["file"]).read_bytes())
    return plan.cache["city_boundary"]


def check_city_boundary(plan: Plan) -> list[str]:
    """A városhatár sárga vonala (Sydney k4): (1) nem ugrik – két szomszédos kocka közt
    (vágáson kívül) a rajzolt határ átlagos kifelé lépése legfeljebb BOUNDARY_MAX_STEP_M; (2) a
    víz fölé nem megy ki – a film utolsó évének rajzolt vonalából legfeljebb BOUNDARY_WET_MAX
    esik vízre (vízmaszk vagy a vízszint alatti terep). Nincs `meta.city_boundary`: nincs mit
    mérni (Szentendre)."""
    import bisect

    from ..boundary import FLAT_GRADIENT, scene_water, with_sea

    fld = city_boundary_field(plan)
    if fld is None:
        return []
    tl = plan.timeline
    cell_km2 = fld.grid.cell ** 2 / 1e6
    # a sík (körbezárt) részt a shader nem rajzolja: a bezáródó zsák területe nem „ugrás”
    years = sorted(f for f, g in zip(fld.year, fld.slope, strict=True) if g > FLAT_GRADIENT)
    steps = []
    prev = None
    for frame in range(tl.frame_start, tl.frame_end + 1):
        y = tl.year_at(frame)
        area = bisect.bisect_right(years, y) * cell_km2
        if prev is not None and abs(y - prev[1]) <= BOUNDARY_CUT_YEARS and area > prev[0]:
            steps.append((area - prev[0], frame, y))
        prev = (area, y)
    issues = []
    for grow, frame, y in sorted(steps, reverse=True)[:BOUNDARY_TOP_FRAMES]:
        length_km = len(fld.visible_line_cells(y)) * fld.grid.cell / 1000
        step_m = grow / max(length_km, 1e-6) * 1000
        if step_m > BOUNDARY_MAX_STEP_M:
            issues.append(f"{_clock(plan, frame)} ({y:.1f}): a határ egy kockán átlagosan "
                          f"{step_m:.0f} m-t lép (+{grow:.1f} km², {length_km:.0f} km vonal; "
                          f"legfeljebb {BOUNDARY_MAX_STEP_M:.0f})")
    wet = with_sea(plan.data, scene_water(plan.scene_dir, plan.meta))
    last = tl.year_at(tl.frame_end)
    shown = fld.visible_line_cells(last)
    if shown:
        share = sum(wet(*fld.grid.centre(k)) for k in shown) / len(shown)
        if share > BOUNDARY_WET_MAX:
            issues.append(f"{last:.0f}: a rajzolt határvonal {share:.1%}-a a víz fölött "
                          f"(legfeljebb {BOUNDARY_WET_MAX:.0%})")
    return issues


# Sydney k4 javítás (rendező: a korai években „pöttyös vagy túl tág”, kis foltokra bomlik és
# messze kerül a beépüléstől): BOUNDARY_SAMPLE_YEARS évenként, a vonal megjelenésétől a film
# végéig a legnagyobb sziget a határon belüli terület legalább ekkora része, és a rajzolt vonal
# 90%-a ennyi méteren belül fut a legközelebbi beépült cellától (tools/boundary_quality.py:
# a régi, 450 m-es pufferrel 1850-ben 39%, 1871-ben 41% és 500 m, 1900-ban 50% és 550 m volt; a
# 300 m-es pufferrel legfeljebb 450 m – a 150 m-es rácson a távolság 150 m-es lépcsőkben jön)
BOUNDARY_SAMPLE_YEARS = 10.0
BOUNDARY_MIN_MAIN_SHARE = 0.5
BOUNDARY_MAX_GAP_M = 450.0
BOUNDARY_GAP_QUANTILE = 0.9
# Sydney k4, 2026-11-17 (rendező: „fura most, hogy nem körbeöleli a várost, hanem ilyen buborékok
# vannak”): a rajzolt határ egyetlen folt körül fut – a legnagyobb sziget aránya mellett a
# darabszám is (a régi beállítással 1900-ban a legnagyobb folt mellett még több külön karika)
BOUNDARY_MAX_PIECES = 1


def check_city_boundary_shape(plan: Plan) -> list[str]:
    """A városhatár alakja (Sydney k4 javítás): összefüggő (legfeljebb BOUNDARY_MAX_PIECES folt,
    2026-11-17; a legnagyobb sziget aránya legalább BOUNDARY_MIN_MAIN_SHARE), és a beépülést
    szorosan követi (a rajzolt vonal
    BOUNDARY_GAP_QUANTILE-e legfeljebb BOUNDARY_MAX_GAP_M-re a házaktól). A vonal megjelenése
    (`from_year` + `fade_years`) előtt nincs mit mérni; Szentendre (nincs mező): nincs.
    Ha a jelenetnek van távoli rétege (meta.far), de a fájlja hiányzik (a git nem tárolja,
    tiszta worktree), a távoli házak nélkül a határ minden évben „messze a házaktól” lenne
    (2026-11-22: 44 hamis hiba): ekkor nem mér, hanem egy „nem mérhető” hibát ad."""
    from .. import boundary as bd

    fld = city_boundary_field(plan)
    if fld is None:
        return []
    if far_missing(plan):
        return [f"nem mérhető: hiányzik a {plan.meta['far']['file']} a scene.json mellől – "
                "építsd újra a jelenetet (scripts/prepare_scene.py <konfig>), a távoli házak "
                "nélkül a városhatár mérése hamis"]
    spec = plan.meta["city_boundary"]
    fm = plan.meta.get("far")
    points = bd.scene_points(plan.data, (plan.scene_dir / fm["file"]).read_bytes() if fm else b"")
    tl = plan.timeline
    lo = max(tl.year_at(tl.frame_start), spec.get("from_year", 0.0) + spec.get("fade_years", 0.0))
    hi = tl.year_at(tl.frame_end)
    years = []
    y = math.ceil(lo / BOUNDARY_SAMPLE_YEARS) * BOUNDARY_SAMPLE_YEARS
    while y < hi:
        years.append(y)
        y += BOUNDARY_SAMPLE_YEARS
    years.append(hi)
    return boundary_shape_issues(fld, points, years)


def boundary_shape_issues(fld, points, years: list[float]) -> list[str]:
    """A check_city_boundary_shape mérése egy mezőn (`points`: a házak (x, y, év) pontjai) a
    megadott években – tiszta függvény a tesztekhez."""
    from .. import boundary as bd

    issues = []
    for y in years:
        isl = bd.islands(fld, y)
        if not isl:
            continue
        share = isl[0] / sum(isl)
        if len(isl) > BOUNDARY_MAX_PIECES:
            issues.append(f"{y:.0f}: a határ {len(isl)} külön foltból áll (legfeljebb "
                          f"{BOUNDARY_MAX_PIECES}: egy vonal ölelje körbe a várost; a legnagyobb "
                          f"a terület {share:.0%}-a)")
        if len(isl) > 1 and share < BOUNDARY_MIN_MAIN_SHARE:
            issues.append(f"{y:.0f}: a határ {len(isl)} szigetre bomlik, a legnagyobb a terület "
                          f"{share:.0%}-a (legalább {BOUNDARY_MIN_MAIN_SHARE:.0%})")
        gaps = bd.line_gaps(fld, bd.built_mask(fld.grid, points, y), y)
        far_m = bd.quantile(gaps, BOUNDARY_GAP_QUANTILE)
        if far_m > BOUNDARY_MAX_GAP_M:
            issues.append(f"{y:.0f}: a rajzolt vonal {BOUNDARY_GAP_QUANTILE:.0%}-a "
                          f"{far_m:.0f} m-en belül a házaktól "
                          f"(legfeljebb {BOUNDARY_MAX_GAP_M:.0f})")
    return issues
