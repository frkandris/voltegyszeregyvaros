"""A Blender-shaderek és a Python-oldal (render előtti ellenőrzés, tesztek) közös képletei, egyszer
leírva (k14 Fowler #1, Google #5, #70: a `road_color`, `mud_band` Python-tükrök csak a
tesztekben futottak, a shader csendben eltérhetett tőlük).

A képletek egy „node-építő” felületen (`nb.math(művelet, a, b, clamp=False)`, mint a
blender/scenekit/common.NodeBuilder) íródnak: a Blender-oldal node-okat épít belőlük, a Python a
`NUM` számoló építővel ugyanazt értékeli ki számokon."""

import math


class NumericBuilder:
    """A NodeBuilder.math számoló megfelelője (a Blender Math node műveletei)."""

    def math(self, op: str, a: float, b: float, clamp: bool = False) -> float:
        a, b = float(a), float(b)
        value = {
            "ADD": lambda: a + b,
            "SUBTRACT": lambda: a - b,
            "MULTIPLY": lambda: a * b,
            "DIVIDE": lambda: a / b if b else 0.0,  # a Blender 0-val osztva 0-t ad
            # a Blender negatív alapot csak egész kitevőre hatványoz (Codex k14)
            "POWER": lambda: a ** b if a >= 0 or b == int(b) else 0.0,
            "MINIMUM": lambda: min(a, b),
            "MAXIMUM": lambda: max(a, b),
            "LESS_THAN": lambda: 1.0 if a < b else 0.0,
            "GREATER_THAN": lambda: 1.0 if a > b else 0.0,
            "FLOOR": lambda: float(math.floor(a)),
        }[op]()
        return min(max(value, 0.0), 1.0) if clamp else value


NUM = NumericBuilder()


def smooth01(nb, t):
    """smoothstep a 0..1-re szorított `t`-n: t²(3 − 2t)."""
    t = nb.math("MINIMUM", nb.math("MAXIMUM", t, 0.0), 1.0)
    return nb.math("MULTIPLY", nb.math("MULTIPLY", t, t), nb.math("SUBTRACT", 3.0,
                                                                 nb.math("MULTIPLY", 2.0, t)))


def ramp(nb, value, lo: float, width: float):
    """(value − lo) / width, 0..1-re szorítva."""
    return nb.math("DIVIDE", nb.math("SUBTRACT", value, lo), width, clamp=True)


def layer_value(nb, code, *, step: float, base: float, offset: float):
    """A korszakhű réteg kódjából az érték (év vagy filmidő): alap + (kód − eltolás)·lépés
    (landuse.LayerCode.decode, terrain.year_layer)."""
    return nb.math("ADD", nb.math("MULTIPLY", nb.math("SUBTRACT", code, offset), step), base)


def layer_shown(nb, current, value, fade: float):
    """Mennyire látszik a réteg pixele (0..1): a `current` `fade` alatt éri el az értékét."""
    return ramp(nb, current, value, fade)


def street_shown(nb, current, value, code_alpha, fade: float):
    """k11 (#518): az útréteg egy texelének látszása (0..1): a kódja (`value`, a `code_alpha`
    0..1-es alfából) `fade` alatt úszik be, a kód nélküli texel (alfa 0) nem látszik. A shader a
    négy szomszéd texelét bilineárisan mossa (terrain.year_layer), a plan_check ugyanígy
    (surface_checks.street_factor_share)."""
    return nb.math("MULTIPLY", layer_shown(nb, current, value, fade),
                   nb.math("GREATER_THAN", code_alpha, 0.002))


# k7 (#495): a lefedettség (0..1) ennyitől ennyi szélességben nő 0 → 1-re. k8 (#498): a G már az
# elmosott mező (landuse.cover_field, a szegélyen ~0,28/texel), a 0,2-es sáv így ~0,7 texel
COVER_EDGE = (0.4, 0.2)


# k10 (#513): az útréteg látszása az élsimított lefedettség (landuse.render_street_cover) lineáris
# mintájából: 0,25-től 0,55-ig vált. A pixelnyi (1 px széles) út a két texel közt 0,5-ös mintán is
# 0,83-ig látszik; a szegély a 0,4-es szintvonal körül sima (a Closest alfa-lépcső helyett).
# k11 (#520, kritika-szekesfehervar-k10 P3-3: a nagytotálon sűrűbb, világosabb földúthálózat): a
# 0,25-ös küszöb az utat a valódi lefedettségénél 1,2-szer szélesebbre, teljes színnel rajzolta
# (Szfv streets: Σ látszás 260 174 texel, Σ lefedettség 216 024; a k9 a fekete szegélyű lineáris
# színnel ~0,75 · 219 504). A látszás most maga a lefedettség (valódi élsimítás, nincs küszöb):
# a szegély a 0,5-ös szintvonal, a vékony út a valódi szélességével halványul
STREET_EDGE = (0.0, 1.0)


def street_far(nb, dist, near: float, far: float, keep: float):
    """Szfv k12 (#528a, kritika-szekesfehervar-k11 P3-1: a 25–34 km-es visszapörgetésen a távoli
    úthálózat a k9-nek 1,3–2,7-szerese): az útréteg látszásának szorzója a látótávon (`dist`, m) –
    `near` alatt 1, `far` fölött `keep`, köztük smoothstep (terrain.grass_material,
    `terrain.street_far`)."""
    t = nb.math("DIVIDE", nb.math("SUBTRACT", dist, near), far - near)
    return nb.math("SUBTRACT", 1.0, nb.math("MULTIPLY", 1.0 - keep, smooth01(nb, t)))


def street_edge(nb, coverage):
    """Az útréteg pixelének látszása (0..1) az élsimított lefedettségből (0..1)."""
    return ramp(nb, coverage, STREET_EDGE[0], STREET_EDGE[1])


def cover_edge(nb, green):
    """A talajréteg pixelének látszása a lineárisan mintázott lefedettségből (k7, #495; a
    ground_fine.png G csatornája 0..1-ben, k8 #498 óta az elmosott lefedettség,
    landuse.cover_field): a 0,5-ös szintvonal körül COVER_EDGE szélességben simán vált, így a
    szegély a pixellépcső helyett a mező sima szintvonala."""
    return ramp(nb, green, COVER_EDGE[0], COVER_EDGE[1])


def own_code_time(nb, value, own_coarse, own, step: float, frac=0.0):
    """k10 (#514, Codex k9 P2, landuse.py:1303): a lépcső `value` ideje, de ha a kódja a texel
    saját durva kódja (`own_coarse`, a két érték fél lépésen belül), akkor a saját finom ideje
    (`own`): az egykódos ablak a finom időzítéssel jelenik meg (a k9-ben a 12,002 s-os udvar már
    11,75 s-kor teljes volt). k11 (#518): a más kódú lépcső ideje `value` + `frac` · lépés (a
    lépcső elemének finom ideje, step_fracs), nem a lefelé kerekített durva kód."""
    d = nb.math("SUBTRACT", value, own_coarse)
    same = nb.math("LESS_THAN", nb.math("MULTIPLY", d, d), (step / 2) ** 2)
    at = nb.math("ADD", value, nb.math("MULTIPLY", frac, step))
    return nb.math("ADD", at, nb.math("MULTIPLY", same, nb.math("SUBTRACT", own, at)))


# k11 (#518, Codex k10 P2, surface_checks.py:945: a Szfv udvarszegélye az áttűnések belsejében
# 12,1%-ban, a beúszás közepén 12,5%-ban tengelyirányú, a határ 11,8%): a lépcsőkép korai és
# késői lépcsőjének ideje a durva (lefelé kerekített, 1,25 s-os) kód volt, a texel saját
# lépcsőjéé a finom idő. Egy elem így a saját
# texelein a finom idején, a szomszéd texelek lépcsőjében akár 1,25 s-mal korábban úszott be (a
# 0,25 s-os beúszásnál a szegély a texelrácsot követte). Most a ground_fine.png alfája a korai és
# a késői lépcső elemének finom idejét is hordozza, STEP_FRAC_LEVELS szinten (korai · 16 +
# késői; landuse.cover_steps_layer), az eltérés legfeljebb fél szint (~0,04 s). Így 10,4%
# (a közepén 10,9%, az álló állapotokban 11,75% → 10,1%).
STEP_FRAC_LEVELS = 16


def step_frac_level(fine: int) -> int:
    """A finom kód (0..255, a lépés 256-odai) STEP_FRAC_LEVELS szintre kerekítve (0..15)."""
    return min(STEP_FRAC_LEVELS - 1, round(fine / 17))


def step_fracs(nb, packed):
    """A ground_fine.png alfájából (`packed`: 0..1, = (korai · 16 + késői) / 255) a korai és a
    késői lépcső finom része a lépés egységében (step_frac_level · 17 / 256)."""
    a = nb.math("MULTIPLY", packed, 255.0)
    early = nb.math("FLOOR", nb.math("DIVIDE", nb.math("ADD", a, 0.5), 16.0), 0.0)
    late = nb.math("FLOOR", nb.math("SUBTRACT", nb.math("ADD", a, 0.5),
                                    nb.math("MULTIPLY", early, 16.0)), 0.0)
    return (nb.math("MULTIPLY", early, 17.0 / 256.0), nb.math("MULTIPLY", late, 17.0 / 256.0))


def cover_steps(nb, current, early, c_early, own, c_own, late, c_all, fade: float):
    """k9 (#505): a talajréteg lefedettsége (0..1) a `current` időben egy texel lépcsőfüggvényéből
    (landuse.cover_steps_layer): az `early` (a mosóablak legkorábbi) idejéig megjelent elemek
    elmosott lefedettsége `c_early`, a texel saját `own` idejéig `c_own`, a `late` (legkésőbbi)
    idejéig `c_all`; minden lépcső `fade` alatt úszik be (layer_shown). A terep-shader négy texel
    értékét bilineárisan mossa, és a cover_edge-dzsel vág: a szegély az akkor látszó elemek sima
    mezőjének szintvonala, nem a Closest évkód texelhatára."""
    step_early = nb.math("MULTIPLY", c_early, layer_shown(nb, current, early, fade))
    step_own = nb.math("MULTIPLY", nb.math("SUBTRACT", c_own, c_early),
                       layer_shown(nb, current, own, fade))
    step_late = nb.math("MULTIPLY", nb.math("SUBTRACT", c_all, c_own),
                        layer_shown(nb, current, late, fade))
    return nb.math("ADD", nb.math("ADD", step_early, step_own), step_late)


def fine_value(nb, value, fine_red, *, step: float, steps: int):
    """A finom kóddal pontosított érték (k24, #253): `value` + a finom kód (`fine_red`, a
    ground_fine.png R csatornája 0..1-ben, = finom kód/255) a kódlépés `steps`-edrészeiben
    (landuse.LayerCode.decode_fine, terrain.year_layer; Fowler/Google k24 #4)."""
    return nb.math("ADD", value, nb.math("MULTIPLY", fine_red, 255.0 / steps * step))


# k24 (#253, kritika-k23 P2-1: „a ház az első fél másodpercben lapos tetőként fekszik a füvön”):
# a talajtól arányosan nyúló házon a tető végig lapított volt, és a talp (base_z) a lejtő felső
# pontja alatt van (medián 1,7 m) – a 11 610 kinövő házból 11 607-nél átlag 14 kockán át látszott a
# tető, miközben a fal a terep fölött 1 m-nél alacsonyabb volt (tools/grow_measure.py, a Python-
# modellből mérve). Ezért a kinövés gyorsan indul (ease-out), előbb a fal nő ki, a tető csak utána
# emelkedik a falon, és a fedél (a tető lapjai) csak akkor látszik, ha a fal már legalább
# WALL_FIRST_M a lejtő felső pontja fölött. A timeline (building_z, lid_shown) és a Blender Grow
# node-csoportja ugyanezt a két képletet hívja (Fowler/Google k24 #4).
WALL_SHARE = 0.6  # a (lágyított) kinövés ennyi része alatt nő ki a fal a talptól az ereszig
ROOF_FROM = 0.4  # a tető a (lágyított) kinövés ettől a részétől a végéig emelkedik a fal tetején
WALL_FIRST_M = 1.0  # a tető lapjai csak ennyi falmagasság fölött látszanak (a lejtő felől mérve)


def house_growth(nb, grown):
    """(fal, tető): a növekedésből (0..1) a fal nyúlása (talptól az ereszig) és a tető
    emelkedése (eresztől a gerincig), 0..1. A görbe gyorsan indul (u = 1 − (1 − g)²), a fal
    WALL_SHARE-ig kész, a tető ROOF_FROM-tól nő."""
    left = nb.math("SUBTRACT", 1.0, grown)
    eased = nb.math("SUBTRACT", 1.0, nb.math("MULTIPLY", left, left))
    walls = nb.math("DIVIDE", eased, WALL_SHARE, clamp=True)
    roof = nb.math("DIVIDE", nb.math("SUBTRACT", eased, ROOF_FROM), 1.0 - ROOF_FROM, clamp=True)
    return walls, roof


def lid_hidden(nb, walls, span, slope_top):
    """1, ha a kinövő ház tetőlapjai (a fedél) még rejtettek: a fal (`walls`, house_growth) még
    nem kész, és a fal teteje (`span`·`walls`, a `span` a talptól az ereszig) a lejtő felső
    pontja (a talp fölött `slope_top`, terrain.seat_buildings) fölött WALL_FIRST_M-nél
    alacsonyabb; különben 0."""
    low = nb.math("LESS_THAN", nb.math("MULTIPLY", span, walls),
                  nb.math("ADD", slope_top, WALL_FIRST_M))
    return nb.math("MULTIPLY", nb.math("LESS_THAN", walls, 1.0), low)


def paved_year(nb, dist, *, core_year: float, outer_year: float, core_m: float, outer_m: float):
    """Az út burkolásának éve a magtól mért távolság szerint (#64): a belváros (core_m-en
    belül) core_year, outer_m-en túl outer_year, köztük arányosan."""
    t = ramp(nb, dist, core_m, outer_m - core_m)
    return nb.math("ADD", core_year, nb.math("MULTIPLY", t, outer_year - core_year))


def paved_done(nb, year, paved, fade: float):
    """Mennyire burkolt az út az `year` évben (0: földút, 1: a mai színe; #64)."""
    return ramp(nb, year, paved, fade)


def mud_top(nb, z, *, below: float, edge: float):
    """Az iszapsáv felső széle (#60): a `below` (árvízcsúcs) körül `edge` alatt fogy el."""
    return smooth01(nb, ramp(nb, nb.math("SUBTRACT", below + edge / 2, z), 0.0, edge))


def mud_band(nb, z, *, above: float, below: float, edge: float):
    """Az iszap ereje a `z` magasságon (#60): az `above` fölött `edge` alatt nő 0-ról 1-re, a
    `below` körül fogy el (smoothstep a két szélén). A vízmaszkos terepen az alsó él helyett a
    maszk áll (terrain.add_flood_mud), a felső (`mud_top`) ugyanez."""
    low = smooth01(nb, ramp(nb, z, above, edge))
    return nb.math("MULTIPLY", low, mud_top(nb, z, below=below, edge=edge))


def mud_band_masked(nb, z, dry, *, below: float, edge: float):
    """Az iszap ereje vízmaszkos terepen (#60): a meder széle a sima maszkból (`dry` = 1 −
    maszk, a mederben 0), a felső él mint a mud_band-é (terrain.add_flood_mud)."""
    return nb.math("MULTIPLY", dry, mud_top(nb, z, below=below, edge=edge))


def marsh_band(nb, z, top, dry, *, edge: float):
    """A mocsár ereje a `z` magasságon (#425, citylapse.marsh): a `top` (a kulcsolt felső él,
    socket is lehet) körül `edge` alatt fogy el, alul a `dry` (vízmaszkos terepen 1 − maszk, a
    mederben 0; maszk nélkül a vízszint fölötti rámpa) vágja (terrain.add_marsh)."""
    high = smooth01(nb, ramp(nb, nb.math("SUBTRACT", nb.math("ADD", top, edge / 2), z), 0.0,
                             edge))
    return nb.math("MULTIPLY", dry, high)


def marsh_pool_far(nb, pool, dist, *, near: float, far: float):
    """A mocsár vízfoltjainak mintája (`pool`, 0: nádas, 1: víz) a kamerától mért `dist`
    távolságon (k5 #476): `near` alatt a minta, `far` fölött összefüggő víz (1), köztük
    smoothstep – a nagytotálon a foltok nem zsugorodnak pixelnyi szemcsévé (terrain.add_marsh)."""
    t = smooth01(nb, ramp(nb, dist, near, far - near))
    return nb.math("ADD", pool, nb.math("MULTIPLY", nb.math("SUBTRACT", 1.0, pool), t))


def marsh_pool_gate(nb, pool, gate):
    """A foltminta kapuja (k8 #500, marsh.pattern_gate): 1-nél a minta (`pool`, a marsh_pool_far
    kimenete) változatlan, 0-nál összefüggő víz (1) – mix(1, pool, gate)."""
    return nb.math("ADD", nb.math("MULTIPLY", pool, gate), nb.math("SUBTRACT", 1.0, gate))


def marsh_island_top(nb, top, extra, dist, *, radius: float, edge: float):
    """A mocsár felső éle a sziget körül (k5 #478): a `top` (a mocsár éle) a sziget középpontjától
    mért `dist`-en `radius - edge`-ig `extra`-val magasabb, onnan `edge` alatt (smoothstep) a
    `top`-ra fogy – a gyűrű a terep mélyebb részeit önti el, a magasabb sziget száraz marad."""
    w = nb.math("SUBTRACT", 1.0, smooth01(nb, ramp(nb, dist, radius - edge, edge)))
    return nb.math("ADD", top, nb.math("MULTIPLY", extra, w))


def marsh_lake(nb, wet, amount, reach, *, tint: float):
    """k7 (#496): a mocsár köré eső meder színének keverése a vízfolt színe felé (0..1): a
    vízmaszk (`wet`, lineárisan mintázva) × a mocsár kulcsolt ereje × a kiterjedése
    (mud_reach) × `tint` (marsh.MARSH_LAKE_TINT)."""
    return nb.math("MULTIPLY", nb.math("MULTIPLY", nb.math("MULTIPLY", wet, amount), reach), tint)


def marsh_lake_dry(nb, wet, own):
    """k11 (#519): a mocsár „száraz” szorzója a vízmaszkos terepen: 1 − víz, de a mocsár saját
    tavának medrén (`own`: a mocsári tó lefedettsége × a tó órája) a mocsár is fed –
    min(1 − víz + own, 1). A k10-ig 1 − víz volt, és a tó tintje (víz) mellett a parton a terep
    saját, világos vízszínéből víz · (1 − víz) maradt (a 6025-ös tókörvonal)."""
    return nb.math("MINIMUM", nb.math("ADD", nb.math("SUBTRACT", 1.0, wet), own), 1.0)


def mud_reach(nb, dist, *, radius: float, edge: float):
    """Az iszap ereje az árvíz pontjától mért `dist` távolságban (k17, #104): `radius`-on belül 1,
    azon túl `edge` alatt (smoothstep) 0-ra fogy (a várostól távoli síkság nem barnul)."""
    return nb.math("SUBTRACT", 1.0, smooth01(nb, ramp(nb, dist, radius, edge)))




# k20 (#188, kritika-k20 P3-11: a művésztelep kiemelése falastul krémszínű tömb volt – a háttér
# fakulása (HeritageFade 0,5) a zárókép falizzását és erősítését is bekapcsolta): a fejezet
# kiemelése a tető telítettebb színe, fénylés nélkül; a falak a saját színükön maradnak
LUMA = (0.2126, 0.7152, 0.0722)  # lineáris RGB relatív fénysűrűsége (Rec. 709)
HIGHLIGHT_SATURATION = 1.8  # a kiemelt tető színének telítettsége ennyiszeres (a fénysűrűség marad)


def luminance(nb, rgb):
    """A lineáris RGB relatív fénysűrűsége (LUMA)."""
    total = 0.0
    for w, c in zip(LUMA, rgb, strict=True):
        total = nb.math("ADD", total, nb.math("MULTIPLY", c, w))
    return total


GAMUT_EPS = 1e-6  # a csatorna-eltérés alsó korlátja a telítés határánál (nullával osztás helyett)


def highlight_rgb(nb, rgb, glow, *, saturation: float = HIGHLIGHT_SATURATION):
    """A kiemelt tető színe (`glow` 0..1): a csatornák a fénysűrűségtől `saturation`-szor
    messzebb – de legfeljebb addig, amíg egyik csatorna sem lép ki a 0..1 tartományból, így a
    szín telítettebb, és a fénysűrűsége pontosan a sajáté. Codex k21-1 #3: a korábbi szorítás a
    negatív csatornát 0-ra emelte, és világosított: (0,5, 0, 0) → (0,81, 0, 0), 1,63×. `glow` = 0:
    a saját szín."""
    lum = luminance(nb, rgb)
    below = above = 0.0  # a fénysűrűség alatti és fölötti legnagyobb eltérés
    for c in rgb:
        d = nb.math("SUBTRACT", c, lum)
        below = nb.math("MAXIMUM", below, nb.math("SUBTRACT", 0.0, d))
        above = nb.math("MAXIMUM", above, d)
    gain = nb.math("MINIMUM", saturation, nb.math("MINIMUM", nb.math(
        "DIVIDE", lum, nb.math("MAXIMUM", below, GAMUT_EPS)), nb.math(
        "DIVIDE", nb.math("SUBTRACT", 1.0, lum), nb.math("MAXIMUM", above, GAMUT_EPS))))
    gain = nb.math("MAXIMUM", gain, 1.0)  # a színtéren kívüli bemenetet sem fakítja
    out = []
    for c in rgb:
        target = nb.math("ADD", lum, nb.math("MULTIPLY", nb.math("SUBTRACT", c, lum), gain))
        out.append(nb.math("ADD", c, nb.math("MULTIPLY", glow, nb.math("SUBTRACT", target, c))))
    return tuple(out)


def rest_grey(nb, glow, fade, desat):
    """A ház szürkítése (0..1): a nem kiemelt házak (1 − `glow`) a háttér fakulásáig (`fade`,
    HeritageFade) vagy a kiemelés idejére kért deszaturációig (`desat`, SceneDesat; k24, #251)
    szürkülnek – a kettő közül az erősebbig; a kiemelt (glow = 1) ház színes marad."""
    return nb.math("MULTIPLY", nb.math("SUBTRACT", 1.0, glow), nb.math("MAXIMUM", fade, desat))


def highlight_emission(nb, glow, heritage, *, strength: float, boost: float):
    """A kiemelés fénylése: csak a záróképen („AMI MA IS ÁLL”, `heritage` 0..1), a falon és a
    tetőn egyaránt `strength`·`boost`; a fejezetek alatt (heritage = 0) nincs fénylés."""
    return nb.math("MULTIPLY", nb.math("MULTIPLY", glow, heritage), strength * boost)
