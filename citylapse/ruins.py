"""Pusztulás és újjáépítés (Latos: a város leég, elpusztul, újjáépül): a tűzvész sugarán
belüli, már álló házak leégnek, az árvíz a megemelt vízszint alatti talpszintű házakat
dönti le. A ház az effekt csúcsán tűnik el, és csak az effekt vége után kezd újraépülni
(állványzatból, GROW_YEARS alatt, mint az új házak)."""

import math
import zlib
from collections.abc import Callable
from dataclasses import dataclass

from .flood import reach_intensity
from .geo import centroid
from .osm import signed_area
from .style import is_church
from .timeline import (  # noqa: F401 (BURN_SHARE, FIRE_SPREAD_SHARE: innen is)
    ABANDON_YEARS,
    BURN_SHARE,
    BURN_SPREAD,
    FIRE_OUT_S,
    FIRE_SPREAD_SHARE,
    GROW_YEARS,
    RUIN_FACTOR,
    Effect,
    dawn_end_frame,
    fire_clock_span,
    fire_clock_year,
    growth_factor,
    inverse_smoothstep,
    sink_years_of,
    solid_factor,
)

Window = Callable[[Effect], tuple[float, float]]  # effekt → (csúcs éve, vége éve)

# a pusztulás oka a scene.json `ruin_cause` mezőjében (Fowler/Google k25 #10: egy helyen)
RUIN_FIRE, RUIN_FLOOD, RUIN_WAR = "fire", "flood", "war"  # tűzvész, árvíz, a front tüze (#284)
REBUILD_MIN_YEARS, REBUILD_MAX_YEARS = 2.0, 12.0  # az effekt vége után ennyi évvel kezd
FIRE_SPREAD_NOISE = 0.5  # a terjedés távolsága ennyivel torzítva (±25%; k15, #74)
# k19 (#145, kritika-k18 P2-5: a csúcson üres közepű gyűrű): az elsőként gyulladó ház égési
# ideje 1 + BURN_HEART-szoros (az utolsóé 1-szeres), a kőházé (is_stone: a templom és a legalább
# STONE_AREA m²-es ház, a tűzvész házainak kb. negyede) még BURN_STONE_FACTOR-szoros (burn_factor).
# Fowler k19 #16: a kőház szabálya és a konstansai egy helyen (eddig a timeline-ban és itt)
BURN_HEART, BURN_STONE_FACTOR = 1.0, 1.5
STONE_AREA = 200.0


def is_stone(row: dict) -> bool:
    """Kőház-e (k19, #145): templom, vagy legalább STONE_AREA m² alapterületű ház."""
    return (is_church(row.get("kind", "yes"), row.get("name"))
            or abs(signed_area([tuple(p) for p in row["footprint"]])) >= STONE_AREA)


@dataclass(frozen=True)
class RuinTimes:
    burn_from: float | None  # ettől ég a ház (tűznél); árvíznél None
    gone: float  # ekkor tűnik el
    rebuild: float  # ekkor készül el újra (előtte GROW_YEARS évig épül)
    effect: int = -1  # a pusztító effekt sorszáma (Fowler/Codex k18: a tűzhöz tartozás)

    @property
    def cause(self) -> str:
        """A pusztulás oka: "fire" (gyulladással) vagy "flood" (Fowler k24 #11: eddig a
        `burn_from` hiányából következtették ki a hívók; a scene.json `ruin_cause` mezője)."""
        return RUIN_FIRE if self.burn_from is not None else RUIN_FLOOD


def _unit(seed: str) -> float:
    """Determinisztikus egyenletes szám 0..1-ben."""
    return zlib.crc32(seed.encode()) / 0xFFFFFFFF


def rebuild_delay(osm_id: int, effect_index: int) -> float:
    """Az újjáépülés késése (év) az effekt vége után, házanként sorsolva (a war.front_ruins is)."""
    u = _unit(f"rebuild{effect_index}:{osm_id}")
    return REBUILD_MIN_YEARS + u * (REBUILD_MAX_YEARS - REBUILD_MIN_YEARS)


# k16 (#87, kritika-k15 P2-4: egy középpontból szabályos, üres közepű körgyűrű lett): a tűz
# FIRE_SEEDS gócból indul – a középpontból, és a sugár FIRE_SEED_R részén két továbbiból,
# késleltetve (a sugár FIRE_SEED_DELAY részének megfelelő távolsággal) –, és a szél irányában
# gyorsabban terjed (az arra eső távolság FIRE_WIND_FACTOR-szoros)
FIRE_SEED_DELAY = (0.0, 0.15, 0.25)  # góconként a késleltetés (a sugár arányában)
FIRE_SEEDS = len(FIRE_SEED_DELAY)  # Fowler k16 #4: a késleltetések számához kötve
FIRE_SEED_R, FIRE_WIND_FACTOR = 0.6, 0.5


def fire_reach(e: Effect, idx: int, rows: list[dict], gone: set = frozenset()
               ) -> dict[int, float]:
    """A tűz sugarán belüli házak gyulladásának relatív ideje (0: az első, 1: az utolsó ház; a
    terjedés FIRE_SPREAD_SHARE-ében): a legközelebbi góctól mért, szél szerint torzított,
    zajos távolság a legkisebb és a legnagyobb közé normalizálva (Google k15 #7: nem vágva)."""
    wind = 2 * math.pi * _unit(f"wind{idx}")
    ux, uy = math.cos(wind), math.sin(wind)
    seeds = [(e.x, e.y, 0.0)]
    for k in range(1, FIRE_SEEDS):
        a = 2 * math.pi * _unit(f"seed{idx}:{k}")
        seeds.append((e.x + FIRE_SEED_R * e.radius * math.cos(a),
                      e.y + FIRE_SEED_R * e.radius * math.sin(a),
                      FIRE_SEED_DELAY[k] * e.radius))

    def dist(x: float, y: float, sx: float, sy: float) -> float:
        along = (x - sx) * ux + (y - sy) * uy  # a szél irányában rövidebb
        side = -(x - sx) * uy + (y - sy) * ux
        return math.hypot(along * (FIRE_WIND_FACTOR if along > 0 else 1.0), side)
    raw = {}
    for row in rows:  # a korábbi eseményben elpusztult (`gone`) ház nem ég (Codex k16 #4)
        if row["year"] >= e.year or row.get("protected") or row["id"] in gone:
            continue
        cx, cy = centroid([tuple(p) for p in row["footprint"]])
        if math.dist((cx, cy), (e.x, e.y)) > e.radius:
            continue
        d = min(dist(cx, cy, sx, sy) + delay for sx, sy, delay in seeds)
        raw[row["id"]] = d * (1.0 + FIRE_SPREAD_NOISE * (_unit(f"spread{idx}:{row['id']}")
                                                         - 0.5))
    if not raw:
        return {}
    lo, hi = min(raw.values()), max(raw.values())
    return {k: (v - lo) / (hi - lo) if hi > lo else 0.0 for k, v in raw.items()}


def burn_factor(stone: bool, share: float) -> float:
    """A ház égési idejének szorzója (k19, #145, kritika-k18 P2-5: a csúcson a középső házak
    egyszerre aludtak ki, üres közepű gyűrű maradt 2,5 s-ig – a ±40%-os égési idő nem volt elég,
    mert a közép mind korán gyullad): a korán gyulladó ház tovább ég (az elsőként gyulladó
    1 + BURN_HEART-szor, az utolsó 1-szer; `share` a gyulladás relatív ideje, fire_reach), így a
    tűz szíve a terjedés végéig ég, és a házak a sugártól függetlenül, foltosan alszanak ki; a
    kőház (`stone`, is_stone) ráadásul BURN_STONE_FACTOR-szor. A gyulladás sorrendjének zaja
    (±20% a sugáron) a mérés szerint rontott (szórás / átlag 0,26 → 0,19), ezért nincs benne."""
    return (1.0 + BURN_HEART * (1.0 - share)) * (BURN_STONE_FACTOR if stone else 1.0)


def ruin_schedule(rows: list[dict], effects: list[Effect], water_level: float,
                  window: Window, detailed: bool = False, *, exaggeration: float = 1.0,
                  plane_drop: float = 0.0) -> dict:
    """épület-azonosító → (eltűnés éve, újjáépülés — elkészülés — éve). A `window` az
    effekt látható ablaka évekre váltva (`Timeline.effect_window_years`), hogy a
    pusztulás és az újjáépítés a képen látható tűzhöz, vízhez igazodjon. A tűz a
    középpontból terjed (Latos: a házak egymás után gyulladnak ki), minden ház egy ideig
    ég, majd eltűnik. Egy házat csak az első pusztító esemény érint. `detailed`: RuinTimes
    (gyulladással), különben (eltűnés, újjáépülés). Az árvíz háza akkor dől össze, amikor a
    vízsík a túlzott terepen (`exaggeration`, a sík `plane_drop` süllyesztésével) eléri
    (flood.reach_intensity; szintgörbe nélkül lineáris szinttel – Fowler k24 #11: a görbe nélküli
    ág eddig a túlzás és a süllyesztés nélküli régi képlettel számolt, ami a Blender vízsíkjától
    eltért)."""
    out: dict[int, tuple[float, float]] = {}
    # Fowler k19 #16: a kőház (alapterület) egyszer, nem tüzenként és házanként újraszámolva
    stones = ({r["id"] for r in rows if is_stone(r)}
              if any(e.kind == "fire" for e in effects) else set())
    for idx, e in enumerate(effects):
        if e.kind not in ("fire", "flood"):
            continue
        reach = fire_reach(e, idx, rows, set(out)) if e.kind == "fire" else {}
        for row in rows:
            if row["id"] in out or row["year"] >= e.year or row.get("protected"):
                continue  # már elpusztult, még nem is állt, vagy védett (templom, forrásolt)
            peak, end = window(e)
            rebuild = end + GROW_YEARS + rebuild_delay(row["id"], idx)
            if e.kind == "fire":
                if (share := reach.get(row["id"])) is None:
                    continue  # a sugáron kívül
                burn_from = e.year + FIRE_SPREAD_SHARE * (end - e.year) * share
                lo, hi = BURN_SPREAD  # házanként eltérő égési idő (k18, #125)
                burn = BURN_SHARE * (lo + (hi - lo) * _unit(f"burn{idx}:{row['id']}"))
                burn *= burn_factor(row["id"] in stones, share)  # k19 (#145): szív és kő
                # Fowler k19 #2: a korán gyulladó ház (a tűz szíve) az ablak végén túl is ég – a
                # min(…, end) levágta a hosszabbítást; az újjáépítés a leégés után kezdődik
                gone = burn_from + burn * (end - e.year)
                rebuild = max(end, gone) + GROW_YEARS + rebuild_delay(row["id"], idx)
                out[row["id"]] = RuinTimes(burn_from, gone, rebuild, idx)
            elif row["base_z"] < water_level + e.rise:
                # akkor dől össze, amikor a víz eléri: a vízszint a csúcsig smoothstep-pel
                # emelkedik (Timeline.effect_intensity), a legalsók előbb (a tulajdonos: „egyszerre
                # egy csomó ház eltűnt”; Codex k4: a lineáris közelítés elcsúszott)
                reach = max(reach_intensity(e, row["base_z"] - water_level, exaggeration,
                                            plane_drop), 0.02)
                gone = e.year + (peak - e.year) * inverse_smoothstep(reach)
                out[row["id"]] = RuinTimes(None, gone, rebuild, idx)
    if not detailed:
        return {k: (v.gone, v.rebuild) for k, v in out.items()}
    return out


def fire_houses(timeline, e: Effect, houses: list[tuple[float, float]]
                ) -> list[tuple[float, float]]:
    """A tűz házai ((burn_from, gone) évek): amelyek az ablakában gyulladnak – a Blender lángjainak
    órája (burn_clock) és a hajnal (fire_out_years) is így választ (Fowler k18 2. kör #1)."""
    _start, _end, y_s, y_e = fire_clock_span(timeline, e)
    return [(b, g) for b, g in houses if y_s - 1e-6 <= b <= y_e + 1e-6]


def flame_out_year(burn_from: float, gone: float) -> float:
    """A tűz órájának éve, amikor a ház lángja kialszik: a Blender lánggörbéje
    (effects.burning_node_group: az égés FLAME_TAIL-nyi idejével a leégés után nullára fogy)."""
    from .timeline import FLAME_TAIL

    return gone + FLAME_TAIL * (gone - burn_from)


def fire_out_years(timeline, ruins: dict) -> dict[int, tuple[float, float]]:
    """tűz-sorszám → (az utolsó láng kialvásának éve, az utolsó füst végének éve): a
    leghosszabban égő ház leégése és a láng FLAME_TAIL-, illetve a füst SMOKE_TAIL-nyi elhalása
    (k18, #126); a házak a burn_clock-kal azonosan (fire_houses). A hajnal innen indul
    (timeline.fire_out_frame, a Blender lángjainak óráján)."""
    from .timeline import SMOKE_TAIL

    houses = [(r.burn_from, r.gone) for r in ruins.values() if r.burn_from is not None]
    out = {}
    for idx, e in enumerate(timeline.effects):
        if e.kind == "fire" and (mine := fire_houses(timeline, e, houses)):
            out[idx] = (max(flame_out_year(b, g) for b, g in mine),
                        max(g + SMOKE_TAIL * (g - b) for b, g in mine))
    return out


# k19 (#147, kritika-k18 P3-7: a város 4 s alatt, 1802–1818 között, vörös hullámként lett
# cseréptetős – a 40 év a gyors idővonalon kevés film-idő): a 40 év helyett a fa házak a tűz
# ablakának végétől TILE_SWAP_S film-másodperc alatt, sorsolt sorrendben, egyenletes közű
# kockákon váltanak cserépre (a tervteszt: 3 s alatt legfeljebb TILE_SWAP_MAX_RISE-nyi növekedés,
# a 10% → 90% legalább TILE_SWAP_MIN_SPAN_S; plan_check „cserépre váltás film-időben”)
TILE_SWAP_S, TILE_SWAP_MAX_RISE, TILE_SWAP_MIN_SPAN_S = 15.0, 0.25, 10.0
NO_SWAP_FRAME = -1.0  # a sor `wood_until_frame`-je híján (a Blender attribútumának alapértéke)
# k20 (#184, kritika-k20 P2-7: a #147 15 s-a helyett a cserép kb. 5 s alatt borított – a váltás a
# tűz ablakának végén, még a hajnal előtt indult, és a leégett mag egyszerre, cseréppel épült újra
# a hajnallal): a váltás a hajnal vége után (timeline.dawn_end_frame) kezdődik, és a leégett mag
# házainak REBUILD_WOOD_SHARE része (sorsolva) fából épül újra, a kinövése után a többi fa házzal
# együtt vált cserépre; a többi cseréppel épül újra (plan_check „a cseréptetős arány a tűz után”)
REBUILD_WOOD_SHARE = 0.5


def fire_ruined(row: dict) -> bool:
    """A tűzvészben leégő ház (`burn_from`), a front tüzében lerombolt nélkül (k25, #284: az
    1944-ben leégő ház a tűzvészt túlélte, a fa → cserép váltása a túlélőké; ruin_cause „war”)."""
    return row.get("burn_from") is not None and row.get("ruin_cause") != RUIN_WAR


def rebuilds_in_wood(row: dict) -> bool:
    """A leégő (`burn_from`) és újraépülő (`rebuild`) ház fából épül-e újra (k20, #184):
    házanként sorsolva, a leégett mag REBUILD_WOOD_SHARE részén; a `rewood` jelzésű ház – k23 (#231)
    a tűz előtt újjáépülő elhagyott ház, k30 a váltás ablakában újraépülő árvízrom
    (scene.apply_wood) – mindig."""
    if row.get("rewood"):
        return True
    return (fire_ruined(row) and row.get("rebuild") is not None
            and _unit(f"rewood:{row['id']}") < REBUILD_WOOD_SHARE)


def mark_rewood(rows: list[dict], fire: Effect) -> None:
    """k23 (#231, a 1760-as állókép: a tűz előtt újjáépült elhagyott házak cserepesek voltak, a
    többi zsindelyes): a tűzvész előtt újjáépülő elhagyott ház (`abandoned`, `rebuild` <
    a tűz éve) fából épül újra (`rewood`), és a túlélőkkel együtt vált cserépre."""
    for row in rows:
        row.pop("rewood", None)
        if row.get("abandoned") and row.get("rebuild", math.inf) < fire.year:
            row["rewood"] = True


def flood_rebuilt_in_window(row: dict, timeline, stop: float) -> bool:
    """Az árvízben (`ruin_cause` RUIN_FLOOD) ledőlő ház a cserépváltás vége (`stop`, kocka) előtt
    épül-e újra (k30; review Fowler/Google P2): ilyenkor a váltási kockát csak a kinövése után
    kaphatja (tile_swap_frames), és fából épül újra (mark_flood_rewood)."""
    return (row.get("ruin_cause") == RUIN_FLOOD and row.get("rebuild") is not None
            and timeline.frame_at(row["rebuild"]) < stop)


def mark_flood_rewood(rows: list[dict], timeline, swaps: dict[int, float]) -> None:
    """k30 (rendező 2026-11-07: a TikTokba visszakerül a tűzvész): az árvízben (`ruin_cause`
    RUIN_FLOOD) ledőlő fa ház, ha a cserépváltás ablakában épül újra (flood_rebuilt_in_window),
    fából épül újra (`rewood`), és a saját váltási kockáján (`swaps`, tile_swap_frames: a kinövése
    után) vált cserépre. A rövid filmen az 1838-as árvíz a váltás közepére esett, és a ledőlt házak
    egyszerre, cseréppel nőttek ki (plan_check „a cseréptetős arány a tűz után”: 36% 3 s alatt). A
    hosszú filmen az árvíz romjai a váltás vége után épülnek újra: ott nincs ilyen ház. A régi
    jelzéseket a mark_rewood törli: előtte kell futnia (scene.apply_wood)."""
    for row in rows:
        frame = swaps.get(row["id"])
        if (frame is not None and row.get("ruin_cause") == RUIN_FLOOD
                and (rebuild := row.get("rebuild")) is not None
                and timeline.frame_at(rebuild) <= frame + 1e-6):
            row["rewood"] = True


def _wood_rows(rows: list[dict], fire: Effect) -> list[dict]:
    """A tűzvész előtt épült házak: ezek fák (k18, #114). k23 (#231, a tulajdonos: „fura, h a
    templomoknak már cserepe van, de a házaknak nem”): a templom is – a teteje zsindely, a
    házakkal együtt vált cserépre; a fala és a sisakja a saját színe (a Blender `keep`
    lapjelölése, buildings.build_buildings)."""
    return [row for row in rows if row["year"] < fire.year]


def tile_swap_frames(rows: list[dict], timeline) -> dict[int, float]:
    """épület-azonosító → a film kockája, amelyen a fa ház cserépre vált (k19, #147): a tűzvészt
    túlélő (nem leégő) és a fából újraépülő (rebuilds_in_wood) ház a hajnal végétől (k20, #184;
    előtte a tűz ablakának végétől) TILE_SWAP_S film-másodperc alatt, sorsolt sorrendben,
    egyenletes közű kockákon; a fából újraépülő ház csak a kinövése (`rebuild`) utáni kockát
    kaphat. Codex k19 #4: a váltás a film idején múlik, nem az évszámon – a megállóban (hold)
    álló évben az évre váltott kockák egybeestek, és a tetők egyszerre váltottak; a sor
    `wood_until_frame`-et kap, a Blender a kockaszámmal hasonlít."""
    fire = next((e for e in timeline.effects if e.kind == "fire"), None)
    if fire is None:
        return {}
    start = dawn_end_frame(timeline, fire)
    stop = min(start + TILE_SWAP_S * timeline.fps, float(timeline.frame_end))
    # sorsolt sorrend, egyenletes közű kockák (k19, #147: a véletlen csomósodás nélkül); a
    # kockát sorban az első kapja, aki már váltható (a fából újraépülő a kinövése után)
    order = sorted((r for r in _wood_rows(rows, fire)
                    if not fire_ruined(r) or rebuilds_in_wood(r)),
                   key=lambda r: _unit(f"wood:{r['id']}"))
    ready = {r["id"]: (timeline.frame_at(r["rebuild"])
                       if fire_ruined(r) or flood_rebuilt_in_window(r, timeline, stop)
                       else start) for r in order}
    out, n = {}, len(order)
    for k in range(n):
        slot = start + (stop - start) * (k + 0.5) / n
        pick = next((r for r in order if ready[r["id"]] <= slot),
                    min(order, key=lambda r: ready[r["id"]]))
        order.remove(pick)
        out[pick["id"]] = max(slot, ready[pick["id"]])
    return out


def wood_until(rows: list[dict], timeline, swaps: dict[int, float] | None = None
               ) -> dict[int, float]:
    """épület-azonosító → az év, ameddig a ház fa (fafal, időjárta zsindely; a Grow `wood_until`
    attribútuma). k18 (#114, a tulajdonos: „legyen minden fából az elején, és idővel, a tűzvész
    után cserélődjön le az összes fokozatosan cseréptetőre”): a tűzvész előtt épült minden ház fa
    – a leégő a leégéséig (`gone_from`), a többi a cserépre váltás kockájának (`swaps`,
    tile_swap_frames) évéig, de legkésőbb a pusztulásáig; a tűz után épült ház és a templom nem
    fa. Tűzvész nélküli városban üres. A filmben a túlélő ház a kockája szerint vált (is_wood,
    Codex k19 #4); ez az év a prológus visszatekerésében számít. Fowler k19 #8: a leégő házra nem
    számol váltást. Codex k21-1 #2: az elhagyott (`abandoned`) ház az elsüllyedése végéig
    (`gone_from` + `sink_years`, alapból ABANDON_YEARS) lehet fa – a süllyedés alatt a
    pusztuláskori anyagát tartja."""
    fire = next((e for e in timeline.effects if e.kind == "fire"), None)
    if fire is None:
        return {}
    swaps = tile_swap_frames(rows, timeline) if swaps is None else swaps
    out = {}
    for row in _wood_rows(rows, fire):
        gone = row.get("gone_from")
        if fire_ruined(row):
            out[row["id"]] = gone
            continue
        swap = timeline.year_at(swaps[row["id"]])
        if gone is not None and not row.get("rewood"):  # a fából újjáépülő a váltásig fa
            swap = min(swap, gone + sink_years_of(row) if row.get("abandoned") else gone)
        out[row["id"]] = swap
    return out


def sinking(row: dict, ruin_t: float) -> bool:
    """Az elhagyott (`abandoned`) ház éppen süllyed-e (timeline._ruin_floor): a pusztulásától
    `sink_years`-ig (alapból ABANDON_YEARS) – ezalatt a pusztuláskori anyagát tartja (Codex
    k21-1 #2: a fa ház az elsüllyedés előtt kőfalúvá, cseréptetőssé vált)."""
    gone = row.get("gone_from", math.inf)
    return bool(row.get("abandoned")) and gone - 1e-3 < ruin_t < gone + sink_years_of(row)


def is_wood(row: dict, frame: float, ruin_t: float, film_end: float) -> bool:
    """Fa-e a ház a kockán (= blender/scenekit/buildings.py, Grow `wood`; Codex k19 #4): a filmben
    (`frame` ≤ `film_end`) a `wood_until_frame`-mel bíró ház a váltás kockájáig fa – a túlélő, ha
    még nem dőlt össze (`ruin_t` – a ház romlásának éve, ruin_year – a `gone_from` előtt), a
    fából újraépülő leégő ház (k20, #184, rebuilds_in_wood) a romjával és az új házával együtt; a
    prológusban (a film utáni kockákon, a visszatekerésben) és a cseréppel újraépülő leégő háznál
    az év szerint (`ruin_t` < `wood_until`) – a visszatekerés gyors, ott a tűz előtti fa állapot
    az évhez kötött, mint a többi, a filmen kívül évből számolt attribútum. Az elsüllyedő
    elhagyott ház (sinking) a pusztulásakori anyagát tartja: fa, ha a `wood_until` éve a
    `gone_from` utáni (Codex k21-1 #2)."""
    if sinking(row, ruin_t):
        return row["gone_from"] < row.get("wood_until", -math.inf)
    wf = row.get("wood_until_frame", NO_SWAP_FRAME)
    if wf > NO_SWAP_FRAME and frame <= film_end:
        ruined = ruin_t + 1e-3 > row.get("gone_from", math.inf)
        # k23 (#231), k30: a fából újjáépülő elhagyott ház és árvízrom (`rewood`) is a váltásig fa
        return frame < wf and not (ruined and row.get("burn_from") is None
                                   and not row.get("rewood"))
    return ruin_t < row.get("wood_until", -math.inf)


def swap_frames_of(rows: list[dict], timeline) -> dict[int, float]:
    """A sorok (scene.json) cserépre váltásának kockái: a `wood_until_frame`, ennek híján (a Codex
    k19 #4 előtti scene.json) a `wood_until` évének kockája – a Blender ezt is az év szerint
    váltja. Csak a nem leégő fa házak."""
    out = {}
    for row in rows:
        if fire_ruined(row):  # Fowler/Google k25 #7: a front romja a túlélőké szerint vált
            continue
        if (wf := row.get("wood_until_frame")) is not None:
            out[row["id"]] = wf
        elif (y := row.get("wood_until")) is not None:
            out[row["id"]] = timeline.frame_at(y)
    return out


MIN_SAMPLE_HOUSES = 10  # ennél kevesebb házból a tűz és a cserépváltás mérése nem megbízható


def tile_swap_film_rise(timeline, rows: list[dict], swaps: dict[int, float],
                        window_s: float = 3.0) -> tuple[float, float] | None:
    """A cserépre váltás film-időben (k19, #147, kritika-k18 P3-7): (a cseréptetős – már nem fa –
    házak arányának legnagyobb növekedése bármely `window_s` másodperces film-ablakban, a váltás
    10%-ától 90%-áig eltelt film-idő s-ban). `swaps`: épület → a váltás kockája
    (tile_swap_frames, swap_frames_of). Csak a tűzvészt túlélő (nem leégő) fa házak számítanak; a
    váltás előtti pusztulásukkal (`gone_from`) a fa ház kiesik, nem vált cserépre. Ha így
    MIN_SAMPLE_HOUSES-nál kevesebb marad, None (nincs mit mérni; Codex k19-2 #8). A fából
    újraépülő árvízrom (k30, `rewood`) a pusztulása miatt itt kiesik; őt a tile_roof_rise méri."""
    import bisect

    swaps = sorted(f for row in rows
                   if (f := swaps.get(row["id"])) is not None and not fire_ruined(row)
                   and (row.get("gone_from") is None
                        or f < timeline.frame_at(row["gone_from"])))
    if len(swaps) < MIN_SAMPLE_HOUSES:
        return None
    width = window_s * timeline.fps
    rise = max(bisect.bisect_right(swaps, f + width) - i for i, f in enumerate(swaps))
    n = len(swaps)
    span = (swaps[n * 9 // 10] - swaps[n // 10]) / timeline.fps
    return rise / n, span


def tile_roof_shares(timeline, rows: list[dict], frames: list[int], burns: list[float]
                     ) -> list[float]:
    """A cseréptetős házak aránya kockánként (k20, #184, kritika-k20 P2-7): a tűzvész előtti
    (fa, _wood_rows) házak közül a látható tetejű és már nem fa (is_wood) házak száma az
    összeshez mérve. A rom (a pusztulás után, amíg az új ház a RUIN_FACTOR-nyi romfal alatt jár)
    tető nélküli, nem számít; a leégő ház a tűz órája (`burns`, burn_clock) szerint dől össze –
    a Blender Grow csoportjával azonosan. Tűzvész vagy fa ház nélkül üres."""
    fire = next((e for e in timeline.effects if e.kind == "fire"), None)
    wood = _wood_rows(rows, fire) if fire is not None else []
    if not wood:
        return []
    out = []
    for f, burn in zip(frames, burns, strict=True):
        year, tiles = timeline.year_at(f), 0
        for r in wood:
            ruin_t = ruin_year(year, burn, burnt=r.get("burn_from") is not None)
            gone = r.get("gone_from", math.inf)
            if (ruin_t + 1e-3 > gone
                    and growth_factor(year, r.get("rebuild", math.inf),
                                      r.get("regrow_years") or None) < RUIN_FACTOR):
                # tető nélküli rom; az elhagyott ház tetővel süllyed el, amíg látszik (k21)
                if not r.get("abandoned") or solid_factor(
                        year, year=r["year"], gone=gone, rebuild=r.get("rebuild", math.inf),
                        wall=False, regrow=r.get("regrow_years"),
                        sink=sink_years_of(r)) <= 0.0:
                    continue
            tiles += not is_wood(r, f, ruin_t, timeline.frame_end)
        out.append(tiles / len(wood))
    return out


def tile_roof_rise(timeline, rows: list[dict], window_s: float = 3.0
                   ) -> tuple[float, float] | None:
    """(a cseréptetős házak arányának – tile_roof_shares – legnagyobb növekedése bármely
    `window_s` másodperces film-ablakban, az ablak kezdő kockája) a tűz kezdetétől a leégett mag
    újraépülésének és a cserépre váltásnak a végéig (k20, #184). A tile_swap_film_rise csak a
    túlélők váltását méri; ez a látható képet: a cseréppel újraépülő magot is. Ha
    MIN_SAMPLE_HOUSES-nál kevesebb fa ház van, None."""
    from .timeline import SMOKE_TAIL

    fire = next((e for e in timeline.effects if e.kind == "fire"), None)
    if fire is None or len(_wood_rows(rows, fire)) < MIN_SAMPLE_HOUSES:
        return None
    wood = _wood_rows(rows, fire)
    last = max([dawn_end_frame(timeline, fire)]
               + [r["wood_until_frame"] for r in wood if "wood_until_frame" in r]
               + [timeline.frame_at(r["rebuild"]) for r in wood
                  if fire_ruined(r) and r.get("rebuild") is not None])
    width = round(window_s * timeline.fps)
    frames = list(range(round(timeline.effect_frames(fire)[0]),
                        round(min(last + width, timeline.frame_end)) + 1))
    if len(frames) <= width:
        return None
    burns = burn_clock(timeline, frames, [(r["burn_from"], r["gone_from"]) for r in rows
                                          if r.get("burn_from") is not None], tail=SMOKE_TAIL)
    shares = tile_roof_shares(timeline, rows, frames, burns)
    return max((shares[i + width] - shares[i], float(frames[i]))
               for i in range(len(frames) - width))


def burn_clock(timeline, frames: list[int], houses: list[tuple[float, float]], *,
               tail: float) -> list[float]:
    """Az égő házak órája (évben) kockánként – a Blender ezt kulcsolja a lángok „Year”
    bemenetére (effects.build_burning). k14, #59 (kritika-k13 P2-4: a láng az évszámot követte,
    a fejezet megállójában 6,5 s-ig állókép volt, majd 0,2 s alatt kialudt): a gyújtó effekt
    ablakában a kockákkal egyenletesen halad, utána FIRE_OUT_S alatt a leglassabb ház (`houses`:
    (burn_from, gone) évek) füstjének végéig (`tail` az égés idejéhez mérve) fut ki; azon kívül
    az évszám (és sosem visszafelé)."""
    from .war import burns_houses

    out = [timeline.year_at(f) for f in frames]
    for e in timeline.effects:
        if not burns_houses(e) or not timeline.keys[0][1] <= e.year <= timeline.keys[-1][1]:
            continue
        start, end, y_s, y_e = fire_clock_span(timeline, e)
        finish = max((g + tail * (g - b) for b, g in fire_houses(timeline, e, houses)),
                     default=y_e)
        stop = end + FIRE_OUT_S * timeline.fps
        for k, f in enumerate(frames):
            if (start <= f <= end and end > start) or end < f <= stop:
                out[k] = fire_clock_year(timeline, e, f, finish)
            elif stop < f <= timeline.frame_end:  # a prológusban az évszám (Google k14)
                out[k] = max(out[k], finish)
    for k in range(1, len(out)):  # a kifutás után az évszám utoléri: ne menjen visszafelé
        out[k] = max(out[k], out[k - 1]) if frames[k] <= timeline.frame_end else out[k]
    return out


def ruin_year(year: float, burn_year: float, *, burnt: bool) -> float:
    """Az év, amely szerint a ház összedől (Grow: `gone_from`): a leégő házé a tűz órája is
    (Codex k14: a láng kialudt, a ház még állt), a kettő közül a későbbi; a többié az évszám."""
    return max(year, burn_year) if burnt else year


FIRE_CORE_AFTER_S = (1.0, 3.0)  # a csúcs után ennyi (s) között mérjük a tűz közepét (k19, #145)


def fire_core_spread(timeline, e: Effect, ruins: dict, positions: dict
                     ) -> list[tuple[float, int, float, float]]:
    """A tűz közepének mérése (k19, #145, kritika-k18 P2-5: a csúcson a közép kialudt, üres
    közepű gyűrű maradt): a lángok legnagyobb számának kockája (a csúcs) után FIRE_CORE_AFTER_S
    között kockánként (a csúcs óta eltelt s, az égő házak száma, a középponttól mért távolságuk
    szórása / átlaga, a sugár belső harmadában égők aránya). Égő ház: a Blender lángjainak óráján
    (burn_clock, SMOKE_TAIL) a gyulladás és a láng elhalása (FLAME_TAIL) között. Teli korongon a
    szórás / átlag kb. 0,35, keskeny gyűrűn 0 felé tart. `ruins`: épület → RuinTimes (ennek a
    tűznek a házai), `positions`: épület → (x, y)."""
    import statistics

    from .timeline import FLAME_TAIL, SMOKE_TAIL

    mine = {k: r for k, r in ruins.items() if r.burn_from is not None}
    start, end, _y_s, _y_e = fire_clock_span(timeline, e)
    frames = list(range(round(start), round(end + FIRE_OUT_S * timeline.fps) + 1))
    clocks = burn_clock(timeline, frames, [(r.burn_from, r.gone) for r in mine.values()],
                        tail=SMOKE_TAIL)
    burning = [[k for k, r in mine.items()
                if r.burn_from <= c <= r.gone + FLAME_TAIL * (r.gone - r.burn_from)]
               for c in clocks]
    if not mine or not any(burning):
        return []
    peak = max(range(len(frames)), key=lambda i: len(burning[i]))
    far = max(math.dist(positions[k], (e.x, e.y)) for k in mine)
    lo, hi = FIRE_CORE_AFTER_S
    out = []
    for i, f in enumerate(frames):
        dt = (f - frames[peak]) / timeline.fps
        if not lo <= dt <= hi or len(burning[i]) < 2:
            continue
        rs = [math.dist(positions[k], (e.x, e.y)) for k in burning[i]]
        out.append((dt, len(rs), statistics.pstdev(rs) / max(statistics.mean(rs), 1e-9),
                    sum(r < far / 3 for r in rs) / len(rs)))
    return out
