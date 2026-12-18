"""Épületek változatossága (Latos): korszakhoz illő tetőszín, falszín és magasság-szórás
determinisztikusan az OSM-azonosítóból, és eljárásos templomtorony gúla alakú sisakkal."""

import math
import re
import zlib
from dataclasses import dataclass

from .geo import centroid

RGB = tuple[float, float, float]
# A színek sRGB-ben (ahogy a képen látszanak; Latos-képkockákról mintázva), a Blender
# lineáris színattribútumába srgb_to_linear-rel kerülnek.
# (ettől az évtől, tetőszín-paletta): élénk narancsvörös cserép, 1850-től sötétebb vörös és
# barna is, 1945 után kékesszürke pala is
# CityEons-szerű, visszafogott terrakotta (a korábbi élénk narancs „narancssárga masszává”
# állt össze, kritika-vegso); a régi cserép barnásabb, a századfordulós élénkebb
_TILE = [(0.80, 0.38, 0.25), (0.72, 0.31, 0.21), (0.85, 0.47, 0.31), (0.66, 0.34, 0.25)]
_OLD_TILE = [(0.62, 0.36, 0.27), (0.58, 0.36, 0.29), (0.70, 0.40, 0.29)]  # 9. kör: a
# (0,57; 0,42; 0,33) árnyékban a talajba olvadt (ΔE 20,7)
# docs/referenciak.md: 1800 előtt sok faház zsindely- vagy nádtetővel (az 1800-as tűzvész
# „leégnek a faházak”); utána cserép
# 9. kör (kritika-k9 P1-3): a világos zsindely (0,66; 0,58; 0,42) az udvarok döngölt földjével
# szinte azonos volt, a tetők barna kupacokká folytak össze – szürkés, időjárta fa
# (plan_check.check_roof_contrast: legalább ΔE 20 a talajtól)
# az 1800-as tűzvész faházai a tűzig (5. kör, a tulajdonos: „ha faházak voltak, miért nem fa
# színűek?”); 9. kör: a régi (0,58; 0,47; 0,35) fal a döngölt földtől csak ΔE 14-re volt – sötétebb
# fa, időjárta szürke zsindely. k19 (#144, kritika-k18 P2-4: a (0,36; 0,34; 0,32) a lowpoly
# anyagon majdnem fekete, a fa város közepe 12–15%-kal sötétebb a k17-nél): melegebb, világosabb
# szürkésbarna, a régi cserép fényességének 84%-a (a talajtól ΔE 24,8). k24 (#261, kritika-k23 P3-7:
# az óváros a film legfakóbb része, a (0,44; 0,40; 0,36) telítettsége 0,08 < NON_PANEL_MIN_CHROMA):
# melegebb, időjárta fa, telítettség 0,16, a régi cserép fényességének 88%-a, a talajtól ΔE 21,9
# (a kritika (0,50; 0,42; 0,34)-e ΔE 19,6 és 96% lett volna)
WOOD_WALL_RGB, WOOD_ROOF_RGB = (0.42, 0.30, 0.22), (0.49, 0.40, 0.33)
# k18 (#119, a tulajdonos: „ha ezek nem lakótelepek, akkor legyenek cseréptetősek”): szürke tető
# csak a lakótelepi panelé (PANEL_ROOF) – a régi 1945-ös palettában két kékesszürke palaszín a
# napon fehérnek látszott, és a lakótelep-bejelentés előtt „lakótelepet” mutatott. #114: a régi
# házak fa kinézetét a `wood_until` adja, nem a palettából sorsolt zsindely, ezért a 0-s paletta is
# cserép (a tűzvész után erre cserélődnek le)
# #545: a `roof_forms` kapcsolóval a lapos tető szürke (FLAT_ROOF_RGBS); a NON_PANEL_MIN_CHROMA ott
# csak a magas (nyereg, kontyolt) tetőre szól
NON_PANEL_MIN_CHROMA = 0.12  # a nem panel tetők színe legalább ennyire telített (max−min sRGB)
ROOF_PALETTES: list[tuple[int, list[RGB]]] = [
    (0, [*_OLD_TILE]),
    (1800, [*_OLD_TILE, *_TILE]),
    (1850, [*_TILE, (0.78, 0.27, 0.18), (0.66, 0.36, 0.25)]),
    (1945, [*_TILE, (0.56, 0.36, 0.28), (0.62, 0.30, 0.24)]),
]
# krém, vajszín, okker, barack, ritkán halvány szürke (Latos: meleg, krémes homlokzatok)
# + okker, rózsaszín, zöldesszürke: a szentendrei barokk homlokzatok (docs/referenciak.md)
WALL_COLORS: list[RGB] = [(0.96, 0.89, 0.76), (0.97, 0.93, 0.82), (0.95, 0.85, 0.66),
                          (0.93, 0.81, 0.69), (0.92, 0.80, 0.56), (0.91, 0.79, 0.73),
                          (0.84, 0.87, 0.82), (0.86, 0.86, 0.85)]
_CHURCH_KINDS = {"church", "cathedral", "chapel", "basilica"}
_CHURCH_WORDS = ("templom", "székesegyház", "kápolna", "bazilika")


def _u(osm_id: int, salt: str) -> float:
    """Determinisztikus 0..1 érték (crc32: a futások között stabil)."""
    return zlib.crc32(f"{salt}{osm_id}".encode()) / 0xFFFFFFFF


PANEL_KINDS = frozenset({"apartments"})
PANEL_FROM_YEAR = 1955  # ettől a lakóház panel (Rózsakert 1970, Püspökmajor 1974)
PANEL_ROOF = (0.66, 0.66, 0.64)  # lapos, szürke bitumen/kavics tető
PANEL_WALL = (0.84, 0.82, 0.77)  # világos betonpanel


def is_panel(kind: str, year: float) -> bool:
    """Háború utáni lakótelepi ház: szürke panel, lapos tetővel."""
    return kind in PANEL_KINDS and year >= PANEL_FROM_YEAR


# k18 (#128, kritika-k17 P3-7: egy telített vörös csarnoktető 27 s-ig a legnagyobb folt az
# előtérben): a csarnokok (ipar, raktár, közlekedés, sportcsarnok) tompa, barnás téglaszínűek – a
# kritikus szürkét javasolt, de a #119 szerint szürke csak a panel lehet
HALL_KINDS = frozenset({"industrial", "warehouse", "transportation", "sports_hall", "hangar"})
HALL_ROOFS: list[RGB] = [(0.52, 0.38, 0.32), (0.49, 0.37, 0.32), (0.55, 0.41, 0.33)]
# k7 (#492): a fűrészfogas csarnoktető (roofs.hall_teeth) fogainak világos fedése és üvegsora (sRGB)
HALL_TOOTH_RGB: RGB = (0.68, 0.66, 0.62)
HALL_GLASS_RGB: RGB = (0.56, 0.64, 0.70)
# k8 (#502, kritika-szekesfehervar-k7 P3-3: az 1990 utáni csarnok sík, világosszürke tetőt kérjen):
# a bevilágító sávos csarnok (roofs.HALL_ROOF_SKYLIGHT) világos, alig telített teteje – a
# NON_PANEL_MIN_CHROMA határán, mert szürke tető csak a panelé (#119)
HALL_LIGHT_ROOF_RGB: RGB = (0.77, 0.74, 0.65)


def brightest_roof(year: float) -> RGB:
    """k10 (#512): az év palettájának legpirosabb (R − G) cserépszíne – a telepesház teteje ezzel
    olvasható (a 213558963 sorsolt (0,58; 0,36; 0,29)-es teteje a 25%-os képen R ≤ 170 maradt)."""
    palette = [p for start, p in ROOF_PALETTES if start <= year][-1]
    return max(palette, key=lambda c: c[0] - c[1])


# #545 (rendező 2026-11-21: „nagy cserepes, de lapos tetejű épületek, ami biztos nem jó”; felülírja
# a #119-et és a NON_PANEL_MIN_CHROMA-t a lapos tetőkre): a konfig `roof_forms` kapcsolójával a
# lapos tető (roofs.building_roof tető nélkül) sosem cserépszínű, hanem bitumen sötétszürke, kavics
# középszürke vagy hűvös trapézlemez-szürke (docs/kutatas-szekesfehervar-k16.md 4.4); a talajtól
# (landuse.YARD_RGB) ΔE 34, 25, 28, a Sydney-udvartól 37, 23, 21 (plan_check.check_roof_contrast; a
# világosabb 0,72-es szürke a Sydney-udvartól csak ΔE 12). A panel PANEL_ROOF, a bevilágító
# sávos csarnok HALL_LIGHT_ROOF_RGB marad. Ellenőrzés: plan_check.check_flat_roof_colour.
FLAT_ROOF_RGBS: list[RGB] = [(0.36, 0.36, 0.37), (0.50, 0.50, 0.51), (0.55, 0.58, 0.62)]


def flat_roof_rgb(b: dict) -> RGB:
    """A lapos tető színe (#545): a panelé PANEL_ROOF, a bevilágító sávos csarnoké
    HALL_LIGHT_ROOF_RGB, a többié az azonosítóból sorsolt FLAT_ROOF_RGBS-szín."""
    from .roofs import HALL_ROOF_SKYLIGHT

    if is_panel(b.get("kind", "yes"), b["year"]):
        return PANEL_ROOF
    if b.get("hall_roof") == HALL_ROOF_SKYLIGHT:
        return HALL_LIGHT_ROOF_RGB
    return FLAT_ROOF_RGBS[int(_u(b["id"], "flat-roof") * len(FLAT_ROOF_RGBS))
                          % len(FLAT_ROOF_RGBS)]


def roof_rgb_of(b: dict) -> RGB:
    """A ház tetőszíne a jelenetsor szerint: a `roof_rgb` mező (k10 #512: a telepesház), vagy a
    sorsolt (building_style), a bevilágító sávos csarnoknál a világos (hall_roof_rgb). #545: a
    `roof_forms` kapcsolóval (a sor `roof_shape` mezője) a lapos tető flat_roof_rgb."""
    from .roofs import building_roof

    if b.get("roof_shape") is not None and building_roof(b)[1] is None:
        return flat_roof_rgb(b)
    if (rgb := b.get("roof_rgb")) is not None:
        return tuple(rgb)
    return hall_roof_rgb(b, building_style(b["id"], b["year"], b.get("kind", "yes"))[0])


def hall_roof_rgb(b: dict, roof: RGB) -> RGB:
    """A tető színe: a bevilágító sávos csarnoké (roofs.HALL_ROOF_SKYLIGHT) HALL_LIGHT_ROOF_RGB,
    a többié a `roof` (building_style)."""
    from .roofs import HALL_ROOF_SKYLIGHT

    return HALL_LIGHT_ROOF_RGB if b.get("hall_roof") == HALL_ROOF_SKYLIGHT else roof


def building_style(osm_id: int, year: float, kind: str) -> tuple[RGB, RGB, float]:
    """(tetőszín, falszín, magasság-szorzó). A háború utáni lakótelepi ház szürke panel
    (konkurencia-kritika 6.), a magassága a valódi (OSM); a csarnok tompa téglaszínű (#128)."""
    if is_panel(kind, year):
        return PANEL_ROOF, PANEL_WALL, 1.0
    palette = ([p for start, p in ROOF_PALETTES if start <= year][-1] if kind not in HALL_KINDS
               else HALL_ROOFS)
    roof = palette[int(_u(osm_id, "roof") * len(palette)) % len(palette)]
    wall = WALL_COLORS[int(_u(osm_id, "wall") * len(WALL_COLORS)) % len(WALL_COLORS)]
    return roof, wall, 0.8 + 0.5 * _u(osm_id, "height")


def srgb_to_linear(rgb: RGB) -> RGB:
    """sRGB → lineáris (az IEC 61966-2-1 görbéje)."""
    return tuple(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb)


# barokk hagymasisak (Szentendre szerb templomai): (magasság-arány, sugár-arány) a torony
# tetejétől a csúcsig; dob, hagyma, nyak, lámpás, kis hagyma, csúcs
ONION_PROFILE: list[tuple[float, float]] = [
    (0.0, 0.92), (0.10, 1.05), (0.22, 1.18), (0.34, 0.95), (0.42, 0.40), (0.50, 0.40),
    (0.58, 0.55), (0.66, 0.38), (0.74, 0.18), (0.82, 0.10), (1.0, 0.0)]


_NOT_CHURCH_KINDS = {"school", "public", "civic", "government", "house", "residential"}
# k20 (a tulajdonos: „ott nincs is templom”): a „Templomdombi Iskola” a „templom” szórészlet miatt
# tornyot és hagymakupolát kapott – a templomszó egy szó végén álljon („Szent János-templom”,
# „plébániatemplom”, „(kápolna)”), utána ne jöjjön betű („Templomdombi”)
_CHURCH_RE = re.compile("(" + "|".join(map(re.escape, _CHURCH_WORDS)) + r")(?![^\W\d_])")


def is_church(kind: str, name: str | None) -> bool:
    if kind in _CHURCH_KINDS:
        return True
    if kind in _NOT_CHURCH_KINDS:
        return False
    return bool(name) and _CHURCH_RE.search(name.lower()) is not None


@dataclass(frozen=True)
class Tower:
    base: list[tuple[float, float]]  # négyzet alaprajz (óramutatóval ellentétes)
    top_z: float  # a torony teteje (a sisak alja)
    spire_z: float  # a sisak csúcsa
    front: tuple[float, float] = (-1.0, 0.0)  # a főhomlokzat (kapu) iránya: a hajótól el


APSE_SIDES = 7  # a félköríves szentély sokszögének oldalai


@dataclass(frozen=True)
class NaveAxis:
    """A templomhajó hossztengelye (k20: a torony a tengelyekkel párhuzamos befoglaló
    téglalaphoz igazodott, elforgatott hajónál oldalra csúszott): középpont, a tengely egység-
    vektora a torony (nyugati) végétől a szentély felé (`u`), a merőleges (`v`), és a lábnyom
    kiterjedése a tengely mentén (`lo`, `hi`) és keresztben (`w_lo`, `w_hi`)."""
    centre: tuple[float, float]
    u: tuple[float, float]
    v: tuple[float, float]
    lo: float
    hi: float
    w_lo: float
    w_hi: float

    def at(self, along: float, across: float) -> tuple[float, float]:
        """A pont a tengely menti és keresztirányú koordinátákból."""
        (cx, cy), (ux, uy), (vx, vy) = self.centre, self.u, self.v
        return cx + ux * along + vx * across, cy + uy * along + vy * across


# a hajó tengelye a lábnyom területi másodrendű nyomatékaiból; ha a két főirány nyomatéka közel
# egyezik (közel négyzetes lábnyom, hosszabb oldal / rövidebb < ~1,2), a tengely bizonytalan: ekkor
# a legkisebb területű befoglaló téglalap hosszabb oldala, a falakkal párhuzamosan (Codex/Fowler
# k20: a csúcsok kovarianciája a csúcsok sűrűségétől függött, egy oldal felosztása 90°-kal
# fordíthatta a tengelyt; Codex k20-2 #6: a világ tengelyeihez igazított tartalék a 45°-ban álló
# négyzetes templomnál a tornyot a hajó mellé tolta)
AXIS_MIN_ANISOTROPY = 0.7


def _area_moments(ring: list[tuple[float, float]]) -> tuple[tuple[float, float], float, float,
                                                               float]:
    """A sokszög területi súlypontja és központi másodrendű nyomatékai (∫x², ∫y², ∫xy)."""
    ox, oy = ring[0]
    pts = [(x - ox, y - oy) for x, y in ring]
    a = sx = sy = ixx = iyy = ixy = 0.0
    for (x0, y0), (x1, y1) in zip(pts, pts[1:] + pts[:1], strict=True):
        c = x0 * y1 - x1 * y0
        a += c
        sx += (x0 + x1) * c
        sy += (y0 + y1) * c
        ixx += (x0 * x0 + x0 * x1 + x1 * x1) * c
        iyy += (y0 * y0 + y0 * y1 + y1 * y1) * c
        ixy += (x0 * y1 + 2 * x0 * y0 + 2 * x1 * y1 + x1 * y0) * c
    if abs(a) < 1e-9:  # elfajult lábnyom: a csúcsok átlaga
        cx, cy = centroid(ring)
        return (cx, cy), 0.0, 0.0, 0.0
    area = a / 2
    cx, cy = sx / (6 * area), sy / (6 * area)
    sgn = 1.0 if area > 0 else -1.0
    return ((cx + ox, cy + oy), sgn * (ixx / 12 - area * cx * cx),
            sgn * (iyy / 12 - area * cy * cy), sgn * (ixy / 24 - area * cx * cy))


def _convex_hull(ring: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """A pontok konvex burka (Andrew-féle monoton lánc), óramutatóval ellentétesen."""
    pts = sorted(set(map(tuple, ring)))
    if len(pts) < 3:
        return pts

    def half(points):
        out: list[tuple[float, float]] = []
        for p in points:
            while len(out) >= 2 and ((out[-1][0] - out[-2][0]) * (p[1] - out[-2][1])
                                     - (out[-1][1] - out[-2][1]) * (p[0] - out[-2][0])) <= 0:
                out.pop()
            out.append(p)
        return out
    lower, upper = half(pts), half(pts[::-1])
    return lower[:-1] + upper[:-1]


def _rectangle_axis(ring: list[tuple[float, float]]) -> tuple[float, float]:
    """A legkisebb területű befoglaló téglalap hosszabb oldalának iránya: a téglalap egy oldala
    a konvex burok valamelyik élére esik (Fowler k20-3 #15: a homorú lábnyom saját élei közt
    nem mindig volt ilyen)."""
    best = None
    hull = _convex_hull(ring)
    for (ax, ay), (bx, by) in zip(hull, hull[1:] + hull[:1], strict=True):
        if (n := math.hypot(bx - ax, by - ay)) < 1e-9:
            continue
        ux, uy = (bx - ax) / n, (by - ay) / n
        along = [x * ux + y * uy for x, y in ring]
        across = [-x * uy + y * ux for x, y in ring]
        w, h = max(along) - min(along), max(across) - min(across)
        if best is None or w * h < best[0] - 1e-9:
            best = (w * h, (ux, uy) if w >= h else (-uy, ux))
    return best[1] if best else (1.0, 0.0)


def nave_axis(ring: list[tuple[float, float]]) -> NaveAxis:
    """A lábnyom fő iránya (területi nyomatékokból, közel négyzetes lábnyomnál a legkisebb
    befoglaló téglalapból); a torony a nyugati végen (a tengely `u` iránya keletre mutat),
    így az irány csak pontosan észak–déli tengelynél vált (ott a torony a déli végen)."""
    (cx, cy), sxx, syy, sxy = _area_moments(ring)
    spread = math.hypot((sxx - syy) / 2, sxy)
    big, small = (sxx + syy) / 2 + spread, (sxx + syy) / 2 - spread
    if big > 0 and small / big <= AXIS_MIN_ANISOTROPY:
        a = 0.5 * math.atan2(2 * sxy, sxx - syy)
        ux, uy = math.cos(a), math.sin(a)
    else:
        ux, uy = _rectangle_axis(ring)
    if ux < -1e-9 or (abs(ux) <= 1e-9 and uy < 0):  # a szentély kelet felé
        ux, uy = -ux, -uy
    vx, vy = -uy, ux
    along = [(x - cx) * ux + (y - cy) * uy for x, y in ring]
    across = [(x - cx) * vx + (y - cy) * vy for x, y in ring]
    return NaveAxis((cx, cy), (ux, uy), (vx, vy), min(along), max(along), min(across),
                    max(across))


def apse(ring: list[tuple[float, float]], ax: NaveAxis | None = None
         ) -> list[tuple[float, float]]:
    """Félköríves szentély (apszis) a lábnyom toronnyal ellentétes (keleti) végén, a hajó
    tengelyén: a hajó szélességének ~70%-a átmérőjű félkör, kifelé (5. kör: „a templomok
    lehetnének részletgazdagabbak”). A sokszög óramutatóval ellentétes. `ax`: a már kiszámolt
    hajótengely."""
    ax = ax or nave_axis(ring)
    r = min(ax.hi - ax.lo, ax.w_hi - ax.w_lo) * 0.35
    mid = (ax.w_lo + ax.w_hi) / 2
    base = math.atan2(ax.u[1], ax.u[0])
    ox, oy = ax.at(ax.hi - r * 0.3, mid)
    return [(ox + r * math.cos(base - math.pi / 2 + math.pi * k / APSE_SIDES),
             oy + r * math.sin(base - math.pi / 2 + math.pi * k / APSE_SIDES))
            for k in range(APSE_SIDES + 1)]


LANDMARK_TOWER_SCALE = 1.25  # a valódi toronymagasság nagyítása (a nagyított tájban is kiugorjon)
# onion2: kettős hagymasisak (hagyma, lámpás, kis hagyma), mint a Belgrád-székesegyházé
# (arXiv-k5 M1)
SPIRE_SHARE = {"onion": 0.30, "onion2": 0.38, "pyramid": 0.14, "none": 0.0,  # a teljes magasságból
               # 7. kör (docs/templom-reszletek-k7.md): a sisak alja és a csúcs aránya
               "onion_spike": 0.22, "onion_double": 0.16, "bell_pyramid": 0.15, "tent": 0.10}
# bell_pyramid: homorúan kihajló talpú gúla (magasság-arány, szélesség-arány)
BELL_PROFILE = [(0.0, 1.0), (0.12, 0.62), (0.30, 0.38), (1.0, 0.0)]
# onion2 tagolása a sisak magasságában: alsó hagyma vége, lámpás vége; a lámpás és a kis hagyma
# szélessége a toronyhoz képest
ONION2_SPLIT, ONION2_LANTERN, ONION2_LANTERN_R, ONION2_TOP_R = 0.50, 0.64, 0.30, 0.55


# k20 (a tulajdonos: „a templom tornya bele van süllyedve a templomba”): a templomhajó gerince
# legfeljebb a toronytest magasságának ennyi része (az OSM-magasság a toronnyal együtt értendő)
NAVE_SHARE = 0.62


def church_nave_height(height: float, t: "Tower", base_z: float, plinth: float = 0.0) -> float:
    """A templomhajó teljes (gerincig mért) magassága a talpától: a lejtő miatti lábazat
    (`plinth`, terrain.seat_buildings) és fölötte az OSM-é, de legfeljebb a torony lábazat
    fölötti testének NAVE_SHARE-része (Codex/Fowler k20: a korlát a lábazatot is elnyelte, a
    lejtős Preobrazsenszka hajója a felső oldalon 9 m-re zsugorodott)."""
    return plinth + min(height - plinth, NAVE_SHARE * (t.top_z - base_z - plinth))


# Székesfehérvár k2 (#428): a kéttornyos homlokzat (a székesegyház: „a nyugati főhomlokzatot két
# hatalmas torony uralja”, docs/szekesfehervar-muemlek-referenciak.md) – a két torony a nyugati vég
# két sarkán, egyenként a hajó szélességének ennyi része (4–10 m), köztük a homlokzat
TWIN_SIDE_SHARE = 0.3
TOWER_COUNTS = (1, 2)  # a műemlék `towers` mezője (scene.attach_landmarks)


def tower(ring: list[tuple[float, float]], base_z: float, height: float,
          total_m: float | None = None, spire: str = "onion", *, slot: int = 0,
          count: int = 1) -> Tower:
    """Négyzetes torony a hajó tengelyének nyugati végén, a templomnál jóval magasabban,
    sisakkal. `total_m`: a műemlék valódi magassága a keresztig (docs/muemlek-referenciak.md),
    ebből a sisak `spire` típus szerinti része. `count` = 2 (#428): kéttornyos homlokzat, a
    `slot` (0, 1) a nyugati vég két sarka közül választ; a magasság mindkettőnél ugyanaz."""
    if count not in TOWER_COUNTS or not 0 <= slot < count:
        raise ValueError(f"tower: count ∈ {TOWER_COUNTS}, 0 ≤ slot < count ({count}, {slot})")
    ax = nave_axis(ring)  # k20: a hajó hossztengelyén, vele együtt fordulva
    front = (-ax.u[0], -ax.u[1])
    width = ax.w_hi - ax.w_lo
    if count == 1:
        side = min(max(min(ax.hi - ax.lo, width) * 0.6, 4.0), 10.0)
        half, mid = side / 2, (ax.w_lo + ax.w_hi) / 2
    else:  # a két sarokra, egymást nem fedve (a keskeny hajón is legfeljebb a fele)
        side = min(max(width * TWIN_SIDE_SHARE, 4.0), 10.0, width / 2)
        half = side / 2
        mid = ax.w_lo + half if slot == 0 else ax.w_hi - half
    along = ax.lo + half  # a hosszabb tengely nyugati végére
    base = [ax.at(along - half, mid - half), ax.at(along + half, mid - half),
            ax.at(along + half, mid + half), ax.at(along - half, mid + half)]
    if total_m is not None:
        total = total_m * LANDMARK_TOWER_SCALE
        top = base_z + total * (1.0 - SPIRE_SHARE[spire])
        return Tower(base=base, top_z=top, spire_z=base_z + total, front=front)
    top = base_z + max(2.2 * height, height + 15.0)
    return Tower(base=base, top_z=top, spire_z=top + max(side * 1.2, 6.0), front=front)


def massing(b: dict) -> tuple[float, Tower | None]:
    """Az (ültetett, terrain.seat_buildings) épület teljes, talpától a gerincig mért
    magassága, templomnál a toronnyal: a Blender építése, a címke tűje és a render előtti
    ellenőrzés közös receptje (Fowler k20: a három helyen külön számolt torony és hajó
    eltért, a tű a tető fölött lebegett vagy a tetőbe ért). A stílus szerinti magasítás csak
    a lábazat fölötti házra vonatkozik (review k9); a panel és a templom nem magasodik."""
    plinth, kind = b.get("plinth", 0.0), b.get("kind", "yes")
    if is_church(kind, b.get("name")):
        t = church_towers(b)[0]  # #428: kéttornyosnál is egyforma magasak
        return church_nave_height(b["height"], t, b["base_z"], plinth), t
    factor = building_style(b["id"], b["year"], kind)[2]
    return plinth + (b["height"] - plinth) * factor, None


def church_towers(b: dict) -> list[Tower]:
    """A templom tornyai (#428): a műemlék `towers` mezője szerint egy vagy két torony. A Blender
    építése és a plan_check belógó-torony ellenőrzése (check_tower_intrusion) a teljes listát
    nézi; a massing – és vele a címke tűje, a hajó magassága – az elsőt (a két torony egyforma
    magas)."""
    lm = b.get("landmark") or {}
    count = lm.get("towers", 1)
    return [tower([tuple(p) for p in b["footprint"]], b["base_z"], b["height"],
                  total_m=lm.get("tower_m"), spire=lm.get("spire", "onion"), slot=k,
                  count=count) for k in range(count)]
