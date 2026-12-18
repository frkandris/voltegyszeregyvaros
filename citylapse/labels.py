"""Helyszínfeliratok megjelenése (Latos): a képernyőn közel állandó méret, és
áttűnés aszerint, hogy a felirat milyen messze van attól, amit a kamera épp mutat.

Stdlib-only és önálló: a .blend-be is beágyazódik (a runtime képkockánként hívja).
"""

import math
from collections import deque
from typing import NamedTuple

from .interp import smoothstep

Vec3 = tuple[float, float, float]


def label_appearance(pos: Vec3, *, cam: Vec3, target: Vec3, ref_distance: float,
                     near: float = 900.0, fade: float = 300.0) -> tuple[float, float]:
    """(méretszorzó, átlátszóság). A méretszorzó a kamerától mért távolsággal arányos
    (`ref_distance`-en 1), így a felirat a képen ugyanakkorának látszik. Az átlátszóság
    1, ha a felirat vízszintesen `near` méteren belül van a kamera célpontjától, és
    `fade` méter alatt 0-ra csökken."""
    scale = math.dist(pos, cam) / ref_distance
    horizontal = math.dist(pos[:2], target[:2])
    return scale, 1.0 - smoothstep((horizontal - near) / fade)


def project(pos: Vec3, *, cam: Vec3, target: Vec3, lens_mm: float,
            overlay_lens_mm: float) -> tuple[float, float] | None:
    """A világbeli pont helye a feliratréteg 1 m-es síkján (az Overlay-kamera
    koordinátáiban): a kamera a `target` felé néz, a „fel” irány a világ Z-je (mint a
    Track-To + UP_Y). A kamera mögötti pontra None."""
    f = tuple(t - c for t, c in zip(target, cam, strict=True))
    fn = math.sqrt(sum(v * v for v in f))
    if fn < 1e-9:  # a kamera a célpontjában: nincs nézési irány
        return None
    f = tuple(v / fn for v in f)
    r = (f[1], -f[0], 0.0)  # f × z
    rn = math.hypot(r[0], r[1])
    # függőleges nézésnél a Track To + UP_Y a világ +Y-ját teszi fel: jobb = f × (+Y)
    r = (r[0] / rn, r[1] / rn, 0.0) if rn > 1e-9 else (-f[2], 0.0, 0.0)
    u = (r[1] * f[2] - r[2] * f[1], r[2] * f[0] - r[0] * f[2], r[0] * f[1] - r[1] * f[0])
    d = tuple(p - c for p, c in zip(pos, cam, strict=True))
    depth = sum(a * b for a, b in zip(d, f, strict=True))
    if depth <= 0:
        return None
    k = lens_mm / overlay_lens_mm / depth
    return (sum(a * b for a, b in zip(d, r, strict=True)) * k,
            sum(a * b for a, b in zip(d, u, strict=True)) * k)


def pin_segment(*, foot: tuple[float, float],
                top: tuple[float, float]) -> tuple[tuple[float, float], float, float]:
    """A tű (a +Y irányú, egységnyi hosszú sáv) helye, Z körüli forgatása (radián) és
    hossza, hogy a talajpont vetületétől a felirat aljáig érjen: döntött kameránál a kép
    szélén a két vetület X-e eltér, a tű tehát ferde."""
    dx, dy = top[0] - foot[0], top[1] - foot[1]
    return foot, math.atan2(-dx, dy), max(math.hypot(dx, dy), 1e-6)


SAFE_HALF = (0.514, 0.289)  # az Overlay-kép fél szélessége/magassága 1 m-en (35 mm, 16:9)
SAFE_MARGIN = 0.05  # a képszél ennyi része „biztonsági sáv”
HUD_TOP = 0.19  # e fölött a korszak, az évszám és a lakosság (bal/jobb felső sarok)
CAPTION_BOTTOM = -0.175  # e alatt a fejezetcím és az alcím


LABEL_EM_W = 0.52  # a Barlow Condensed nagybetűk átlagos szélessége a betűméret arányában
LABEL_CAP_H = 0.75  # a nagybetűk magassága a betűméret arányában
LABEL_OUTLINE = 0.004  # a körvonal-másolatok eltolása (1 m-en)


def in_safe_area(x: float, y: float, *, text: str = "", size: float = 0.0,
                 safe: tuple[float, float, float] | None = None) -> bool:
    """A vetített helyszínfelirat (az 1 m-es feliratsíkon; vízszintesen középre, alulra
    igazítva, x, y a horgonya) teljes egészében a képen belül, a biztonsági sávon innen
    marad, és nem rajzol a felső HUD-ra vagy az alsó fejezetcímre. A szöveg kiterjedése
    becsült (karakterszám × átlagos betűszélesség), a körvonallal együtt. `safe` =
    (vízszintes határ, felső határ, alsó határ) az elrendezésből (blender_contract.Layout);
    alapból a vízszintes (16:9) kép."""
    if safe is None:
        hx, hy = (h * (1 - SAFE_MARGIN) for h in SAFE_HALF)
        safe = (hx, min(HUD_TOP, hy), CAPTION_BOTTOM)
    x_max, top_max, bottom = safe
    x0, y0, x1, top = label_box(x, y, text, size)
    return max(x1, -x0) <= x_max and bottom < y0 + LABEL_OUTLINE and top < top_max


# Szfv k17 (#565): a ténysor a név alatt – betűmérete és az alja a név alja alatt, a név méretében
FACT_SCALE, FACT_DROP = 0.62, 0.78


def label_box(x: float, y: float, text: str, size: float) -> tuple[float, float, float, float]:
    """A felirat becsült doboza (x0, y0, x1, y1). A ténysor (a `text` második sora: Label.lines) a
    név alatt, kisebb betűvel."""
    name, _, fact = text.partition("\n")
    half_w = max(len(name), len(fact) * FACT_SCALE) * LABEL_EM_W * size / 2 + LABEL_OUTLINE
    drop = FACT_DROP * size if fact else 0.0
    return (x - half_w, y - drop - LABEL_OUTLINE, x + half_w,
            y + LABEL_CAP_H * size + LABEL_OUTLINE)


def declutter(items: list[tuple[int, float, float, str]], *, size: float,
              gap: float = 0.006) -> set[int]:
    """Az egymást takaró helyszínfeliratok közül a később felsoroltak (kisebb prioritás)
    rejtése: (azonosító, x, y, szöveg) elemekből a rejtendők azonosítói."""
    kept: list[tuple[float, float, float, float]] = []
    hidden = set()
    for key, x, y, text in items:
        x0, y0, x1, y1 = label_box(x, y, text, size)
        if any(x0 < b2 + gap and b0 < x1 + gap and y0 < b3 + gap and b1 < y1 + gap
               for b0, b1, b2, b3 in kept):
            hidden.add(key)
        else:
            kept.append((x0, y0, x1, y1))
    return hidden


CAPTION_RIGHT_X = -0.05  # balra igazított fejezetcímnél a felirattömb jobb széle (a kép ~45%-a)
RIGHT_FLOOR_Y = -0.20  # a felirattömbtől jobbra eddig mehet le a tű (alatta a lakosságszám)
YEAR_BLOCK = (-0.30, -0.15)  # fent lévő fejezetcímnél ez a bal alsó évszám-tömb (x <, y <)


def pin_clear_of_caption(foot_y: float, bottom: float = CAPTION_BOTTOM, *,
                         foot_x: float | None = None, left_block: bool = False,
                         top_caption: bool = False) -> bool:
    """A tű talajpontja a feliratsáv alsó határa fölött van (különben a tű a fejezetcímbe,
    függőleges képen a TikTok leírásába lógna). `left_block`: a fejezetcím a bal alsó
    sarokban áll (vízszintes elrendezés) – attól jobbra a tű lejjebb is mehet (4. kör: a tág
    kamerával a végállomás, a 11-es út és a Művésztelep címkéje így esett ki)."""
    if left_block and foot_x is not None and foot_x > CAPTION_RIGHT_X:
        return foot_y > RIGHT_FLOOR_Y
    if top_caption and foot_x is not None:  # a cím fent: csak a bal alsó évszám-tömb tilos
        return foot_y > bottom and not (foot_x < YEAR_BLOCK[0] and foot_y < YEAR_BLOCK[1])
    return foot_y > bottom


STILL_SLOW, STILL_FAST = 0.0015, 0.006  # kockánkénti elmozdulás / távolság (≈ szögsebesség)


def stillness(poses: list[tuple[Vec3, Vec3]], slow: float = STILL_SLOW,
              fast: float = STILL_FAST) -> float:
    """1, ha a kamera a megadott kockák (pl. ±6) alatt nyugalomban van, 0, ha gyorsan mozog
    (k19 óta a `camera_rest`: itt kezdődik új útszakasz a címkéknek; előtte ez döntötte el, hogy
    a helyszínfelirat látszik-e).
    Az elmozdulást a célponttól mért távolsághoz viszonyítja (szögsebesség-szerű)."""
    worst = 0.0
    for (c0, t0), (c1, t1) in zip(poses, poses[1:], strict=False):
        dist = max(math.dist(c0, t0), 1.0)
        worst = max(worst, (math.dist(c0, c1) + math.dist(t0, t1)) / dist)
    return 1.0 - smoothstep((worst - slow) / (fast - slow))


# k19 (#156, arXiv-k19 P1-3; Been et al. 2006, Madsen et al. 2016, Bobák et al. 2021): a címke a
# saját képi sebessége szerint látszik, nem a kamera nyugalma szerint – a templomot néző, de
# közben haladó kamerával a templom címkéje a képen alig mozdul, mégis eltűnt. A pálya előre
# ismert, így a döntés előre néz: a címke akkor jelenik meg, ha a következő LABEL_READ_S-ben a
# horgonya (a felirat helye a feliratsíkon) legfeljebb LABEL_IN képszélesség/s-mal mozog és a
# képen marad; eltűnik, ha LABEL_OUT fölé gyorsul vagy kifut (hiszterézis); egy útszakaszon
# (két nyugvó kamerájú pillanat közt) címkénként legfeljebb egyszer; az áttűnés LABEL_FADE_S
# alatt, állandó ütemben. A küszöbök (C4: a látásélességnél jóval szigorúbbak) a k20-as
# próbaklipen kalibrálandók; a kutatás 0,05 / 0,12-es javaslatával a valódi terven a
# PREOBRAZSENSZKA címkéje egyszer sem jelent meg (az évei a kamera indulásakor kezdődnek, az út
# csúcsán 0,12 képszélesség/s-mal fut); 0,10 / 0,15-tel még megjelent, de csak úgy, hogy a
# biztonsági sáv szélén teljes átlátszatlansággal eltűnt (Codex k19-3 #3) – a sávot is figyelve
# 0,12 / 0,15 kell (≈ 6,5 és 8 °/s)
LABEL_READ_S = 2.0
LABEL_IN, LABEL_OUT = 0.12, 0.15
LABEL_FADE_S = 0.4
LABEL_SEEN = 0.5  # a távolság szerinti átlátszóság (`label_appearance`) legalább ennyi
LABEL_REST = 0.999  # a kamera nyugszik (`stillness` legalább ennyi): új útszakasz kezdődik


def screen_speed(anchor: Vec3, poses, *, fps: int, lens_mm: float, overlay_lens_mm: float,
                 safe: tuple[float, float] = SAFE_HALF) -> list[float]:
    """A horgony (`anchor`) képi sebessége kockánként (képszélesség/s; a `poses` (hely,
    célpont) sorának ±1 kockás különbségéből, a feliratsíkon: `project`). Végtelen, ahol a
    horgony nem vetíthető vagy a képen (`safe` fél szélesség/magasság) kívül van."""
    proj = [None if p is None else project(anchor, cam=tuple(p[0]), target=tuple(p[1]),
                                          lens_mm=lens_mm, overlay_lens_mm=overlay_lens_mm)
            for p in poses]
    inside = [q is not None and abs(q[0]) <= safe[0] and abs(q[1]) <= safe[1] for q in proj]
    width, out, n = 2 * safe[0], [], len(proj)
    for i in range(n):
        a, b = proj[max(i - 1, 0)], proj[min(i + 1, n - 1)]
        if not inside[i] or a is None or b is None:
            out.append(math.inf)
            continue
        steps = min(i + 1, n - 1) - max(i - 1, 0) or 1
        out.append(math.dist(a, b) / steps * fps / width)
    return out


def motion_weights(speeds: list[float], rest: list[bool], *, fps: int,
                   hidden: list[bool] | None = None, read_s: float = LABEL_READ_S,
                   v_in: float = LABEL_IN, v_out: float = LABEL_OUT,
                   fade_s: float = LABEL_FADE_S,
                   fade_hidden: bool | list[bool] = False) -> list[float]:
    """A címke mozgás szerinti átlátszósági szorzója kockánként (0..1) a képi sebességéből
    (`speeds`, a nem megjeleníthető kockán végtelen) és a kamera nyugalmából (`rest`): a
    megjelenés előre néz (a következő `read_s` alatt legfeljebb `v_in`), az eltűnés `v_out`
    fölött (hiszterézis); nyugalmi pillanatig címkénként egyszer; `fade_s` alatti áttűnés, az
    eltűnés előtt (a pálya ismert, nem kell utólag kiúsznia). A `hidden` kockákon (a címke éve,
    fejezete kívül esik) a címke nem látszik, és a határukon nincs áttűnés: ott a láthatóság
    saját szabálya dönt (mint eddig). `fade_hidden` (Szfv k16, #559: a k14-es próbarenderen a
    CISZTERCI TEMPLOM címkéje a `to_year`-jénél egy kocka alatt tűnt el – check_render
    „villanás 117,92 s”; timeline.label_edge_fade): a rejtett kockák határán is `fade_s` alatti
    áttűnés, a határ előtt kifelé és utána befelé; kockánkénti listaként csak azokon a rejtett
    kockákon, ahol igaz (a vágás áttűnésében a vágás takarja a határt, ott nem rövidít)."""
    n, read = len(speeds), max(round(read_s * fps), 1)
    hidden = hidden or [False] * n
    soft = (list(fade_hidden) if isinstance(fade_hidden, (list, tuple))
            else [bool(fade_hidden)] * n)
    soft = [h and s for h, s in zip(hidden, soft, strict=True)]
    # a következő `read` kocka legnagyobb sebessége (csúszó maximum, visszafelé); a rejtett
    # kocka (a címke éve, fejezete véget ér) nem akadály: ott a láthatóság szabálya dönt
    look = [0.0 if h else v for v, h in zip(speeds, hidden, strict=True)]
    ahead, window = [0.0] * n, deque()
    for i in range(n - 1, -1, -1):
        while window and look[window[-1]] <= look[i]:
            window.pop()
        window.append(i)
        while window[0] >= i + read:
            window.popleft()
        ahead[i] = look[window[0]]
    spans, armed, f = [], True, 0
    while f < n:
        armed = armed or rest[f]
        if armed and not hidden[f] and ahead[f] <= v_in:
            g = f
            while g < n and speeds[g] <= v_out:
                g += 1
            spans.append((f, g))
            armed, f = False, g
            continue
        f += 1
    out, fade = [0.0] * n, max(fade_s * fps, 1.0)
    for a, b in spans:
        sharp_in = a == 0 or (hidden[a - 1] and not soft[a - 1])
        sharp_out = b == n or (hidden[b] and not soft[b])
        for i in range(a, b):
            out[i] = min(1.0, math.inf if sharp_in else (i - a + 1) / fade,
                         math.inf if sharp_out else (b - i) / fade)
    if any(soft):
        # a szakasz a rejtett kockákon át is futhat (a sebessége véges): a határtól mért távolság
        prev, nxt = [None] * n, [None] * n
        last = None
        for i in range(n):
            last = i if soft[i] else (None if hidden[i] else last)
            prev[i] = last
        last = None
        for i in range(n - 1, -1, -1):
            last = i if soft[i] else (None if hidden[i] else last)
            nxt[i] = last
        for i in range(n):
            if out[i] > 0.0 and not hidden[i]:
                out[i] = min(out[i], math.inf if prev[i] is None else (i - prev[i]) / fade,
                             math.inf if nxt[i] is None else (nxt[i] - i) / fade)
    return out


def camera_rest(poses, window: int) -> list[bool]:
    """Kockánként: a kamera a ±`window` kockán nyugszik (`stillness` ≥ LABEL_REST) – itt
    kezdődik új útszakasz a `motion_weights`-ben."""
    n = len(poses)
    return [stillness([q for j in range(max(i - window, 0), min(i + window, n - 1) + 1)
                       if (q := poses[j]) is not None]) >= LABEL_REST for i in range(n)]


class LabelSafety(NamedTuple):
    """A felirat elhelyezésének biztonsági feltételei (mint a `place_labels`): a szövegdoboz a
    biztonsági sávon belül (`in_safe_area`), a tű talajpontja a feliratsáv fölött
    (`pin_clear_of_caption`)."""

    text: str = ""
    size: float = 0.0
    safe: tuple[float, float, float] | None = None
    caption_left: bool = False
    caption_top: bool = False

    def fits(self, top, foot) -> bool:
        if top is None or foot is None:
            return False
        bottom = self.safe[2] if self.safe is not None else CAPTION_BOTTOM
        return (in_safe_area(*top, text=self.text, size=self.size, safe=self.safe)
                and pin_clear_of_caption(foot[1], bottom, foot_x=foot[0],
                                         left_block=self.caption_left,
                                         top_caption=self.caption_top))


def label_motion(anchor: Vec3, poses, visible: list[bool], rest: list[bool], *, fps: int,
                 lens_mm: float, overlay_lens_mm: float, ref_distance: float, near: float,
                 fade: float, frame_half: tuple[float, float] = SAFE_HALF,
                 ground_z: float | None = None,
                 safety: LabelSafety | None = None,
                 fade_hidden: bool | list[bool] = False) -> list[float]:
    """A címke mozgás szerinti átlátszósági szorzója a pálya minden kockáján (`poses`: (hely,
    célpont) vagy None, kockánként; `visible`: a címke éve, fejezete; `rest`: `camera_rest`):
    a `motion_weights` a `screen_speed`-ből; a távolság szerint áttetsző (`label_appearance` <
    LABEL_SEEN), a képről lelógó, és – a `safety` és a talajpont (`ground_z`) megadásával – a
    szövegdobozzal a biztonsági sávon túl vagy a tűjével a feliratsávban álló kockán a címke nem
    jelenik meg, így ott sem tűnik el teljes átlátszatlansággal, hanem előtte kiúszik (Codex
    k19-3 #3). A `frame_half` a kép fél szélessége és magassága a feliratsíkon
    (Layout.frame_half: az álló képen keskenyebb)."""
    speeds = screen_speed(anchor, poses, fps=fps, lens_mm=lens_mm,
                          overlay_lens_mm=overlay_lens_mm, safe=frame_half)
    foot_at = None if ground_z is None else (anchor[0], anchor[1], ground_z)
    for i, p in enumerate(poses):
        if not visible[i] or p is None or label_appearance(
                anchor, cam=tuple(p[0]), target=tuple(p[1]), ref_distance=ref_distance,
                near=near, fade=fade)[1] < LABEL_SEEN:
            speeds[i] = math.inf
            continue
        if safety is not None and foot_at is not None:
            cam, tgt = tuple(p[0]), tuple(p[1])
            top = project(anchor, cam=cam, target=tgt, lens_mm=lens_mm,
                          overlay_lens_mm=overlay_lens_mm)
            foot = project(foot_at, cam=cam, target=tgt, lens_mm=lens_mm,
                           overlay_lens_mm=overlay_lens_mm)
            if not safety.fits(top, foot):
                speeds[i] = math.inf
    return motion_weights(speeds, rest, fps=fps, hidden=[not v for v in visible],
                          fade_hidden=fade_hidden)


def track_label_motion(timeline, anchors: dict, frames: list[int], poses, *, contract,
                       lens_mm: float, lay) -> dict[int, list[float]]:
    """Címkénként (sorszám → szorzók a `frames` kockáin) a mozgás szerinti átlátszóság: a
    runtime és a plan_check egyetlen közös hívása (Fowler k19-3 #7). `anchors`: sorszám →
    (x, y, z_felső, z_talaj); `contract`: a blender_contract modul (a beágyazott is); `lay`:
    a Layout (frame_half, safe, label_size, aligns, caption)."""
    c = contract
    shown = timeline.label_visibility(frames)
    rest = camera_rest(poses, c.LABEL_STILL_WINDOW)
    # Szfv k16 (#559): áttűnés a címke évének határán – a vágás áttűnésén kívül (ott a vágás
    # takarja, és az áttűnés csak a teljes fedés idejét rövidítené: PROHÁSZKA-TEMPLOM 2,2 s)
    zones = timeline.cut_zones() if timeline.label_edge_fade else []
    soft = timeline.label_edge_fade and [not any(a <= f < b for a, b in zones) for f in frames]
    out = {}
    for i, (x, y, z_top, z_ground) in anchors.items():
        lb = timeline.labels[i]
        safety = LabelSafety(lb.lines, lay.label_size, lay.safe,
                             lay.aligns.get("caption") == "LEFT", lay.caption[0][1] > 0)
        out[i] = label_motion((x, y, z_top), poses, shown[i], rest, fps=timeline.fps,
                              lens_mm=lens_mm, overlay_lens_mm=c.OVERLAY_LENS_MM,
                              ref_distance=c.LABEL_REF_DISTANCE, near=lb.near or c.LABEL_NEAR,
                              fade=c.LABEL_FADE, frame_half=lay.frame_half, ground_z=z_ground,
                              safety=safety,
                              fade_hidden=soft)
    return out


def label_scale(calm: float, frame: float, *, clear_frame: float | None,
                clear_fade: float, frame_end: float) -> float:
    """A helyszínfelirat átlátszósági szorzója (a runtime és a plan_check is ezt hívja;
    kritika-k12 P2-3: a runtime a prológusban 0-ra tette, a terv nem): a mozgás szerinti szorzó
    (`label_motion`; k19 előtt a kamera nyugalma), a
    felirat nélküli zárás (`clear_frame`) felé `clear_fade` kocka alatt elhalványulva – a
    prológus kockáin (`frame_end` után) a zárás nem hat (review k13)."""
    if clear_frame is not None and frame <= frame_end:
        calm *= min(max((clear_frame - frame) / clear_fade, 0.0), 1.0)
    return calm


TITLE_BOX_HALF_W = 0.26  # a középső prológuscím (városnév, évszám) fél szélessége (feliratsík)


def title_box(lay) -> tuple[float, float, float, float]:
    """A középső prológuscím (városnév és pörgő évszám) téglalapja a feliratsíkon:
    (x0, y0, x1, y1), a layout `prologue_title` és `prologue_year` helyéből és méretéből."""
    (tx, ty), tsize = lay.prologue_title
    (_yx, yy), ysize = lay.prologue_year
    return (tx - TITLE_BOX_HALF_W, yy - ysize, tx + TITLE_BOX_HALF_W, ty + tsize)


def label_fade(alpha: float, *, cover: float, title_w: float, top, box, text: str = "",
               size: float = 0.0) -> float:
    """A helyszínfelirat végső átlátszósága (a runtime és a plan_check közös képlete; k14, #56,
    kritika-k13 P1-1: a runtime a prológusban minden címkét a cím súlyával nullázott, így a
    városrésznevek a nyitásban harmadszor sem látszottak): a teljes képes fotó (`cover`) alatt
    eltűnik; a középső prológuscím súlyával (`title_w`) csak az a felirat halványul, amelynek a
    téglalapja (a `top` horgonyon, `text`, `size`) a cím téglalapjába (`box`) belelóg (7. kör:
    a „RÓMAI TÁBOR” a „SZENTENDRE” fölött állt)."""
    x0, y0, x1, y1 = box
    # a felirat teljes (becsült) téglalapja metszi-e a címét (Google k14: csak a horgonyát nézte)
    a0, b0, a1, b1 = label_box(top[0], top[1], text, size)
    under = a0 <= x1 and x0 <= a1 and b0 <= y1 and y0 <= b1
    return alpha * (1.0 - cover) * ((1.0 - title_w) if under else 1.0)


def place_labels(items, *, cam: Vec3, target: Vec3, lens_mm: float, overlay_lens_mm: float,
                 ref_distance: float, near: float, fade: float, size: float,
                 safe: tuple[float, float, float], caption_left: bool, caption_top: bool,
                 max_labels: int, alpha_scale: "float | dict[int, float]" = 1.0) -> dict:
    """Mely helyszínfeliratok látszanak a képkockán, és hol: `items` = (sorszám, szöveg,
    saját `near` vagy None, világhely (x, y, z_felső, z_talaj), a fejezete alatt van-e) a
    konfig sorrendjében. Az eredmény {sorszám: (átlátszóság, felső vetület, talaj-vetület)},
    legfeljebb `max_labels` elemmel. Az `alpha_scale` a közös szorzó, vagy {sorszám: szorzó}
    (a hiányzó címke nem látszik). A runtime ezt rajzolja ki, a render előtti ellenőrzés
    (citylapse.plan_check) ezt nézi (7. kör: egy kódból, hogy ne térjenek el)."""
    placed = {}
    for i, text, own_near, (x, y, z_top, z_ground), visible in items:
        if not visible:
            continue
        top = project((x, y, z_top), cam=cam, target=target, lens_mm=lens_mm,
                      overlay_lens_mm=overlay_lens_mm)
        foot = project((x, y, z_ground), cam=cam, target=target, lens_mm=lens_mm,
                       overlay_lens_mm=overlay_lens_mm)
        _, alpha = label_appearance((x, y, z_top), cam=cam, target=target,
                                    ref_distance=ref_distance, near=own_near or near, fade=fade)
        # a közös szorzó, vagy címkénként (`label_motion`; k19, arXiv-k19 P1-3)
        alpha *= alpha_scale.get(i, 0.0) if isinstance(alpha_scale, dict) else alpha_scale
        if (top is not None and foot is not None and alpha > 0.02
                and in_safe_area(*top, text=text, size=size, safe=safe)
                and pin_clear_of_caption(foot[1], safe[2], foot_x=foot[0],
                                         left_block=caption_left, top_caption=caption_top)):
            placed[i] = (alpha, top, foot, text)
    # egymást takaró feliratok közül a konfigban előrébb álló marad (kritika-2)
    crowded = declutter([(i, p[1][0], p[1][1], p[3]) for i, p in placed.items()], size=size)
    shown = [i for i in sorted(placed) if i not in crowded][:max_labels]
    return {i: placed[i][:3] for i in shown}
