"""Tetőformák: kontyolt tető (a lábnyomot a súlypontja felé zsugorítva megemelt gerinc-sokszög),
nyeregtető (#545: a lábnyom hosszabb tengelyével párhuzamos gerinc, két sík tetőlap, oromfalak) és
lapos tető.

A kontyolt tető domború lábnyomra pontos; homorúra (L alak) közelítés, messziről nem látszik.
A nagy alapterületű épületek (tömbházak, csarnokok) lapos tetőt kapnak. A konfig `roof_forms`
kapcsolójával (#545) a forma a scene.json-sor `roof_shape` mezőjéből jön (roof_form: az OSM
`roof:shape`, ennek híján típus, kor és alapterület szerint); kapcsoló nélkül a régi szabály.
"""

import math
from dataclasses import dataclass, replace

from .geo import centroid
from .osm import signed_area

FLAT_ROOF_MIN_AREA_M2 = 700.0
RIDGE_RATIO = 0.35  # a gerinc-sokszög mérete az eresz arányában
ROOF_PITCH = 0.7  # tetőmagasság / fél-szélesség: meredek, messziről is látszó tető (Latos)
MIN_ROOF_M, MAX_ROOF_M = 1.0, 8.0
MIN_WALL_M = 2.5


@dataclass(frozen=True)
class HipRoof:
    ridge: list[tuple[float, float]]
    ridge_z: float


@dataclass(frozen=True)
class GableRoof:
    """Nyeregtető (#545): a gerinc az `u` tengellyel párhuzamos, a v = `mid` egyenesen (v a
    lábnyom pontjának `u`-ra merőleges koordinátája); a tető magassága egy pont fölött
    eresz + (ridge_z − eresz) · (1 − |v − mid| / half)."""
    u: tuple[float, float]
    mid: float
    half: float
    ridge_z: float


def hip_roof(ring: list[tuple[float, float]], eave_z: float,
             ridge_ratio: float = RIDGE_RATIO,
             max_area: float = FLAT_ROOF_MIN_AREA_M2) -> HipRoof | None:
    area = abs(signed_area(ring))
    if area >= max_area:
        return None
    cx, cy = centroid(ring)
    ridge = [(cx + (x - cx) * ridge_ratio, cy + (y - cy) * ridge_ratio) for x, y in ring]
    height = min(max(ROOF_PITCH * math.sqrt(area) / 2, MIN_ROOF_M), MAX_ROOF_M)
    return HipRoof(ridge=ridge, ridge_z=eave_z + height)


def gable_roof(ring: list[tuple[float, float]], eave_z: float) -> GableRoof | None:
    """Nyeregtető a legkisebb befoglaló téglalap hosszabb oldalával párhuzamos gerinccel; a
    tetőmagasság a fél szélességből, mint a kontyolté (ROOF_PITCH, MIN_ROOF_M–MAX_ROOF_M)."""
    from .style import _rectangle_axis

    ux, uy = _rectangle_axis(ring)
    vs = [-x * uy + y * ux for x, y in ring]
    lo, hi = min(vs), max(vs)
    if hi - lo < 1e-6:
        return None
    half = (hi - lo) / 2
    height = min(max(ROOF_PITCH * half, MIN_ROOF_M), MAX_ROOF_M)
    return GableRoof(u=(ux, uy), mid=(lo + hi) / 2, half=half, ridge_z=eave_z + height)


def _gable_side(roof: GableRoof, p: tuple[float, float]) -> float:
    return -p[0] * roof.u[1] + p[1] * roof.u[0] - roof.mid


def gable_z(roof: GableRoof, eave_z: float, p: tuple[float, float]) -> float:
    """A nyeregtető magassága a lábnyom `p` pontja fölött."""
    t = min(abs(_gable_side(roof, p)) / roof.half, 1.0)
    return eave_z + (roof.ridge_z - eave_z) * (1.0 - t)


Point3 = tuple[float, float, float]


def gable_faces(ring: list[tuple[float, float]], eave_z: float, roof: GableRoof
                ) -> tuple[list[list[Point3]], list[list[Point3]]]:
    """(tetőlapok, oromfalak) sarokpontjai: a lábnyom a gerinc egyenesével két részre vágva
    (Sutherland–Hodgman), mindkét rész a saját síkjára emelve; az oromfal az eresz fölött a fal
    és a tető közti rész (téglalap lábnyomon a két háromszög, homorún a ferde tetejű falszakaszok
    is). Az óramutatóval ellentétes lábnyomon a lapok kifelé néznek, mint a fal."""
    def cut(a, b):
        sa, sb = _gable_side(roof, a), _gable_side(roof, b)
        t = sa / (sa - sb)
        return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)

    def lift(p):
        return (p[0], p[1], gable_z(roof, eave_z, p))
    edges = list(zip(ring, ring[1:] + ring[:1], strict=True))
    roofs, walls = [], []
    for sign in (1.0, -1.0):
        poly = []
        for a, b in edges:
            ina, inb = sign * _gable_side(roof, a) >= 0, sign * _gable_side(roof, b) >= 0
            if ina:
                poly.append(a)
            if ina != inb:
                poly.append(cut(a, b))
        if len(poly) >= 3:
            roofs.append([lift(p) for p in poly])
    for a, b in edges:
        top = [lift(b)]
        if _gable_side(roof, a) * _gable_side(roof, b) < 0:
            top.append(lift(cut(b, a)))
        top.append(lift(a))
        if all(p[2] - eave_z <= 1e-6 for p in top):
            continue  # ereszoldali fal: nincs fölötte oromfal
        walls.append([(a[0], a[1], eave_z), (b[0], b[1], eave_z), *top])
    return roofs, walls


Roof = HipRoof | GableRoof
ROOF_FLAT, ROOF_GABLE, ROOF_HIP = "flat", "gable", "hip"
ROOF_SHAPES = (ROOF_FLAT, ROOF_GABLE, ROOF_HIP)


def _pitched(ring: list[tuple[float, float]], shape: str | None) -> Roof | None:
    """A tető 0 ereszmagasságon: `shape` None a régi szabály (kontyolt FLAT_ROOF_MIN_AREA_M2
    alatt), „hip” és „gable” alapterülettől függetlenül, „flat” None."""
    if shape is None:
        return hip_roof(ring, eave_z=0.0)
    if shape == ROOF_HIP:
        return hip_roof(ring, eave_z=0.0, max_area=math.inf)
    if shape == ROOF_GABLE:
        return gable_roof(ring, eave_z=0.0)
    return None


def house_profile(ring: list[tuple[float, float]], base_z: float,
                  height: float, plinth: float = 0.0,
                  shape: str | None = None) -> tuple[float, Roof | None]:
    """(ereszmagasság, tető | None). Az OSM `height` a tetőt is tartalmazza, ezért a
    tető sosem lóg túl a teljes magasságon: a fal legalább MIN_WALL_M, a tető a
    maradékba fér. Ha a ház ehhez túl alacsony (pl. garázs), lapos tetőt kap. A lejtős
    telek lábazata (`plinth`, terrain.seat_buildings; a `height` tartalmazza) fölött mérve
    (2026-11-02: a talptól mérve a lejtő felől csak a tető látszott, „a földben vannak”).
    `shape` (#545): a roof_form formája; None a régi szabály (_pitched)."""
    probe = _pitched(ring, shape)
    above = height - plinth
    if probe is None or above < MIN_WALL_M + MIN_ROOF_M:
        return base_z + height, None
    rise = min(probe.ridge_z, above - MIN_WALL_M)
    eave_z = base_z + height - rise
    return eave_z, replace(probe, ridge_z=base_z + height)


# #545 (rendező 2026-11-21: „nagy cserepes, de lapos tetejű épületek, ami biztos nem jó”): a konfig
# `roof_forms` kapcsolójával a tetőforma a roof_form szabálya, a lapos tető pedig sosem cserépszínű
# (style.roof_rgb_of). Az OSM `roof:shape` értékei a három modellforma szerint; a többi
# (skillion, dome, round …) címke nélkülinek számít.
OSM_ROOF_SHAPES = {
    "flat": ROOF_FLAT,
    "gabled": ROOF_GABLE, "saltbox": ROOF_GABLE, "gambrel": ROOF_GABLE,
    "hipped": ROOF_HIP, "half-hipped": ROOF_HIP, "half_hipped": ROOF_HIP, "pyramidal": ROOF_HIP,
    "mansard": ROOF_HIP, "side_hipped": ROOF_HIP, "tented": ROOF_HIP,
}
# lapos a garázs, a melléképület és a csarnok (style.HALL_KINDS); docs/kutatas-szekesfehervar-
# k16.md 4.4: az OSM-ben 35/35 garázs lapos
FLAT_ROOF_KINDS = frozenset({"garage", "garages", "carport", "shed", "roof"})
# a lakóház alapterülettől függetlenül magas tetős (a sorház egy OSM-sokszög is lehet, 700 m²
# fölött is); a sorház nyeregtetős (OSM: 91/91)
HOUSE_KINDS = frozenset({"house", "detached", "residential", "terrace", "semidetached_house",
                         "bungalow", "farm"})
GABLE_KINDS = frozenset({"terrace"})
ROOF_FORM_FIELDS = ("gable_before", "hip_before", "source")
GABLE_BEFORE, HIP_BEFORE = 1918.0, 1990.0  # a roof_forms alapértékei (a kutatás 4.4 táblája)


def roof_form(kind: str, year: float, area: float, osm_shape: str | None,
              spec: dict, *, church: bool = False, wood: bool = False) -> str:
    """A tetőforma (ROOF_SHAPES) a `roof_forms` szabálya szerint (docs/kutatas-szekesfehervar-
    k16.md 4.4): 0) a faház (`wood`: a sor `wood_until`-ja) nyeregtetős – egy háló szolgálja a
    fa- és a későbbi korszakot, a lapos fatető pedig nem valószerű (Szfv: 7 ház, köztük a mai
    lapos tetős OSM-címkéjű 216407028); 1) az OSM `roof:shape` (OSM_ROOF_SHAPES); 2) a templomhajó
    nyeregtetős (a
    torony és a sisak logikája nem változik; a kapcsoló nélkül a 700 m² fölötti hajó lapos volt,
    a székesegyház felmért cseréppirosával); 3) lapos a garázs, a melléképület, a csarnok és a
    lakótelepi panel (style.is_panel); 4) a sorház nyereg; 5) a lakóház (HOUSE_KINDS) és a
    FLAT_ROOF_MIN_AREA_M2 alatti épület magas tetős: `gable_before` előtt nyereg (barokk és 19.
    századi polgárház, falusias ház), `hip_before` előtt kontyolt (villa, Kádár-kocka sátortető),
    utána nyereg; 6) a többi (nagy üzlet, iskola, raktár) lapos."""
    from .style import HALL_KINDS, is_panel

    if wood:
        return ROOF_GABLE
    if (tagged := OSM_ROOF_SHAPES.get(osm_shape or "")) is not None:
        return tagged
    if church:
        return ROOF_GABLE
    if kind in FLAT_ROOF_KINDS or kind in HALL_KINDS or is_panel(kind, year):
        return ROOF_FLAT
    if kind in GABLE_KINDS:
        return ROOF_GABLE
    if kind not in HOUSE_KINDS and area >= FLAT_ROOF_MIN_AREA_M2:
        return ROOF_FLAT
    if year < spec.get("gable_before", GABLE_BEFORE):
        return ROOF_GABLE
    return ROOF_HIP if year < spec.get("hip_before", HIP_BEFORE) else ROOF_GABLE


def apply_roof_forms(rows: list[dict], osm_shapes: dict[int, str], spec: dict | None) -> int:
    """A `roof_shape` mező (roof_form) a scene.json soraira, ha a konfigban van `roof_forms`
    (`spec`). `osm_shapes`: az OSM `roof:shape` azonosító szerint. A végleges évvel számol, ezért
    a prepare utolsó lépései közt fut. A beállított sorok száma."""
    from .style import is_church

    if spec is None:
        return 0
    for b in rows:
        area = abs(signed_area([tuple(p) for p in b["footprint"]]))
        b["roof_shape"] = roof_form(b.get("kind", "yes"), b["year"], area,
                                    osm_shapes.get(b["id"]), spec,
                                    church=is_church(b.get("kind", "yes"), b.get("name")),
                                    wood=b.get("wood_until") is not None)
    return len(rows)


def building_roof(b: dict) -> tuple[float, Roof | None]:
    """(ereszmagasság, tető | None) egy scene.json-sorra, ahogy a Blender építi
    (blender/scenekit/buildings.build_buildings): a lakótelepi panel lapos tetős (a teljes
    magasságon), a többi house_profile a lábazattal. Fowler/Google k23 #14: a
    plan_check.check_wall_visible is ezt hívja, nem a döntés másolatát. #545: a `roof_shape`
    mező (apply_roof_forms) adja a formát; a túl alacsony ház így is lapos (house_profile)."""
    from .style import is_panel, massing

    height, _tower = massing(b)
    shape = b.get("roof_shape")
    if shape == ROOF_FLAT or (shape is None and is_panel(b.get("kind", "yes"), b["year"])):
        return b["base_z"] + height, None
    return house_profile([tuple(p) for p in b["footprint"]], b["base_z"], height,
                         b.get("plinth", 0.0), shape=shape)


def growth_eave(b: dict) -> float | None:
    """A kinövés eresze (timeline.building_z `eave`): a kontyolt tetős ház fala eddig nő ki
    előbb, a tető utána (k24, #253). A lapos tetős épület és a templom (a torony a hajó eresze
    fölött) egészben nyúlik: None. A Blender Grow node-ja és a plan_check is ezt használja."""
    from .style import is_church

    eave, roof = building_roof(b)
    return None if roof is None or is_church(b.get("kind", "yes"), b.get("name")) else eave


def growth_top(b: dict) -> float:
    """A kinövés felső határa (grow.GrowRow.top, a Blender Grow node `eave` attribútuma;
    Fowler/Google k24 #3): az eresz (growth_eave), eresz nélkül (lapos tető, templom) a háló
    legfelső pontja – a talp + a style.massing magassága, templomnál a torony sisakjának
    csúcsa, ha az magasabb. A Blender eddig a háló legmagasabb csúcsát (`tall`) írta, a Python
    a massing magasságát: a 550 eresz nélküli szentendrei épületből 16 templomnál (a toronnyal)
    21–40 m-rel eltért; ez a képlet mind az 550-en a hálóval azonos (1e-4 m-en belül)."""
    from .style import massing

    if (eave := growth_eave(b)) is not None:
        return eave
    height, tower = massing(b)
    top = b["base_z"] + height
    if tower is None and (kind := _hall_roof(b)) is not None:  # k7 (#492), k8 (#502)
        top += HALL_TOOTH_H_M if kind == HALL_ROOF_SAWTOOTH else HALL_SKYLIGHT_H_M
    return top if tower is None else max(top, tower.spire_z)


# Székesfehérvár k7 (#492, kritika-szekesfehervar-k6 P2-2: a GYÁRVÁROS második felében az Ikarus-
# csarnok 37 710 m²-es lapos teteje egy tagolatlan barna lap volt a kép alsó közepén): a nagy,
# lapos tetős csarnok tagolt tetőt kap. k8 (#502, Codex k7 P2: a k7-ben minden 20 000 m² fölötti
# csarnok fűrészfogas lett, általános szabállyal): a tető fajtája az épület kifejezett tulajdonsága
# (`hall_roof`), a konfig forrásolt, korszakfüggő szabályaiból (`hall_roofs`, apply_hall_roofs):
# - HALL_ROOF_SAWTOOTH: fűrészfogas (shed) tető – a hosszabb tengellyel párhuzamos,
#   HALL_TOOTH_SPACING_M-enként ismétlődő, HALL_TOOTH_W_M széles, HALL_TOOTH_H_M magas fogak; a
#   ferde lap világos fedés, a függőleges lap üvegsor;
# - HALL_ROOF_SKYLIGHT (kritika-szekesfehervar-k7 P3-3: az 1997-es ipari park csarnokai ne
#   nézzenek ki úgy, mint az 1960-as Ikarus): sík, világos tető (style.HALL_LIGHT_ROOF_RGB),
#   HALL_SKYLIGHT_SPACING_M-enként HALL_SKYLIGHT_W_M széles, lapos bevilágító sávval.
HALL_ROOF_SAWTOOTH = "sawtooth"
HALL_ROOF_SKYLIGHT = "skylight"
HALL_ROOF_KINDS = (HALL_ROOF_SAWTOOTH, HALL_ROOF_SKYLIGHT)
HALL_TEETH_M2 = 20_000.0  # a szabály alapértelmezett `min_m2`-je
HALL_TOOTH_SPACING_M = 14.0
HALL_TOOTH_W_M = 7.0
HALL_TOOTH_H_M = 2.0
HALL_TOOTH_MARGIN_M = 4.0  # a fogsor ennyivel a fal előtt ér véget
HALL_TOOTH_MIN_M = 10.0  # ennél rövidebb fog nem kerül a tetőre
HALL_SKYLIGHT_SPACING_M = 30.0
HALL_SKYLIGHT_W_M = 3.0
HALL_SKYLIGHT_H_M = 0.3  # a sáv ennyivel a tető fölött (nem z-harcol a tetővel)


def hall_roof_of(b: dict, rules: list[dict]) -> str | None:
    """Az épület csarnoktetőjének fajtája a konfig `hall_roofs` szabályaiból (az első illeszkedő):
    csarnok (style.HALL_KINDS), legalább `min_m2` (alapból HALL_TEETH_M2) alapterület, és az éve
    (`year`) a szabály [from, to) korszakában."""
    from .style import HALL_KINDS

    if b.get("kind", "yes") not in HALL_KINDS:
        return None
    area = abs(signed_area([tuple(p) for p in b["footprint"]]))
    for r in rules:
        if (area >= r.get("min_m2", HALL_TEETH_M2) and r.get("from", -math.inf) <= b["year"]
                < r.get("to", math.inf)):
            return r["roof"]
    return None


def apply_hall_roofs(rows: list[dict], rules: list[dict]) -> int:
    """A `hall_roof` tulajdonság a scene.json soraira (hall_roof_of; a nem illeszkedőről törli);
    a beállított sorok száma."""
    n = 0
    for b in rows:
        if (kind := hall_roof_of(b, rules)) is None:
            b.pop("hall_roof", None)
        else:
            b["hall_roof"], n = kind, n + 1
    return n


def _hall_roof(b: dict) -> str | None:
    """A lapos tetős épület kifejezett csarnoktetője (`hall_roof`), különben None."""
    kind = b.get("hall_roof")
    return kind if kind in HALL_ROOF_KINDS and building_roof(b)[1] is None else None


def has_hall_teeth(b: dict) -> bool:
    """Fűrészfogas tetőt kap-e az épület: `hall_roof` „sawtooth”, lapos tető (building_roof)."""
    return _hall_roof(b) == HALL_ROOF_SAWTOOTH


def _band_intervals(loc: list[tuple[float, float]], low: float, top: float
                    ) -> list[tuple[float, float]]:
    """Az a-tengely szakaszai, ahol a [low, top] sáv teljes szélessége a lábnyomon belül van
    (k8 #502, Codex k7 P2: a k7 a fogat csak a középvonalán vágta, ferde vagy homorú peremnél a
    fog sarka kilógott). A metszet szélei a csúcsok magasságai közt lineárisan mozognak, ezért elég
    a részsávok két szélén vett metszetek közös része."""
    cs = sorted({low, top, *(c for _, c in loc if low < c < top)})

    def inside(c):
        cuts = sorted(a0 + (a1 - a0) * (c - c0) / (c1 - c0)
                      for (a0, c0), (a1, c1) in zip(loc, loc[1:] + loc[:1], strict=True)
                      if (c0 <= c < c1) or (c1 <= c < c0))
        return list(zip(cuts[0::2], cuts[1::2], strict=False))

    def meet(xs, ys):
        out = []
        for a0, a1 in xs:
            for b0, b1 in ys:
                if (lo := max(a0, b0)) < (hi := min(a1, b1)):
                    out.append((lo, hi))
        return out

    eps = 1e-6 * max(top - low, 1.0)
    got = None
    for c0, c1 in zip(cs, cs[1:], strict=False):  # a részsáv két szélén, kicsit beljebb
        for c in (c0 + eps, c1 - eps):
            got = inside(c) if got is None else meet(got, inside(c))
    return got or []


def _hall_strips(b: dict, spacing: float, w: float, margin: float, min_len: float
                 ) -> tuple[list[tuple[float, float, float, float]], tuple[float, float],
                            tuple[float, float]]:
    """A tető sávjai helyi koordinátában: [(a0, a1, low, top)], a lábnyom hosszabb tengelye (u)
    és a merőleges (v) – a sáv a lábnyomon belül, a faltól `margin`-nyira."""
    from .style import _rectangle_axis

    ring = [tuple(p) for p in b["footprint"]]
    ux, uy = _rectangle_axis(ring)
    vx, vy = -uy, ux
    loc = [(p[0] * ux + p[1] * uy, p[0] * vx + p[1] * vy) for p in ring]
    lo, hi = min(c for _, c in loc), max(c for _, c in loc)
    out = []
    c = lo + spacing / 2
    while c + w / 2 <= hi - margin:
        low, top = c - w / 2, c + w / 2
        if low >= lo + margin:
            for s0, s1 in _band_intervals(loc, low - margin, top + margin):
                s0, s1 = s0 + margin, s1 - margin
                if s1 - s0 >= min_len:
                    out.append((s0, s1, low, top))
        c += spacing
    return out, (ux, uy), (vx, vy)


def hall_roof_faces(b: dict) -> list[tuple[list[tuple[float, float, float]], str]]:
    """A csarnoktető lapjai (`hall_roof`, lapos tetőn; különben üres): (sarokpontok, fajta) – a
    fajta „roof” (a fog ferde fedése és végei) vagy „glass” (a fog üvegsora, a bevilágító sáv).
    A fogak és a sávok a lapos tető (building_roof eresze) fölött, teljes alaprajzukkal a lábnyomon
    belül (_band_intervals)."""
    kind = _hall_roof(b)
    if kind is None:
        return []
    z = building_roof(b)[0]
    tooth = kind == HALL_ROOF_SAWTOOTH
    strips, (ux, uy), (vx, vy) = _hall_strips(
        b, HALL_TOOTH_SPACING_M if tooth else HALL_SKYLIGHT_SPACING_M,
        HALL_TOOTH_W_M if tooth else HALL_SKYLIGHT_W_M, HALL_TOOTH_MARGIN_M, HALL_TOOTH_MIN_M)

    def world(a, c, h):
        return (a * ux + c * vx, a * uy + c * vy, h)
    out = []
    for s0, s1, low, top in strips:
        if not tooth:
            h = z + HALL_SKYLIGHT_H_M
            out.append(([world(s0, low, h), world(s1, low, h), world(s1, top, h),
                         world(s0, top, h)], "glass"))
            continue
        h = z + HALL_TOOTH_H_M
        out.append(([world(s0, low, z), world(s1, low, z), world(s1, top, h),
                     world(s0, top, h)], "roof"))
        out.append(([world(s0, top, h), world(s1, top, h), world(s1, top, z),
                     world(s0, top, z)], "glass"))
        out.append(([world(s0, low, z), world(s0, top, h), world(s0, top, z)], "roof"))
        out.append(([world(s1, low, z), world(s1, top, z), world(s1, top, h)], "roof"))
    return out


def hall_teeth(b: dict) -> list[tuple[list[tuple[float, float, float]], str]]:
    """A fűrészfogas tető lapjai (hall_roof_faces, csak „sawtooth” tetőn)."""
    return hall_roof_faces(b) if has_hall_teeth(b) else []


def hall_roof_cover(b: dict) -> float:
    """A tetőnek a fogak vagy a bevilágító sávok alaprajzával ténylegesen lefedett része (0..1;
    k8 #502, Codex k7 P2: a check_flat_roofs mentessége a létrejött geometriát mérje, ne a
    jogosultságot)."""
    if (kind := _hall_roof(b)) is None:
        return 0.0
    tooth = kind == HALL_ROOF_SAWTOOTH
    strips = _hall_strips(b, HALL_TOOTH_SPACING_M if tooth else HALL_SKYLIGHT_SPACING_M,
                          HALL_TOOTH_W_M if tooth else HALL_SKYLIGHT_W_M, HALL_TOOTH_MARGIN_M,
                          HALL_TOOTH_MIN_M)[0]
    area = abs(signed_area([tuple(p) for p in b["footprint"]]))
    return sum((s1 - s0) * (top - low) for s0, s1, low, top in strips) / area if area else 0.0
