"""A mocsár és a lecsapolása (Székesfehérvár k2, #425): a `marsh` effekt a terepet a vízszint és
a mocsár szintje (`level`, a tengerszint feletti magasság, túlzás nélkül) között nádas-vizes
színűre festi; a lecsapolás évei alatt (`year` → `year + years`) a mocsár felszíne a vízszintig
süllyed – előbb a magasabb, szárazabb szélek száradnak ki, végül a legmélyebb foltok –, a végén
el is halványul. Az effekt előtt (a film elején, és a visszatekerésben az évével visszafelé) a
mocsár teljes.

A meglévő árvíz-logika párja (citylapse.flood): az iszap (`mud_band`) a terep színét a vízszint
fölötti sávban keveri, ez ugyanazt teszi időben változó felső éllel. A terep shadere
(blender/scenekit/terrain.add_marsh) a közös képletet (formulas.marsh_band) és az itt számolt
kulcsokat (marsh_keys) használja, a render előtti ellenőrzés (plan_check.check_marsh) a
marsh_state-et és a wet_shares-t: a mocsár egy kockán nem tűnik el, és a lecsapolás alatt a képen
van.

Források (Székesfehérvár): docs/kutatas-szekesfehervar-terkepek.md – a Sárrét kb. 103–107 m, a
Belváros 111–118 m; a mocsár a 106–108 m-es szintvonal alatt; a lecsapolás 1771–1840, 1857–64-re
rét.
"""

import bisect
import math

from .interp import smoothstep
from .terrain import exaggerate  # a túlzott terep képlete (HeightGrid.exaggerated is ezt)

MARSH_EDGE_M = 0.8  # a mocsár széle (túlzott m) ennyi alatt lágyul el, mint az iszapé (flood)
MARSH_REACH_EDGE_M = 1500.0  # a `radius`-on túl ennyi alatt fogy el (a távoli síkság nem mocsár)
MARSH_FADE_SHARE = 0.3  # a lecsapolás utolsó ennyi részében a maradék foltok el is halványulnak
MARSH_KEY_STEP = 6  # a változó szakasz kulcsai legalább ennyi kockánként
# lineáris színek: a nádas (olajzöld-barna) és a nyílt vízfoltok (sötét, kékes)
MARSH_REED_RGB = (0.115, 0.125, 0.055)
MARSH_POOL_RGB = (0.035, 0.065, 0.075)
MARSH_POOL_SHARE = 0.45  # a zajminta ennyi része nyílt víz (a többi nádas)
MARSH_POOL_SCALE = 0.004  # a vízfoltok zajának mérete (1/m: kb. 250 m-es foltok)
MARSH_POOL_ROUGHNESS = 0.2  # a vízfolt fényes (a fű érdes)
# k7 (#496, kritika-szekesfehervar-k6 P3-4: a világoskék tavak a sötétkék mocsár mellett kétféle
# víznek hatottak): a mocsár köré eső meder (a vízmaszk) színe a mocsár erejével és kiterjedésével
# (formulas.marsh_lake) ennyire közelít a nyílt vízfolt színéhez (MARSH_POOL_RGB); a lecsapolás után
# a tó visszakapja a saját színét. k8 (#503, kritika-szekesfehervar-k7 P3-1: a visszapörgetésben a
# mai halastó és a tókörvonalak 4:06–4:12 között átlátszottak a mocsáron, a régi tavak alakja
# világosabb foltként maradt): 0,9 → 1 (a maradék 10% világoskék körvonalat rajzolt), és a tó nem
# a mocsár erejével, hanem a saját, előre futó órájával (lake_keys) sötétedik: MARSH_LAKE_LEAD_S-mel
# azelőtt veszi fel a vízfolt színét, hogy a mocsár (MARSH_LAKE_ON erő) megjelenne, és ugyanennyivel
# a lecsapolás vége után kapja vissza a sajátját. A kiterjedése (mud_reach) sem fogy: a sugáron túli
# tó a kép szélén világos sávot hagyott (5916)
MARSH_LAKE_TINT = 1.0
MARSH_LAKE_LEAD_S = 1.5
MARSH_LAKE_ON = 0.01
# k9 (#508, Codex k8 P2: a térbeli hatótáv helyett 1,0 a landcover-maszk minden tavát színezte):
# a tó a mocsár sugarán túl még egy többlettávig teljes erővel veszi fel a vízfolt színét, onnan
# MARSH_REACH_EDGE_M alatt fogy el (lake_reach; a terep-shader ugyanezt a formulas.mud_reach-csel).
# k10 (#514, Codex k9 P2, marsh.py:53: a közös 4500 m Szfv-specifikus volt): a többlet és az
# előfutás az effekt saját, ellenőrzött paramétere (config._check_marsh, MARSH_LAKE_PARAMS);
# nélküle a tó csak a mocsár sugarán belül, MARSH_LAKE_LEAD_S-mel előbb sötétedik. Szfv (#511,
# kritika-szekesfehervar-k9 P2-1: 1804-ben világoskék, mozaikos tó a jobb szélen; a felhős
# próbán a vízmaszk Velencei-tava, 4,1–14,5 km-re a mocsár sugarán túl): a konfigban
# k11 (#516, kritika-szekesfehervar-k10 P1-1: 4:04,7–4:05,6 között a Velencei-tavon egy-egy kockára
# csíkos világoskék minta villant; a jelölt felhős próba szerint a 25–34 km-es képeken a sötétre
# színezett meder és alatta 2,7 m-rel a világos vízsík z-fightingja): a mocsár csak a saját tavait
# színezi – a vízmaszk azon összefüggő tavait, amelyek egészükben a mocsár sugarán (+
# `params.lake_reach_m`, alapból 0) belül vannak (marsh_lake_cover). A természetes, a mocsáron túl
# is nyúló tó (a Velencei-tó: 12,6–20,9 km a mocsár közepétől) a saját színén marad, hacsak a
# `params.lake_rings` nem a mocsáréhoz sorolja (Szfv k12, #528c: a tó egy színnel sötétedik). A
# színezett tó alatt a vízsík is ugyanazt a színt kapja (terrain.add_lake_tint: egy víz, két
# felület, egy szín – a mélységpuffer pontatlanságán nem villan át semmi).
# Szfv k12 (#529, Codex k11 marsh.py:118: a Velencei-tó tagsága a rács összefüggőségén múlt – egy
# átlós kapcsolat egy kifutó patakkal a belső tavat is kizárta volna): `params.lake_rings`
# (konfigban {lat, lon, radius, member} körök, a jelenetben [x, y, r, member]) a tavak tagsága
# konfigból: a kör vizes pixelei a mocsáréi (member igaz) vagy sosem azok (hamis), és az
# összefüggőség-keresés nem lép át rajtuk
# Szfv k13 (#532/2, kritika-szekesfehervar-k12 P3-2: a Velencei-tó már 1966 és 1946 között szürkült,
# amikor biztosan nyílt víz volt): `params.lake_open_until` (év) – eddig az évig a tó a saját színén
# marad (plan_check „a tó nyílt víz a 20. században”)
# Szfv k14 (#537, Codex k13 P2, event_checks.py:547): `params.lake_screen_s` (s) – a „nincs
# világoskék tó a mocsár előtt” sávja (plan_check MARSH_LAKE_SCREEN_S, közösen 1,25 s) ennél a
# mocsárnál rövidebb; csak `lake_open_until`-lal együtt (a nyílt tó éve és a mocsár visszatérése
# közti idő az ok), és legfeljebb a közös sáv
MARSH_LAKE_SCREEN_S = 1.25
# Szfv k15 (#541, Codex k14 config.py:885): a felülírt sáv legalább ennyi (a plan_check
# MARSH_LAKE_SCREEN_STEP-es mintavételén legalább két minta, 24 fps-en 6 kocka)
MARSH_LAKE_SCREEN_MIN_S = 0.25
# Szfv k15 (#540, kritika-szekesfehervar-k14 P3: a tó világoskékje 10 kocka alatt fogyott el – a
# k14-es felhős próbán a látható kék vízpixel a tó órájának 0–0,43-as sávjában tűnik el, 0,053-nál
# 898, 0,167-nél 511, 0,28-nál 86, 0,43-nál 5): a lake_values rámpája térdes – az óra
# MARSH_LAKE_KNEE alatti (világos, a képen kék) részére jut az előfutás MARSH_LAKE_KNEE_SHARE része,
# a sötét rész meredekebb (legfeljebb a plan_check MARSH_LAKE_STEP_MAX-a: 0,5 / (0,44 · 1,15 s) =
# 0,99/s). A sötét rész (1 → 0,5) 12,1 kocka – a „nincs világoskék tó a mocsár előtt” 0,5 s-os
# sávja (12 kocka) elfér –, a kék sáv (plan_check MARSH_LAKE_BLUE) 10,3 helyett 12,1 kocka (Szfv,
# lake_lead_s 1,15 s; plan_check „a tó kékje nem villan el”)
MARSH_LAKE_KNEE = 0.5
MARSH_LAKE_KNEE_SHARE = 0.56
# Szfv k16 (#557, Codex k15 event_checks.py:781): `params.lake_blue` [alsó, felső] – a tó órájának
# az a sávja, amelyben a képen kék a tó (a kész képen mérve: tools/probe_frames.py --lake-blue);
# a plan_check „a tó kékje nem villan el” ezzel mér, a közös becslés (MARSH_LAKE_BLUE) helyett
MARSH_LAKE_PARAMS = ("lake_reach_m", "lake_lead_s", "lake_rings", "lake_open_until",
                     "lake_screen_s", "lake_blue")


def _lake_param(e, key: str, default: float) -> float:
    return float((getattr(e, "params", None) or {}).get(key, default))


def lake_extra_m(e) -> float:
    """A mocsár tavainak többlettávja a sugáron túl (m; `params.lake_reach_m`, alapból 0): az a tó
    a mocsáré, amely egészében a sugár + ennyi távolságon belül van (marsh_lake_cover)."""
    return _lake_param(e, "lake_reach_m", 0.0)


def lake_rings(e) -> list[tuple[float, float, float, bool]]:
    """A konfigban megadott tavak körei (x, y, r m-ben, a mocsáré-e) – a `params.lake_rings`
    jelenetbeli alakja (scene.resolve_effects vetíti a konfig {lat, lon, radius, member} köreit)."""
    rings = (getattr(e, "params", None) or {}).get("lake_rings") or []
    return [(float(x), float(y), float(r), bool(m)) for x, y, r, m in rings]


def lake_open_until(e) -> float | None:
    """Szfv k13 (#532/2): az év, ameddig a tó a saját színén marad (`params.lake_open_until`),
    vagy None (nem mérjük)."""
    v = (getattr(e, "params", None) or {}).get("lake_open_until")
    return None if v is None else float(v)


def lake_screen_s(e, default: float) -> float:
    """Szfv k14 (#537): a visszapörgetés mocsár előtti sávja, amelyben világoskék mocsári tó nem
    látszhat (s; a `params.lake_screen_s`, alapból a plan_check közös `default`-ja)."""
    return _lake_param(e, "lake_screen_s", default)


def lake_blue(e, default: tuple[float, float]) -> tuple[float, float]:
    """Szfv k16 (#557): a tó órájának képen kék sávja (`params.lake_blue`, a kész képen mért
    kalibráció; alapból a plan_check közös becslése, `default`)."""
    v = (getattr(e, "params", None) or {}).get("lake_blue")
    return default if v is None else (float(v[0]), float(v[1]))


def lake_lead_s(e) -> float:
    """A tó órájának előfutása (s; a `params.lake_lead_s`, alapból MARSH_LAKE_LEAD_S)."""
    return _lake_param(e, "lake_lead_s", MARSH_LAKE_LEAD_S)


_LAKE_COVER_CACHE: dict = {}


def marsh_lake_cover(e, red, size: tuple[int, int], extent, *, top_down: bool) -> list[float]:
    """k11 (#516): a mocsár tavainak lefedettsége a vízmaszk (`red`: pixelenként 0..1 vagy 0..255,
    sorfolytonosan; `top_down`: az első sor az északi – PNG –, különben a déli – Blender) rácsán:
    a nem nulla pixelek 8-szomszédos összefüggő foltjai közül azoké, amelyeknek minden
    pixelközéppontja a mocsár közepétől legfeljebb a sugár + lake_extra_m(e) távolságra van, a
    többi 0; a lake_rings(e) köreiben a tagság a konfigé (Szfv k12, #529). Ugyanazt adja a
    Blendernek (a meder és a vízsík színezése) és a plan_checknek."""
    w, h = size
    x0, y0, x1, y1 = extent
    reach = e.radius + lake_extra_m(e)
    rings = lake_rings(e)
    key = (id(red), w, h, tuple(extent), top_down, e.x, e.y, reach, tuple(rings))
    got = _LAKE_COVER_CACHE.get(key)
    if got is not None and got[0] is red:
        return got[1]
    px, py = (x1 - x0) / w, (y1 - y0) / h
    wet = bytearray(w * h)
    for k, v in enumerate(red):
        if v > 0:
            wet[k] = 1
    out = [0.0] * (w * h)
    for rx, ry, rr, member in rings:  # Szfv k12 (#529): a kör pixeleinek tagsága konfigból
        for j in range(h):
            cy = (y1 - (j + 0.5) * py) if top_down else (y0 + (j + 0.5) * py)
            if abs(cy - ry) > rr:
                continue
            for i in range(w):
                k = j * w + i
                if wet[k] and math.hypot(x0 + (i + 0.5) * px - rx, cy - ry) <= rr:
                    wet[k] = 0
                    out[k] = float(red[k]) if member else 0.0
    seen = bytearray(w * h)
    r2 = reach * reach
    k = wet.find(1)
    while k != -1:
        if not seen[k]:
            seen[k] = 1
            comp, stack, inside = [], [k], True
            while stack:
                p = stack.pop()
                comp.append(p)
                j, i = divmod(p, w)
                cx = x0 + (i + 0.5) * px
                cy = (y1 - (j + 0.5) * py) if top_down else (y0 + (j + 0.5) * py)
                if inside and (cx - e.x) ** 2 + (cy - e.y) ** 2 > r2:
                    inside = False
                for jj in (j - 1, j, j + 1):
                    if 0 <= jj < h:
                        for ii in (i - 1, i, i + 1):
                            q = jj * w + ii
                            if 0 <= ii < w and wet[q] and not seen[q]:
                                seen[q] = 1
                                stack.append(q)
            if inside:
                for p in comp:
                    out[p] = float(red[p])
        k = wet.find(1, k + 1)
    if len(_LAKE_COVER_CACHE) > 4:
        _LAKE_COVER_CACHE.clear()
    _LAKE_COVER_CACHE[key] = (red, out)
    return out


# k5 (#476, kritika-szekesfehervar-k4 P1-2: a 34 km-es visszapörgetésen a 250 m-es vízfoltok 5–15
# px-es szemcsés mintává zsugorodtak): a kamerától ennyi (m) távolság között a foltminta összefüggő
# vízzé olvad (formulas.marsh_pool_far), mielőtt a foltok a képen MARSH_POOL_MIN_PX alá esnek
# k6 (#485, kritika-szekesfehervar-k5 P1-2: a 6–11 km-es átmeneti sávban a minta 42–78 px-es
# foltokra esett szét, 25%-on finom pöttyözés; Fowler k5 P3-3: a FAR és a MIN_PX egymástól
# függetlenül volt beégetve): az összeolvadás sávja a folt képi méretéből jön (pool_band): a `far`
# az a látótáv, ahol egy folt MARSH_POOL_MIN_PX széles a formátum képszélességén és a jelenet
# lencséjével, a `near` ennek MARSH_POOL_NEAR_SHARE-szerese. A 35 mm-es lencsén és a fekvő
# formátum képszélességén (1920 px) kb. 2,9–5,8 km (a k5-ben 6–11 km volt).
MARSH_POOL_MIN_PX = 80.0  # egy vízfolt (1 / MARSH_POOL_SCALE) legalább ennyi px a kész képen
MARSH_POOL_NEAR_SHARE = 0.5
POOL_MERGED = 0.999  # a pool_far ennyitől számít összefüggő víznek (a check mércéje)
SENSOR_MM = 36.0  # a kamera alapérzékelője (screen_motion.project: a hosszabb képoldalra)


# k5 (#478, kritika-szekesfehervar-k4 P2-2: a nyitóképen a palánkvár száraz réten állt, a víz csak
# a kép bal harmadában): a `marsh.island` a sziget körüli gyűrűben magasabb felső élt ad (a 972–1700
# közti térképeken „a vár körül 300–700 m-es mocsár- és vízgyűrű”); a gyűrű széle ennyi alatt
# (m) fogy el
ISLAND_EDGE_M = 300.0
# k6 (#484, kritika-szekesfehervar-k5 P1-1: 1423–1654 között házak álltak a vízben): a házak körül
# ennyi (m) széles sáv száraz marad, amíg a ház áll – a házcsoportok kis szigeteken (a kritika 15–25
# m-t kért); a scene.marsh_dry_layer rajzolja, a terrain.add_marsh vágja ki vele a mocsarat
MARSH_DRY_M = 20.0


# k6 (#485, kritika-szekesfehervar-k5 P1-2: a visszapörgetésben a mocsár 1840 → 1700 kb. 0,7 s
# alatt tért vissza, a tó erőssége 5 kocka alatt 0 → 1 – a képen egy kockán megjelenő tó): a
# visszatekerésben a mocsár ideje (marsh_year) legfeljebb ekkora sebességgel fut vissza, hogy a
# lecsapolás (`years`) visszafelé legalább MARSH_RETURN_S filmmásodperc legyen
MARSH_RETURN_S = 4.5
_YEARS_CACHE: dict = {}


# k7 (#491, kritika-szekesfehervar-k6 P2-1: a visszapörgetésben a mocsár pontmintás áttűnéssel jött
# vissza, 4:13–4:16 között világos pöttyökkel): a mocsár felső élét nem a nyers terep (30 m-es
# rács, a síkságon ±0,3 m-es mikrodomborzat) metszi, hanem a mocsár domborzata (marsh_relief): a
# terep a víztől (a vízszint alatti pontoktól) feltöltve – egy mélyedés csak akkor telik meg, ha a
# víz a part felől odaér (priority flood) –, majd MARSH_RELIEF_BLUR_M sugarú dobozszűrővel
# MARSH_RELIEF_PASSES-ször simítva, hogy a néhány rácspontnyi dombok és gödrök ne adjanak
# pöttyöket. A szint emelkedésével a víz így a partoktól összefüggően terjed.
MARSH_RELIEF_BLUR_M = 120.0
MARSH_RELIEF_PASSES = 3
MARSH_RELIEF_RAISE_M = 0.5
# k9 (#508): a sziget körüli korlát (ISLAND_EDGE_M-ig teljes) ennyi méteren cseng le
MARSH_RELIEF_FADE_M = 600.0


def relief_raise_weight(dist: float, radius: float) -> float:
    """A MARSH_RELIEF_RAISE_M-korlát súlya a sziget közepétől `dist` méterre: 1 a sugár +
    ISLAND_EDGE_M-en belül, onnan MARSH_RELIEF_FADE_M alatt smoothstep-pel 0 (k9 #508)."""
    t = (dist - radius - ISLAND_EDGE_M) / MARSH_RELIEF_FADE_M
    t = min(max(t, 0.0), 1.0)
    return 1.0 - t * t * (3.0 - 2.0 * t)
# … és a lecsapolás alatt a felső él nem a vízszintig süllyed, csak ennyivel (m, túlzás nélkül)
# fölé: a vízszint közelében a víz csak a partok mentén, keskeny, szakadozott sávban állna (a
# visszapörgetés első kockáin ez adta a pontmintát); a maradék a MARSH_FADE_SHARE alatt egyben
# halványul el, a visszatekerésben egyben jelenik meg
MARSH_FLOOR_M = 1.5
MARSH_Z_ATTR = "marsh_z"  # a terepháló pontattribútuma (túlzott m), a terrain.add_marsh olvassa
_RELIEF_CACHE: dict = {}


class Relief:
    """A mocsár domborzata (túlzás nélkül, m) a mocsár dobozában (a rács (i0, j0) pontjától w × h
    pont, sorfolytonos); a dobozon kívül nincs érték."""

    __slots__ = ("grid", "i0", "j0", "w", "h", "z")

    def __init__(self, grid, i0: int, j0: int, w: int, h: int, z: list[float]):
        self.grid, self.i0, self.j0, self.w, self.h, self.z = grid, i0, j0, w, h, z

    def at(self, i: int, j: int) -> float | None:
        """A rács (i, j) pontjában (a teljes rács indexeivel), a dobozon kívül None."""
        a, b = i - self.i0, j - self.j0
        return self.z[b * self.w + a] if 0 <= a < self.w and 0 <= b < self.h else None

    def sample(self, x: float, y: float) -> float | None:
        """Bilineárisan az (x, y) helyen (mint a terepháló attribútuma), a dobozon kívül None."""
        g = self.grid
        fx, fy = (x - g.x0) / g.step - self.i0, (y - g.y0) / g.step - self.j0
        if not (0.0 <= fx <= self.w - 1 and 0.0 <= fy <= self.h - 1):
            return None
        a, b = min(int(fx), self.w - 2), min(int(fy), self.h - 2)
        tx, ty = fx - a, fy - b
        z, k = self.z, b * self.w + a
        bottom = z[k] * (1 - tx) + z[k + 1] * tx
        top = z[k + self.w] * (1 - tx) + z[k + self.w + 1] * tx
        return bottom * (1 - ty) + top * ty


def _box_blur(z: list[float], w: int, h: int, r: int) -> list[float]:
    """Dobozszűrő (2r + 1 széles, a szélen a dobozon belüli átlag) soronként, majd oszloponként."""
    def line(vals: list[float]) -> list[float]:
        n, pre = len(vals), [0.0]
        for v in vals:
            pre.append(pre[-1] + v)
        return [(pre[min(n, k + r + 1)] - pre[max(0, k - r)]) / (min(n, k + r + 1) - max(0, k - r))
                for k in range(n)]
    rows = [v for j in range(h) for v in line(z[j * w:(j + 1) * w])]
    cols = [line(rows[i::w]) for i in range(w)]
    return [cols[i][j] for j in range(h) for i in range(w)]


def _flood_fill(z: list[float], w: int, h: int, water_level: float) -> list[float]:
    """Priority flood: minden pont értéke a vízszint alatti pontokból (a „partról”) hozzá vezető
    utak legkisebb legmagasabb pontja – a mélyedés így csak a kifolyási szintjén telik meg. Víz
    nélkül (vagy az elérhetetlen pontokon) a nyers magasság."""
    import heapq

    out = [math.inf] * (w * h)
    heap = [(v, k) for k, v in enumerate(z) if v <= water_level]
    for v, k in heap:
        out[k] = v
    heapq.heapify(heap)
    while heap:
        v, k = heapq.heappop(heap)
        if v > out[k]:
            continue
        i, j = k % w, k // w
        for n in ((k - 1) if i > 0 else -1, (k + 1) if i < w - 1 else -1,
                  (k - w) if j > 0 else -1, (k + w) if j < h - 1 else -1):
            if n >= 0:
                nv = max(v, z[n])
                if nv < out[n]:
                    out[n] = nv
                    heapq.heappush(heap, (nv, n))
    return [z[k] if math.isinf(v) else v for k, v in enumerate(out)]


def marsh_relief(grid, water_level: float, e, exaggeration: float) -> Relief:
    """A mocsár domborzata (k7 #491) a `grid` (a túlzott terep, mint a Blenderé és a plan_checké)
    mocsárdobozában: a sugár, a MARSH_REACH_EDGE_M-es elfogyás és a szűrő sugara. Túlzás nélkül
    feltöltve (_flood_fill), majd simítva (_box_blur); a vízszint alatti pontok nyersen maradnak
    (a meder a mederé). Gyorsítótárazva (a rács és az effekt szerint)."""
    key = (id(grid), e.x, e.y, e.radius, water_level, exaggeration)
    got = _RELIEF_CACHE.get(key)
    if got is not None and got.grid is grid:
        return got
    reach = e.radius + MARSH_REACH_EDGE_M + MARSH_RELIEF_BLUR_M * MARSH_RELIEF_PASSES
    i0, i1 = (max(0, min(grid.nx, int((e.x + s * reach - grid.x0) / grid.step) + (s > 0)))
              for s in (-1, 1))
    j0, j1 = (max(0, min(grid.ny, int((e.y + s * reach - grid.y0) / grid.step) + (s > 0)))
              for s in (-1, 1))
    w, h = i1 - i0, j1 - j0
    k = exaggeration or 1.0
    raw = [water_level + (grid.z[j * grid.nx + i] - water_level) / k
           for j in range(j0, j1) for i in range(i0, i1)]
    z = _flood_fill(raw, w, h, water_level)
    r = max(1, round(MARSH_RELIEF_BLUR_M / grid.step))
    filled = z
    for _ in range(MARSH_RELIEF_PASSES):
        z = _box_blur(z, w, h, r)
    # k8 (#504): a simítás a mélyedést legfeljebb MARSH_RELIEF_RAISE_M-rel emeli a feltöltött szint
    # fölé (a k7-ben a palánk körüli alacsony rét a dombok mellett szárazra emelkedett)
    # k9 (#508, Codex k8 P2): a korlát a sugáron túl MARSH_RELIEF_FADE_M alatt simán (smoothstep)
    # cseng le – a hirtelen vége látható gyűrűt rajzolt a domborzatba (relief_raise_weight)
    if (isl := getattr(e, "island", None)) and math.isfinite(MARSH_RELIEF_RAISE_M):
        for b in range(h):
            y = grid.y0 + (j0 + b) * grid.step
            for a in range(w):
                x = grid.x0 + (i0 + a) * grid.step
                n = b * w + a
                wgt = relief_raise_weight(math.hypot(x - isl["x"], y - isl["y"]), isl["radius"])
                if wgt > 0.0:
                    capped = min(z[n], filled[n] + MARSH_RELIEF_RAISE_M)
                    z[n] = z[n] + (capped - z[n]) * wgt
    z = [v if rv > water_level else rv for v, rv in zip(z, raw, strict=True)]
    rel = Relief(grid, i0, j0, w, h, z)
    if len(_RELIEF_CACHE) > 4:
        _RELIEF_CACHE.clear()
    _RELIEF_CACHE[key] = rel
    return rel


def raw_relief(grid, water_level: float, e, exaggeration: float) -> Relief:
    """A marsh_relief dobozában a nyers terep (túlzás nélkül), feltöltés és simítás nélkül – a k6
    állapota, a mérés (tools/marsh_measure.py speckles --raw) és a teszt összevetéséhez."""
    rel = marsh_relief(grid, water_level, e, exaggeration)
    k = exaggeration or 1.0
    z = [water_level + (grid.z[j * grid.nx + i] - water_level) / k
         for j in range(rel.j0, rel.j0 + rel.h) for i in range(rel.i0, rel.i0 + rel.w)]
    return Relief(grid, rel.i0, rel.j0, rel.w, rel.h, z)


def relief_attribute(grid, water_level: float, e, exaggeration: float) -> list[float]:
    """A terepháló MARSH_Z_ATTR attribútuma (túlzott m, a rács pontjainak sorrendjében): a dobozban
    a marsh_relief túlozva, kívül a rács magassága (ott a mocsár úgyis elfogy)."""
    rel = marsh_relief(grid, water_level, e, exaggeration)
    out = list(grid.z)
    for b in range(rel.h):
        row = (rel.j0 + b) * grid.nx + rel.i0
        for a in range(rel.w):
            out[row + a] = exaggerate(rel.z[b * rel.w + a], water_level, exaggeration)
    return out


def marsh_years(timeline, e) -> list[float]:
    """A mocsár „éve” (a marsh_state, island_extra bemenete) a film és a visszatekerés minden
    kockáján (frame_start-tól): a filmben az év; a visszatekerésben az év, de a visszafelé futása
    kockánként legfeljebb `years / (MARSH_RETURN_S · fps)` év (a lecsapolás vége, `year + years`
    fölött az állapot állandó, oda ugorhat) – a mocsár és a sziget gyűrűje fokozatosan úszik
    vissza. Az évet nem kell utolérnie: a gyűrű előtti években a mocsár állandó. A shader kulcsai
    (marsh_keys, island_keys) és a plan_check ugyanezt használják."""
    got = _YEARS_CACHE.get((id(timeline), id(e)))
    if got is not None and got[0] is timeline and got[1] is e:
        return got[2]
    rate = e.years / (MARSH_RETURN_S * timeline.fps)
    end = e.year + e.years  # e fölött a mocsár állapota állandó: oda ugorhat
    out, prev = [], None
    for f in range(timeline.frame_start, timeline.last_frame + 1):
        y = timeline.year_at(f)
        if f > timeline.frame_end and prev is not None:
            y = max(y, min(prev, end) - rate)
        out.append(y)
        prev = y
    if len(_YEARS_CACHE) > 16:
        _YEARS_CACHE.clear()
    _YEARS_CACHE[(id(timeline), id(e))] = (timeline, e, out)
    return out


def return_span(timeline, e, years: list[float] | None = None) -> tuple[int, int] | None:
    """A visszatekerés (frame_end után) kockái, ahol a mocsár visszatér: az első, ahol a mocsár
    éve (marsh_years, vagy a megadott `years` a frame_start-tól) a lecsapolás vége (`year +
    years`) alá ér, és az első, ahol a lecsapolás kezdete (`year`) alá; None, ha a visszatekerés
    valamelyiket nem éri el. A kritikus-render sűrű ablaka (tools/cloud_critic_frames.py) és a
    plan_check (check_marsh) mércéje."""
    years = marsh_years(timeline, e) if years is None else years
    start = timeline.frame_end + 1 - timeline.frame_start
    pro = [(timeline.frame_start + k, y) for k, y in enumerate(years) if k >= start]
    a = next((f for f, y in pro if y <= e.year + e.years), None)
    b = next((f for f, y in pro if y <= e.year), None)
    return None if a is None or b is None else (a, b)


# k8 (#500, kritika-szekesfehervar-k7 P2-3: 4:12-ről 4:13-ra a sima tó egy másodperc alatt
# barna–kék foltmintára vált – két mocsárkép): a foltminta a látótávtól függ
# (formulas.marsh_pool_far,
# `pool_band`), és a visszapörgetésben a kamera fél másodperc alatt ér a távoli sávból a közelibe. A
# mocsár visszatérésétől a film végéig a minta ereje (a kép közepének látótávján) legfeljebb
# 1 / MARSH_PATTERN_RAMP_S-mal változik másodpercenként: a sima tó fokozatosan kapja meg a mintát.
# A terep-shader a mintát egy kulcsolt kapuval szorozza (terrain.POOL_GATE_NODE).
MARSH_PATTERN_RAMP_S = 2.5
MARSH_PATTERN_STEP_MAX = 0.5  # a check_marsh_pattern határa: ennyi változás 1 s alatt
# k11 (#517, kritika-szekesfehervar-k10 P2-1: a 966-os zárókép szürkéskék, ködös sík lett, a
# víz/nedves arány 21,6% → 36,3%; Codex k10 P2, marsh.py:331): a k10-es záró korlát
# (MARSH_RETURN_PATTERN_MAX = 0,45) megszűnt – a zárás a nyitás tükre: a visszatérés után a
# foltminta ugyanazzal a kóddal (pattern_strength) és erővel áll elő, mint a nyitáson, csak a
# MARSH_PATTERN_RAMP_S-es felfutás korlátozza (plan_check „a zárás a nyitás tükre”)


def pattern_strength(dist: float, band: tuple[float, float]) -> float:
    """A foltminta ereje (0: összefüggő víz, 1: teljes minta) `dist` látótávon: a
    formulas.marsh_pool_far átmenetének ellentettje (a `pool` vízfolt-értéktől függetlenül)."""
    near, far = band
    t = min(max((dist - near) / max(far - near, 1e-9), 0.0), 1.0)
    return 1.0 - t * t * (3.0 - 2.0 * t)


def pattern_gate(timeline, e, track, band: tuple[float, float]) -> dict[int, tuple[float, float]]:
    """kocka → (a minta ereje a kép közepén, kapu 0..1): a kamera (`track`: CameraKey-ek)
    célpontjának látótávján (pattern_strength). A mocsár visszatérésétől (return_span) a film
    végéig a kapuzott erő (erő · kapu) kockánként legfeljebb 1 / (MARSH_PATTERN_RAMP_S · fps)-sel
    változik (k11 #517: felső korlát nélkül, a nyitás erejéig); máshol a kapu 1. A
    terep-shader és a plan_check (check_marsh_pattern, check_marsh_mirror) ezt olvassa."""
    import math

    keys = sorted(((k.frame, k) for k in track), key=lambda fk: fk[0])
    span = return_span(timeline, e)
    rate = 1.0 / (MARSH_PATTERN_RAMP_S * timeline.fps)
    out: dict[int, tuple[float, float]] = {}
    eff = None
    closing = getattr(timeline, "is_closing", None)
    for f, k in keys:
        if closing is not None and closing(f):
            # a saját záró visszatekerés (#547) a prológus idejében értékelődik ki, nem a
            # prológus után folytatódik: a kapu állapota nem lép át rá
            continue
        w = pattern_strength(math.dist(k.location, k.target), band)
        if span is None or f < span[0]:
            out[f] = (w, 1.0)
            continue
        target = w
        eff = target if eff is None else eff
        eff = min(max(target, eff - rate), eff + rate)
        out[f] = (w, min(eff / w, 1.0) if w > 1e-6 else 1.0)
        eff = w * out[f][1]
    return out


def marsh_year(timeline, e, frame: int) -> float:
    """A marsh_years értéke a `frame` kockán (a tartományon kívül az év)."""
    k = round(frame) - timeline.frame_start
    years = marsh_years(timeline, e)
    return years[k] if 0 <= k < len(years) else timeline.year_at(frame)


def marsh_effects(timeline) -> list:
    """Az idővonal `marsh` effektjei (legfeljebb egy: config.validate_config)."""
    return [e for e in timeline.effects if e.kind == "marsh"]


def marsh_floor(e, water_level: float) -> float:
    """A lecsapolás alatt a felső él eddig süllyed (k7 #491): a vízszint + MARSH_FLOOR_M, legfeljebb
    a mocsár szintje."""
    return min(water_level + MARSH_FLOOR_M, e.level)


def marsh_state(e, year: float, water_level: float) -> tuple[float, float]:
    """(a mocsár felső széle m-ben túlzás nélkül, az ereje 0..1) az évben: az effekt előtt a
    `level` és 1; a lecsapolás alatt a felső él a marsh_floor-ig süllyed (smoothstep), az utolsó
    MARSH_FADE_SHARE részben az erő is 0-ra fogy; utána (vízszint, 0)."""
    p = (year - e.year) / e.years
    if p <= 0:
        return e.level, 1.0
    if p >= 1:
        return water_level, 0.0
    top = e.level - (e.level - marsh_floor(e, water_level)) * smoothstep(p)
    fade = smoothstep(min(max((p - (1 - MARSH_FADE_SHARE)) / MARSH_FADE_SHARE, 0.0), 1.0))
    return top, 1.0 - fade


def marsh_keys(timeline, e, water_level: float, exaggeration: float
               ) -> list[tuple[int, float, float]]:
    """(kocka, a felső él a túlzott terepen, erő) kulcsok a film és a visszatekerés kockáin
    (a prológusban az év visszafelé fut: a mocsár visszatér). Az állandó szakaszok két végén és
    a változó szakasz alatt legalább MARSH_KEY_STEP kockánként van kulcs."""
    frames = range(timeline.frame_start, timeline.last_frame + 1)
    vals = []
    for year in marsh_years(timeline, e):  # k6 (#485): a visszatekerésben lassítva
        top, amount = marsh_state(e, year, water_level)
        vals.append((round(exaggerate(top, water_level, exaggeration), 3), round(amount, 4)))
    return [(f, *v) for f, v in _thin_keys(frames, vals)]


def lake_values(timeline, e, water_level: float) -> list[float]:
    """A tó órája (k8 #503) a film és a visszatekerés minden kockáján (frame_start-tól): 1, ahol
    a mocsár ereje (marsh_state a marsh_years évein) legalább MARSH_LAKE_ON; onnan
    lake_lead_s(e) alatt egyenletesen 0-ra fogy, mindkét irányban – a tó előbb sötétedik,
    mint ahogy a mocsár megjelenik, és később kapja vissza a színét. Szfv k14 (#536/4,
    kritika-szekesfehervar-k13 P3-4: a tó 4:04,9–4:05,2 között 8 kocka alatt sötétedett, a
    kapcsolás hatását keltve): a k13-ig smoothstep volt – a közepén 1,5 / lead meredekséggel (a
    1910-es nyílt tó és az 1840-es mocsár közti 1,05 s-ban 0,4-et 8 kockán); a lineáris rámpa a
    legkisebb csúcsmeredekségű átmenet ugyanazon az időn (plan_check MARSH_LAKE_MIN_S). Szfv k15
    (#540): térdes rámpa (lake_ramp) – a világos, a képen kék rész lassabb."""
    on = [marsh_state(e, y, water_level)[1] >= MARSH_LAKE_ON for y in marsh_years(timeline, e)]
    lead = lake_lead_s(e) * timeline.fps  # k10 (#514): effektenként
    n, far = len(on), math.inf
    dist = [far] * n
    last = -far
    for k in range(n):  # a legközelebbi „mocsaras” kocka távolsága, két irányból
        last = k if on[k] else last
        dist[k] = k - last
    last = far
    for k in range(n - 1, -1, -1):
        last = k if on[k] else last
        dist[k] = min(dist[k], last - k)
    return [lake_ramp(min(d / lead, 1.0)) if lead > 0 else float(d == 0) for d in dist]


def lake_ramp(u: float) -> float:
    """A tó órája az előfutás `u` (0: a mocsár kockája, 1: az előfutás vége) részénél (Szfv k15,
    #540): 1-ről MARSH_LAKE_KNEE-ig az előfutás első 1 − MARSH_LAKE_KNEE_SHARE részén, onnan 0-ig a
    maradékon – folytonos, monoton, két egyenes."""
    share = MARSH_LAKE_KNEE_SHARE
    if u >= 1.0 - share:
        return MARSH_LAKE_KNEE * (1.0 - u) / share
    return 1.0 - (1.0 - MARSH_LAKE_KNEE) * u / (1.0 - share)


def lake_keys(timeline, e, water_level: float) -> list[tuple[int, float]]:
    """A tó órájának (lake_values) kulcsai (kocka, érték) a shadernek (terrain.add_marsh
    `lake_keys`), a marsh_keys ritkításával."""
    frames = range(timeline.frame_start, timeline.last_frame + 1)
    vals = [round(v, 4) for v in lake_values(timeline, e, water_level)]
    return _thin_keys(frames, vals)


def keyed_value(keys: list[tuple[int, float]], frame: float) -> float:
    """A (kocka, érték) kulcsok lineáris értéke a kockán (a végeken túl az első/utolsó)."""
    fs = [f for f, _ in keys]
    i = bisect.bisect_right(fs, frame)
    if i == 0:
        return keys[0][1]
    if i == len(keys):
        return keys[-1][1]
    (f0, v0), (f1, v1) = keys[i - 1], keys[i]
    return v0 + (v1 - v0) * (frame - f0) / (f1 - f0)


def _thin_keys(frames, vals) -> list:
    """Kulcsritkítás (Fowler k5 P2-1: a marsh_keys és az island_keys közös ciklusa): (kocka,
    érték) párok az első és az utolsó kockán, az állandó szakaszok két végén és a változó
    szakaszon legalább MARSH_KEY_STEP kockánként."""
    out, last, n = [], None, len(vals)
    for k, f in enumerate(frames):
        changed = k > 0 and vals[k] != vals[k - 1]
        nxt = k + 1 < n and vals[k + 1] != vals[k]
        if (k in (0, n - 1) or changed != nxt
                or (changed and last is not None and f - last >= MARSH_KEY_STEP)):
            out.append((f, vals[k]))
            last = f
    return out


def wet_share(e, heights, year: float, water_level: float) -> float:
    """A `heights` (a vízszint fölötti terepminták, túlzás nélkül) mekkora része mocsár az
    évben (a felső él alatt, az erővel súlyozva) – a render előtti ellenőrzés (wet_shares,
    plan_check.check_marsh) és a teszt mércéje. A sziget gyűrűjét (k5 `island`) nem számolja:
    hely nélkül a felső él mindenütt a gyűrű nélküli (Fowler k5 P3-11); a gyűrűhöz a
    wet_shares `points`-a kell."""
    return wet_shares(e, heights, [year], water_level)[0]


def wet_shares(e, heights, years, water_level: float, points=None) -> list[float]:
    """A wet_share a `years` minden évére (a magasságokat egyszer rendezi: a plan_check a film
    és a visszatekerés minden kockáján méri). k5 (#478): a `points` (a magasságok (x, y) helye)
    mellett a sziget gyűrűjébe eső pontok felső éle island_top szerint (egyenként)."""
    isl = getattr(e, "island", None)
    ring = []  # (magasság, x, y) a sziget sugarán belül: ezeknek a felső éle helyfüggő
    rest = []
    for k, h in enumerate(heights):
        if h <= water_level:
            continue
        if isl and points is not None and math.hypot(points[k][0] - isl["x"],
                                                     points[k][1] - isl["y"]) < isl["radius"]:
            ring.append((h, *points[k]))
        else:
            rest.append(h)
    land = sorted(rest)
    total = len(land) + len(ring)
    if not total:
        return [0.0 for _ in years]
    out = []
    for year in years:
        top, amount = marsh_state(e, year, water_level)
        wet = bisect.bisect_left(land, top)
        if ring:
            extra = island_extra(e, year)
            wet += sum(h < island_top(e, top, extra, x, y) for h, x, y in ring)
        out.append(amount * wet / total)
    return out


def drained_year(e, height: float, water_level: float) -> float:
    """Az év, amikor a `height` magasságú pont kiszárad (a felső él alá süllyed): a lecsapolás
    alatt a smoothstep inverze; a vízszint alatti pont soha (végtelen), a marsh_floor alatti a
    lecsapolás végén (ott az erő fogy el), a mocsár fölötti már az elején (az effekt éve). A
    sziget gyűrűjét (k5 `island`, helyfüggő felső él) nem számolja (Fowler k5 P3-11): a gyűrűben
    álló pont később szárad ki (island_extra)."""
    if height <= water_level:
        return math.inf
    if height >= e.level:
        return e.year
    floor = marsh_floor(e, water_level)
    if height <= floor:
        return e.year + e.years
    target = (e.level - height) / (e.level - floor)
    lo, hi = 0.0, 1.0
    for _ in range(40):  # felezés: a smoothstep monoton
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if smoothstep(mid) < target else (lo, mid)
    return e.year + e.years * hi


def pool_far(dist: float, *, near: float, far: float) -> float:
    """A foltminta összeolvadása (0: foltos, 1: összefüggő víz) `dist` m-es látótávon – a shader
    (terrain.add_marsh) képlete számokon (formulas.marsh_pool_far, k5 #476); a sáv a pool_band."""
    from .formulas import NUM, marsh_pool_far

    return marsh_pool_far(NUM, 0.0, dist, near=near, far=far)


def frame_half_x(lens_mm: float, aspect: float) -> float:
    """A kép vízszintes fél-szélessége 1 m-es távolságon (m) a jelenet lencséjével (Codex k5 P2:
    a blender_contract.Layout.frame_half a HUD 35 mm-es kamerájáé): az alapérzékelő a hosszabb
    képoldalra vonatkozik (screen_motion.project)."""
    half = SENSOR_MM / (2.0 * lens_mm)
    return half if aspect >= 1 else half * aspect


def pool_px(dist: float, *, width_px: int, frame_half_x: float) -> float:
    """Egy vízfolt (1 / MARSH_POOL_SCALE m) szélessége px-ben `dist` m-es látótávon (a kép
    szélessége `2 · frame_half_x · dist` m)."""
    return (1.0 / MARSH_POOL_SCALE) / (2.0 * frame_half_x * dist) * width_px


def scene_pool_band(meta: dict) -> tuple[float, float, int, float]:
    """(near, far, képszélesség px, fél-szélesség) a scene.json `meta`-jából: a formátum
    felbontása (blender_contract.layout) és a kamera `lens_mm`-je – a build_scene (a shader sávja)
    és a plan_check (check_marsh_pools) ugyanezt kapja."""
    from .blender_contract import layout

    w, h = layout(meta.get("format")).resolution
    half = frame_half_x(meta["camera"]["lens_mm"], w / h)
    return (*pool_band(w, half), w, half)


def pool_band(width_px: int, half_x: float) -> tuple[float, float]:
    """Az összeolvadás sávja (near, far) m-ben (k6 #485, Fowler k5 P3-3): a `far`-on egy folt
    pontosan MARSH_POOL_MIN_PX széles (pool_px), a `near` ennek MARSH_POOL_NEAR_SHARE-szerese –
    így a foltminta sehol sem kisebb a MIN_PX-nél, ahol még látszik."""
    far = (1.0 / MARSH_POOL_SCALE) * width_px / (2.0 * half_x * MARSH_POOL_MIN_PX)
    return far * MARSH_POOL_NEAR_SHARE, far


def island_extra(e, year: float) -> float:
    """k5 (#478): a sziget körüli mocsár felső élének többlete (m, túlzás nélkül) az évben: az
    `island.until`-ig `island.level - level`, utána `island.years` alatt (smoothstep) 0-ra fogy
    (1700–1780: „a mocsár a város É-i és K-i oldalán kertekké szárad”); sziget nélkül 0."""
    isl = getattr(e, "island", None)
    if not isl:
        return 0.0
    extra = isl["level"] - e.level
    p = (year - isl["until"]) / isl["years"]
    if p <= 0:
        return extra
    return 0.0 if p >= 1 else extra * (1.0 - smoothstep(p))


def island_top(e, top: float, extra: float, x: float, y: float) -> float:
    """A felső él (m) az (x, y) pontban: a `top` (marsh_state) és a sziget többlete (`extra`,
    island_extra) a középponttól mért távolság szerint (formulas.marsh_island_top, a shader
    képlete számokon)."""
    isl = getattr(e, "island", None)
    if not isl or extra == 0.0:
        return top
    from .formulas import NUM, marsh_island_top

    d = math.hypot(x - isl["x"], y - isl["y"])
    return marsh_island_top(NUM, top, extra, d, radius=isl["radius"], edge=ISLAND_EDGE_M)


def island_keys(timeline, e, exaggeration: float) -> list[tuple[int, float]]:
    """(kocka, a többlet a túlzott terepen) kulcsok a film és a visszatekerés kockáin, mint a
    marsh_keys (az állandó szakaszok két végén és a változó szakaszon MARSH_KEY_STEP-enként);
    sziget nélkül üres."""
    if not getattr(e, "island", None):
        return []
    frames = range(timeline.frame_start, timeline.last_frame + 1)
    vals = [round(island_extra(e, y) * exaggeration, 3) for y in marsh_years(timeline, e)]
    return _thin_keys(frames, vals)


def dry_clock_keys(timeline, code) -> list[tuple[int, float]]:
    """k6 (#484): a száraz perem órája (kocka, a talajréteg kódjának értéke) a film és a
    visszatekerés minden kockáján – landuse.layer_clock a visszatekerés töröttvonala (RewindTail)
    nélkül, hogy a perem a házzal (timeline.upright, az év szerint) együtt álljon és tűnjön el
    (a terrain.add_marsh kulcsai, a plan_check._marsh_dry mércéje)."""
    from .landuse import layer_clock

    return [(f, round(layer_clock(timeline, f, code, tail=False), 4))
            for f in range(timeline.frame_start, timeline.last_frame + 1)]


# k9 (#507, kritika-szekesfehervar-k8 P2-3: a záró mocsár 471 világos pöttye – a felhős
# próbakockán bíborra színezett fák voltak, nem a shader mintája): a statikus erdő fái a mocsár
# vizén és nádasán is álltak, 25%-on 1–2 px-es világos pöttyként. A mocsár zónájában (ahol a
# feltöltött domborzat a legmagasabb felső él alatt van, a kiterjedésen belül) a fák külön
# objektumon állnak, és a mocsár erejével halványulnak el: MARSH_TREE_HIDE_AT erőnél már nem
# látszanak (tree_alpha_keys; a Blender a lombot és a törzset egy kulcsolt átlátszósággal keveri).
MARSH_TREE_HIDE_AT = 0.1
MARSH_TREE_ALPHA_MAX = 0.05  # a check_marsh_trees határa: ennyi maradhat a fából a mocsárban
MARSH_TREE_ON = MARSH_TREE_HIDE_AT  # … ahol a mocsár ereje legalább ennyi


def tree_alpha(amount: float) -> float:
    """A mocsárzóna fáinak láthatósága (0..1) a mocsár erejénél (marsh_state)."""
    return 1.0 - smoothstep(min(max(amount / MARSH_TREE_HIDE_AT, 0.0), 1.0))


def tree_alpha_keys(timeline, e, water_level: float) -> list[tuple[int, float]]:
    """A mocsárzóna fáinak láthatósága (kocka, 0..1) kulcsokként, mint a lake_keys: a film és a
    visszatekerés minden kockáján a marsh_years évének ereje szerint (tree_alpha)."""
    frames = range(timeline.frame_start, timeline.last_frame + 1)
    vals = [round(tree_alpha(marsh_state(e, y, water_level)[1]), 4)
            for y in marsh_years(timeline, e)]
    return _thin_keys(frames, vals)


def tree_zone(timeline, e, water_level: float, exaggeration: float
              ) -> tuple[float, float, float, float]:
    """(a zóna felső széle a túlzott terepen, x, y, sugár): a mocsár zónája a fáknak – ahol a
    MARSH_Z_ATTR domborzat a legmagasabb felső él (a `level`, a sziget gyűrűjének legnagyobb
    többletével) + MARSH_EDGE_M alatt van, a mocsár közepétől `radius` + MARSH_REACH_EDGE_M-en
    belül (a shader ennél távolabb már nem színez)."""
    extra = max((v for _f, v in island_keys(timeline, e, exaggeration)), default=0.0)
    top = exaggerate(e.level, water_level, exaggeration) + extra + MARSH_EDGE_M
    return top, e.x, e.y, e.radius + MARSH_REACH_EDGE_M


def marsh_z_attr(index: int) -> str:
    """k10 (#514, Codex k9 P2, build_scene.py:154): az `index`. mocsár-effekt domborzati
    attribútumának neve a terephálón (az első a MARSH_Z_ATTR, a többi számozott): a második
    mocsár nem írhatja felül, és a fák zónája is a saját domborzatát nézi."""
    return MARSH_Z_ATTR if index == 0 else f"{MARSH_Z_ATTR}_{index}"


def tree_zones(timeline, water_level: float, exaggeration: float
               ) -> list[tuple[float, float, float, float, str]]:
    """k10 (#514): minden mocsár-effekt fazónája (tree_zone + a marsh_z_attr neve), az effektek
    sorrendjében. A fák felosztása (zone_of): egy fa az első olyan zónáé, amely tartalmazza, a
    többi a zónán kívüli; így a Trees, a TreesMarsh_i és árvízkor a TreesFlood, TreesMarshFlood_i
    egyetlen felosztás, átfedés és hézag nélkül (Codex k9 P2, build_scene.py:166)."""
    return [(*tree_zone(timeline, e, water_level, exaggeration), marsh_z_attr(i))
            for i, e in enumerate(marsh_effects(timeline))]


def zone_of(zones, x: float, y: float, relief: dict[str, float]) -> int | None:
    """A pont zónája (index a tree_zones listájában) vagy None (zónán kívüli fa): az első zóna,
    amelynek sugarán belül van és a `relief[attr]` domborzata a felső éle alatt (a
    terrain.tree_node_group Geometry Nodes-képlete)."""
    for i, (top, zx, zy, zr, attr) in enumerate(zones):
        if (x - zx) ** 2 + (y - zy) ** 2 < zr * zr and relief[attr] < top:
            return i
    return None
