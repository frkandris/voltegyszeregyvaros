"""A videó forgatókönyve: képkocka → évszám, fejezetcímek, helyszínfeliratok."""

import math
from dataclasses import dataclass, field, fields
from functools import cached_property
from typing import NamedTuple

from .blender_contract import TITLE_FADE_S, title_weight  # noqa: F401 – Timeline.title_weight
from .formulas import NUM, ROOF_FROM, WALL_FIRST_M, WALL_SHARE, lid_hidden  # noqa: F401
from .formulas import house_growth as _house_growth
from .interp import PiecewiseTable, piecewise, smoothstep, validate_keys

DWELL_YEARS = 0.5  # ennyi év telik el egy „megállított” esemény alatt
# Szfv k16 (#543): a tűzesemények, amelyek alatt az év áll (timeline.fire_stops_time)
FIRE_STOP_KINDS = ("fire", "army")


def stop_year(kind: str, year: float, params: dict | None) -> float | None:
    """Az év, amelynek megállójában az esemény alatt az év áll (`fire_stops_time`): a tűzesemény
    éve, a szerkezeté a robbanásáé (`params.blast`, Szfv k17, citylapse.blast); másra None."""
    if kind in FIRE_STOP_KINDS:
        return year
    return (params or {}).get("blast") if kind == "structure" else None


# Szfv k12 (#527b): a megállás `stand` része után az idő ennyi év/s-mal fut (a YEAR_DIM_RATE fölött:
# nem „álló” évszám; a „nincs álló év” szabály 0,4 év/s-a)
YEAR_RUN_RATE = 0.4
# Szfv k13 (#532/4): a `prologue_hold_s` csak a visszatekerés e része utáni szakaszt sűríti
PROLOGUE_HOLD_FROM = 0.5
# Szfv k16 (#547): a saját záró visszatekerés végén ennyi ideig áll a nyitókép (a kezdőév, a
# nyitópóz, a tábor), legfeljebb a szakasz negyedéig (Timeline.closing_hold_frames)
CLOSING_HOLD_S = 1.0
# a záró visszatekerés végén legalább ennyi ideig pontosan a nyitókép áll (a kezdőév, a nyitópóz,
# a tábor; camera_plan._pinned_prologue_hold, plan_check.check_closing_rewind)
CLOSING_TAIL_S = 0.5
# a záró kockák prológusbeli lépéseinek Gauss-simítása (s): az egyenletes év a prológus két
# lassuló végén ugrásszerű kamerautat kérne (Szfv: 12,6 és 10,2 prológuskocka egy kockán; a
# plan_check irányváltás-mércéje 0,5 s-nál 234, 1,5 s-nál 69 °/s-ot mért, 60 a határ; 2,0: rendben)
CLOSING_WARP_SMOOTH_S = 2.0


def _smoothed_steps(steps: list[float], sigma: float) -> list[float]:
    """Lépéssor Gauss-simítása (`sigma` elemnyi szórással), a két végén nullával kitoldva: a
    simított sor a két végén nyugalomból indul, illetve oda lassul."""
    if sigma <= 0:
        return list(steps)
    r, n = int(3 * sigma), len(steps)
    w = [math.exp(-0.5 * (i / sigma) ** 2) for i in range(-r, r + 1)]
    tot = sum(w)
    return [sum(wi * steps[j] for i, wi in enumerate(w) if 0 <= (j := k + i - r) < n) / tot
            for k in range(n)]


def inverse_smoothstep(u: float) -> float:
    """A smoothstep inverze [0, 1]-en (felezéssel): melyik arányban éri el az erősség `u`-t."""
    lo, hi = 0.0, 1.0
    for _ in range(40):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if smoothstep(mid) < u else (lo, mid)
    return (lo + hi) / 2


HOOK_SHARE_MAX = 0.95  # a horog-lökés legnagyobb súlya: a többi a lágy (smoothstep) haladás


class HookSpec(NamedTuple):
    """A konfig `timeline.prologue_hook`-ja: a videó első `seconds` másodpercében legalább a `year`
    évig teker vissza (TikTok-k6, #312)."""
    seconds: float
    year: float


class PrologueHook(NamedTuple):
    """A horog-lökés paraméterei (prologue_ease): a lökés `t_k`-ig (a prológus arányában) lassul, a
    súlya `share`."""
    t_k: float
    share: float


def hook_share(u_hook: float, t_hook: float) -> float:
    """A horog-lökés súlya (prologue_ease): mennyi kell a gyors indulásból, hogy a visszatekerés
    `t_hook` (a prológus arányában) alatt `u_hook`-ig (a görbe arányában) érjen; 0, ha a lágy
    (smoothstep) indulás is odaér. Nincs levágva: a HOOK_SHARE_MAX fölötti érték elérhetetlen cél
    (Timeline.hook_params hibát ad; review Codex P3)."""
    base = smoothstep(t_hook)
    if u_hook <= base or t_hook <= 0.0:
        return 0.0
    return (u_hook - base) / (1.0 - base)


def prologue_ease(t: float, hook: PrologueHook | None = None) -> float:
    """A visszatekerés haladása (0..1) a prológus arányában (`t`): alapból smoothstep (lágy
    indulás és leszállás). TikTok-k6 (#312, kritika-tiktok-k5 P2-1: az első 2 s-ban 2026 → kb.
    2005, a horog képváltozása a k4-es hatoda): a `hook` egy gyors indulást kever hozzá – a súlya
    `share`, a `t_k` arányig lassuló (1 − (1 − t/t_k)²) lökés, így az első kockától gyorsan teker,
    és a leszállás (a vége) változatlanul lágy; monoton, folytonos sebességű."""
    if hook is None:
        return smoothstep(t)
    g = 1.0 - (1.0 - min(max(t, 0.0) / hook.t_k, 1.0)) ** 2
    return hook.share * g + (1.0 - hook.share) * smoothstep(t)


def curve_year(curve: "tuple[float, ...] | list[float]", u: float) -> float:
    """A visszatekerés görbéjének (prologue_curve: a mai évtől a kezdetekig) éve a görbe `u`
    arányában (0..1), lineáris interpolációval."""
    x = min(max(u, 0.0), 1.0) * (len(curve) - 1)
    k = min(int(x), len(curve) - 2)
    return curve[k] + (curve[k + 1] - curve[k]) * (x - k)


def curve_position(curve: "tuple[float, ...] | list[float]", year: float) -> float:
    """A curve_year inverze: a görbe aránya (0..1), ahol a visszafelé futó év a `year` alá ér
    (review Fowler P3-5: a Timeline.hook_params-ból kiemelve)."""
    k = next((i for i, y in enumerate(curve) if y <= year), len(curve) - 1)
    if k == 0:
        return 0.0
    prev = curve[k - 1]
    frac = (prev - year) / (prev - curve[k]) if prev != curve[k] else 0.0
    return min(max((k - 1 + frac) / (len(curve) - 1), 0.0), 1.0)


CLOSING_CLEAR_S = 3.0  # a film utolsó ennyi másodperce felirat nélküli (Paris PE1)
FRAME_MEMO_MAX = 1 << 17  # a frame_at év→kocka memója legfeljebb ennyi év (#446; Szfv ~30 ezer)

# k21 (konkurencia-k21 P2-2, a tulajdonos: igen): amíg az idő áll (`dwell_seconds`, `flow` nélkül),
# a bal alsó évszám elhalványul (YEAR_DIM_DEPTH: 1 → 0,55), és lágyan tér vissza. „Áll” az a
# kulcsszakasz, amelyen az óra átlagosan YEAR_DIM_RATE év/s-nál lassabban jár: a doksi 0,05-öt
# javasolt, de a tartásban DWELL_YEARS (0,5 év) telik el, egy 3 s-os tartásban tehát 0,17 év/s
# (a futó idő a „nincs álló év” szabály miatt 0,4 év/s fölött jár)
YEAR_DIM_DEPTH = 0.45
YEAR_DIM_RATE = 0.3
YEAR_DIM_FADE_S = 0.3  # ki- és beúszás (smoothstep), a tartáson belül
YEAR_DIM_MIN_S = 1.0  # ennél rövidebb tartásban nem halványul (ne villogjon)
# k21 (konkurencia-k21 P3-3, a tulajdonos: igen): a közeli megállón a korszaknév mellett a
# városrész neve („HABSBURG-KOR · ÓVÁROS”), csak legalább PLACE_MIN_S hosszú megállóban
PLACE_MIN_S = 6.0
# TikTok-k3 (#292, kritika-tiktok-k2 P3-5: a lakosságszám 1832-nél áttűnés nélkül ugrott be): a
# filmben megjelenő számláló (és az ember-ikon) ennyi idő alatt úszik be
POPULATION_FADE_S = 0.3
POPULATION_ESTIMATE_MARK = "~"  # Szfv k12 (#523): az első adat előtti, becsült szám jele
PLACE_SEP = " · "

GROW_YEARS = 12.0  # ennyi év alatt nő ki egy épület; az évszáma az elkészülés éve
# `landmarks[].chapter`: a műemlék a fejezet megállított ideje (dwell, 0,5 év) alatt nő ki; a hang
# (`audio.sfx[].at: "grow_end"`) és a fotókártya is ehhez igazodik
TRAIN_ARRIVE = 0.50  # a HÉV-szerelvény a fejezet idejének felénél fut be (hang: `at: "arrival"`)
LANDMARK_BUILD_AT, LANDMARK_GROW_YEARS = 0.25, 0.20  # a megállás 10–50%-a alatt nő ki: utána a fotó


class CutSpec(NamedTuple):
    """Vágás a fejezet előtt (2026-11-09, rendező: „ne folyamatosan repülgessünk, hanem legyen
    inkább pár távoli nézet és aztán inkább közelről wonderszerűen dolgok, és a kettő között
    kihalványít behalványít”; és: „ahol tudunk lent helyszínek között repülni, ott repülhetünk”):
    az előző kép `fade_out_s` alatt elsötétül, `black_s` fekete, majd a fejezet képe `fade_in_s`
    alatt kivilágosodik; a póz a fekete elején ugrik. `jump_year`: a feketében az év a fejezet
    évére ugrik (különben a meglévő módon folyik tovább). A konfig `camera.cuts` alapértékei és a
    fejezet `cut` mezője adja (config.cut_defaults, config._normalized_cuts)."""

    fade_out_s: float = 0.5
    black_s: float = 0.2
    fade_in_s: float = 0.5
    jump_year: bool = False

    @classmethod
    def from_value(cls, raw: "bool | dict | None") -> "CutSpec | None":
        """A fejezet `cut` mezőjének egyetlen értelmezője (Fowler/Google P3-11, P2-9): hiányzó
        vagy `false`: nincs vágás (None); `true` és `{}`: alapértékes vágás; objektum: a megadott
        mezők, a `_` kezdetű kulcs megjegyzés (Codex P3-6)."""
        if raw is None or raw is False:
            return None
        if raw is True:
            return cls()
        if isinstance(raw, dict):
            return cls(**{k: v for k, v in raw.items() if not str(k).startswith("_")})
        raise TypeError(f"a fejezet `cut` mezője true, false vagy objektum legyen: {raw!r}")


# Sydney k3 P3-5 (kritika: „a cím a kivilágosodás után 0,5–0,8 s-mal jöjjön”): eddig a cím
# beúszása pont a kivilágosodás végén indult, a kettő egybefolyt
CUT_TITLE_GAP_S = 0.6

# a fejezet előtti átmenet fajtái (Timeline.transition_before; Fowler/Google P1-2)
FLY, CUT = "fly", "cut"


class Cut(NamedTuple):
    """Egy vágás az idővonalon: `frame` a fekete első kockája (itt ugrik a póz), a többi
    másodpercben (CutSpec), `year` a vágás utáni fejezet éve."""

    frame: int
    fade_out_s: float
    black_s: float
    fade_in_s: float
    year: float
    jump_year: bool = False

    def fade_frames(self, fps: int) -> tuple[int, int, int]:
        """(elsötétülés, fekete, kivilágosodás) kockában."""
        return (round(self.fade_out_s * fps), round(self.black_s * fps),
                round(self.fade_in_s * fps))

    def zone(self, fps: int) -> tuple[int, int]:
        """Az áttűnés kockái [első, utolsó utáni): az elsötétülés elejétől a kivilágosodás
        végéig."""
        out, black, into = self.fade_frames(fps)
        return self.frame - out, self.frame + black + into


@dataclass(frozen=True)
class Caption:
    year: int
    title: str
    subtitle: str
    hold: int | None = None  # ennyi évig látszik; None = a következő felirat kezdetéig
    dwell_seconds: float | None = None  # az idő itt ennyi ideig szinte megáll (auto_keys)
    photo: dict | None = None  # archív fotó: {"file", "credit"} (citylapse.photos)
    heritage: bool = False  # zárókép: „ami ma is áll” – a régi, ma is álló épületek izzanak
    show: bool = True  # False: nincs felirat, de az ideje és a kameraállása marad (KF1)
    lead_s: float = 0.0  # a cím ennyivel az esemény éve előtt jelenik meg (KE1)
    # a YouTube-leírás címe (tulajdonnevekkel; None: a cím kisbetűsítve)
    headline: str | None = None
    # a cím alatt az idő megy tovább (k18, #115, a tulajdonos: „közben folyamatosan menjen az idő
    # … ne álljon az idő”): a plan_check „évszám a címek alatt” nem számolja
    flow: bool = False
    # 2026-11-09: vágás a fejezet előtt (None: a kamera repül, mint eddig); a konfig alakját a
    # Timeline.from_dict alakítja át (CutSpec.from_value), az átmenet fajtája:
    # Timeline.transition_before
    cut: CutSpec | None = None


@dataclass(frozen=True)
class Label:
    text: str
    x: float  # helyi méter
    y: float
    from_year: int | None = None  # None = mindig látszik
    to_year: int | None = None  # eseményfelirat: eddig látszik (None = a végéig)
    near: float | None = None  # ennyi méteren belül látszik a célponttól (None: alapérték)
    # csak ezeknek a fejezeteknek az ideje alatt látszik (5. kör, a tulajdonos: „akkor
    # jelenjenek meg, amikor épp valami ővelük történik”); None: a régi évszabály. A `from_year`
    # ekkor is számít: előtte a fejezetablakban sem látszik (k24, #245)
    chapters: tuple[int, ...] | None = None
    # a tű talppontja a talaj fölött (issue #23: a HÉV-címke az állomás tetejébe áll, ne a földbe)
    base_m: float = 0.0
    # a prológusban (a nyitás visszatekerése) az első ennyi másodpercben az évtől függetlenül
    # látszik (k15, #71: a 2018–2026-os évablak a visszatekerésben 0,4 s volt); None: évszabály
    prologue_s: float | None = None
    # a felirat ennyivel magasabban (+) vagy alacsonyabban (−) a szokásos emelésnél; a tű talppontja
    # (base_m) marad (k16, Fowler k16 #9: a base_m-mel a tű a levegőben lógott / a föld alá ért)
    lift_m: float = 0.0
    # a scene horgonyozza: "station" (scene.anchor_station_labels), "village" (a falu tornya,
    # scene.anchor_village_labels; a plan_check roman.village_label-lel választ – Fowler k24 #6)
    anchor: str | None = None
    # Szfv k17 (#565): egy sornyi tény a név alatt, kisebb betűvel; a címkézett szerkezet
    # (citylapse.structures) sorszáma az effektek közt
    fact: str | None = None
    focus_effect: int | None = None

    @property
    def lines(self) -> str:
        """A név és – ha van – alatta a ténysor: a címkedoboz szövege (labels.label_box)."""
        return f"{self.text}\n{self.fact}" if self.fact else self.text


LABEL_ANCHORS = ("station", "village")  # a címke `anchor`-ja (config.validate_config)
EFFECT_KINDS = ("fire", "flood", "army", "wall", "route", "dyke", "monument", "castrum",
                "village", "settlers", "fleet", "structure", "marsh")


@dataclass(frozen=True)
class Effect:
    """Látható esemény a tájon (a Latos-videók mintájára): tűz füsttel, árvíz (megemelt
    vízszint) vagy a `from_*` pontból a helyszínre vonuló sereg."""

    kind: str
    year: float  # kezdete
    years: float  # időtartama
    x: float
    y: float
    radius: float
    rise: float = 0.0  # árvíznél a vízszint emelkedése (m)
    from_x: float | None = None  # seregnél a kiindulópont
    from_y: float | None = None
    label: str | None = None  # felirat az effekt fölött, amíg tart (pl. „TŰZVÉSZ”)
    road: str | None = None  # route: a kiemelt út OSM-neve (pl. Dunakanyar körút)
    paths: list | None = None  # route: az út vonalai helyi méterben (prepare_scene tölti)
    # tűznél az utolsó láng kialvásának és az utolsó füst végének éve a házak ütemezéséből (k18,
    # #126; prepare_scene tölti, ruins.fire_out_years)
    out_year: float | None = None
    smoke_year: float | None = None
    # k21 (konkurencia-k21 P3-4): a telepesek szekerei és sátrai (prepare_scene tölti,
    # citylapse.settlers.settler_items; k22: az „arrival” név a kamera érkezéséé)
    items: list | None = None
    # #248: árvíznél a vízszint üteme az erősség szerint (flood.level_curve; prepare_scene tölti
    # a terep magasságeloszlásából): a szárazföld egyenletesen kerül víz alá
    level_curve: list | None = None
    # Sydney k2 (#349): az első flotta szakaszai (`upto`: a vonal pontjának sorszáma, `year`,
    # `sail_s` filmidő) és a tábor pontjai helyi méterben (citylapse.fleet)
    legs: list | None = None
    camp: list | None = None
    anchorage: list | None = None  # Sydney k3 P2-1: a hajók horgonyzóhelyei (helyi méter)
    camp_year: float | None = None  # a sátrak ennek az évnek az első kockáján kezdenek kinőni
    # Sydney k3 (#353): a tábor első kunyhói [-tól, -ig] évben nőnek ki (citylapse.fleet.huts)
    hut_years: list | None = None
    # Sydney k2 (#351): a különleges szerkezet (citylapse.structures: `arch_bridge`,
    # `opera_shells`) és a paraméterei (építési évek, irány)
    shape: str | None = None
    params: dict | None = None
    # Székesfehérvár k2 (#425): a mocsár (`marsh`) felső széle, tengerszint feletti m, túlzás
    # nélkül (citylapse.marsh: a lecsapolás alatt a vízszintig süllyed)
    level: float | None = None
    # k5 (#478): a sziget körüli mocsárgyűrű (citylapse.marsh.island_extra): x, y (helyi m),
    # radius, level (a gyűrű felső éle), until, years (a gyűrű kiszáradása)
    island: dict | None = None

    def __post_init__(self) -> None:
        if self.kind not in EFFECT_KINDS:
            raise ValueError(f"ismeretlen kind: {self.kind} (lehet: {', '.join(EFFECT_KINDS)})")
        if not self.years > 0:
            raise ValueError("az időtartam (years) pozitív legyen")

    def progress(self, year: float) -> float:
        """0 → kezdet, 1 → vége (az időtartamon belül lineáris)."""
        return min(max((year - self.year) / self.years, 0.0), 1.0)

    def intensity(self, year: float) -> float:
        """Az első és utolsó negyedben lágyan fel-, illetve lefutó erősség (0..1)."""
        p = (year - self.year) / self.years
        if p <= 0 or p >= 1:
            return 0.0
        return smoothstep(min(p / 0.25, (1 - p) / 0.25, 1.0))


@dataclass(frozen=True)
class Era:
    """Államalakulat egy időszakban (a képen bal fent, a Latos-videók mintájára)."""

    year: int  # ettől az évtől
    name: str
    flag: list[list[str]] | None = None  # sávos zászló (citylapse.flags)
    label: str | None = None  # rövid éranév a HUD-on (Paris PU2); nélküle az államnév


@dataclass(frozen=True)
class Highlight:
    """Kiemelt épület („csoda” pillanat): építése alatt és utána `hold` évig sáv jelzi,
    és a kamera közel megy hozzá."""

    year: int  # elkészülés éve
    title: str
    subtitle: str
    x: float
    y: float
    hold: int = 8


def auto_keys(start_year: int, end_year: int, event_years: list[int],
              frames_per_segment: int | None = None, start_frame: int = 1, *,
              frames_per_year: float | None = None,
              min_frames: "int | list[tuple[float, int]]" = 1,
              max_frames: int | None = None,
              dwell: dict[float, int] | None = None,
              rate: list[tuple[float, float]] | None = None,
              pad: dict[float, int] | None = None,
              skip: "dict[tuple[float, float], int] | None" = None,
              stand: int | None = None, fps: int = 24,
              run_rate: float = YEAR_RUN_RATE,
              stand_years: float | None = None,
              still: "set[float] | None" = None) -> list[tuple[int, float]]:
    """Kulcskockák az eseményévekből: minden eseményév (és a két vég) kulcs.
    - `frames_per_segment`: egyenlő távolság (régi mód, az idő eseményenként ugrik);
    - `frames_per_year`: az évek számával arányos távolság `min_frames`…`max_frames`
      között — közel egyenletes idő (Latos), de minden esemény kap legalább
      `min_frames` kockát (vagy évszakaszonként: (év, kocka) párok, a szakasz kezdőéve
      szerint; 9. kör: a római és a középkori közök rövidebbek).
    - `dwell`: eseményév → kocka: ott az idő szinte megáll (Latos: az ostrom alatt
      percekig ugyanaz az év), ennyi kockán át csak DWELL_YEARS telik.
    - `rate`: (év, szorzó) töréspontok a `frames_per_year`-re: gyors eleje, lassú vége
      (a hasonló videók ritmusa, docs/inspiracio-videok.md).
    - `pad`: eseményév → kocka: az év utáni szakasz ennyivel hosszabb (a kamera útjának kell
      idő a cím vége és a következő fejezet között; camera_plan.travel_pads számolja); az
      utolsó évé a film végét (a nagytotálba vezető utat) nyújtja.
    - `skip`: (tól, ig) évpár → a vágás átmenete kockában (cut_lead_frames; Sydney k3 P2-2): a
      két szomszédos kulcsév közti szakasz a `tól` évén áll (a `pad` alatt is), és csak a vágás
      átmenete (fekete, kivilágosodás, címrés, a cím `lead_s`-e) + 1 kocka választja el az `ig`
      kulcsától – a vágás évugrásával (CutSpec.jump_year) az előző kép így pontosan a `tól` évnél
      ér véget (a k3 review P2-2-ig 1 kocka volt, és az átmenet visszanyúlt az előző szakaszba:
      a Sydney-kép 1967,43-nál ért véget 1968 helyett), a köztes évek a feketében telnek el.
    - `stand`: Szfv k12 (#527b, kritika-szekesfehervar-k11 ritmus 4.: az álló évszámok a film 21%-a,
      1601 7 s, 2026 8 s): a megállás első ennyi kockája után az idő YEAR_RUN_RATE év/s-mal megy
      tovább (legfeljebb a következő eseményévig hátralévő idő feléig), a kamera még áll; az
      utolsó év (a zárókép) kivétel, ott az idő nem futhat a film éve fölé.
    - `run_rate`: Szfv k13 (#532/5, kritika-szekesfehervar-k12 P3-5: 0,4 év/s mellett a kijelzett
      szám 2,5 s-onként vált, a néző 4–5 s-ig ugyanazt a számot látja): a `stand` utáni futás
      év/s-a (alapból YEAR_RUN_RATE).
    - `stand_years`: Szfv k13 (#532/5): a `stand` alatt eltelő év (1-nél kevesebb, a kijelzett
      szám nem vált; alapból a megállás éveinek arányos része). A futás így a következő egész
      évhez közel indul, és a kijelzett szám a `stand` után hamar vált (0,4 év/s és 0,15 év
      mellett az 1601 még 2,1 s-ig állt a `stand` után).
    - `still`: Szfv k16 (#543, rendező: „ha ég a tűz, ne menjen az idő”): ezeknél az éveknél a
      megállás egésze álló év (a `stand` utáni futás nélkül), a tűz alatt nem megy az idő."""
    dwell = dwell or {}
    still = still or set()
    skip = skip or {}
    pad = pad or {}

    def least(year: float) -> int:
        if isinstance(min_frames, int):
            return min_frames
        return next((f for y, f in sorted(min_frames, reverse=True) if y <= year),
                    min(min_frames)[1])
    years = sorted({y for y in event_years if start_year < y < end_year})
    years = [start_year, *years, end_year]

    def held(i: int) -> float:
        """A megállás alatt eltelő év: DWELL_YEARS, de a következő eseményév előtt marad
        (Sydney k2, #349: a flotta három nyitófejezete 1788-ban, egymás után)."""
        nxt = years[i + 1] if i + 1 < len(years) else math.inf
        return min(DWELL_YEARS, (nxt - years[i]) / 2)

    def hold(i: int, frame: int) -> list[tuple[int, float]]:
        """A megállás kulcsai a `years[i]` évnél, a megállás elejétől (`frame`)."""
        y, d, h = float(years[i]), dwell[years[i]], held(i)
        if y in still and i < len(years) - 1:
            # a láng a tűz ablaka (a megállás) után FIRE_OUT_S alatt alszik ki: addig is álljon
            # az év (owner-teszt: a legutolsó láng kialvásáig)
            return [(frame + d + round(FIRE_OUT_S * fps), y + h)]
        if stand is None or d <= stand or i == len(years) - 1 or y in still:
            return [(frame + d, y + h)]
        first = h * stand / d if stand_years is None else min(stand_years, (years[i + 1] - y) / 2)
        run = min(run_rate * (d - stand) / fps, (years[i + 1] - y) / 2 - first)
        return [(frame + stand, y + first), (frame + d, y + first + max(run, 0.0))]
    keys, frame = [(start_frame, float(years[0]))], start_frame
    if years[0] in dwell:  # az első évnél is megáll (7. kör: a római tábor a film elején)
        keys += hold(0, frame)
        frame = keys[-1][0]
    for i, (a, b) in enumerate(zip(years, years[1:], strict=False)):
        if (a, b) in skip:
            # az év a `tól`-on (vagy a megállás végén) áll a vágás fekete előtti kockájáig
            if pad.get(a, 0):
                frame += pad[a]
                keys.append((frame, keys[-1][1]))
            frame += 1 + skip[(a, b)]
            keys.append((frame, float(b)))
            if b in dwell:
                keys += hold(i + 1, frame)
                frame = keys[-1][0]
            continue
        if frames_per_year is None:
            step = frames_per_segment
        else:
            k = piecewise(rate, (a + b) / 2) if rate else 1.0
            step = max(round((b - a) * frames_per_year * k), least(a))
            if max_frames is not None:
                step = min(step, max_frames)
        frame += step + pad.get(a, 0)
        keys.append((frame, float(b)))
        if b in dwell:  # az utolsó évnél is: a film vége ott áll (zárókép)
            keys += hold(i + 1, frame)
            frame = keys[-1][0]
    if end := pad.get(years[-1], 0):  # a záró útnak (a nagytotálba) is: a zárókép nyúlik
        last_frame, last_year = keys[-1]
        if last_year == years[-1]:
            keys.append((last_frame + end, float(years[-1]) + DWELL_YEARS))
        else:
            keys[-1] = (last_frame + end, last_year)
    return keys


# a vágás feketéjében ugró év (CutSpec.jump_year) ennyivel a fejezet éve alatt áll meg: a fejezet
# kockája (frame_at, az első kocka, ahol az év eléri) így nem csúszik a vágásra
JUMP_EPS = 1e-3


def _round_half_up(x: float) -> int:
    """Kerekítés, a fél felfelé (a Python round()-ja párosra kerekít: egész fejezetkockával és
    fél kockás `lead_s·fps`-sel így minden második vágáskocka elérhetetlen volt, Codex k3c P2-1)."""
    return math.floor(x + 0.5)


def _cut_tail_frames(spec: "CutSpec", show: bool, fps: int) -> int:
    """A vágás fekete első kockájától a fejezetcím megjelenéséig tartó kockák: fekete,
    kivilágosodás és (látható címnél) a CUT_TITLE_GAP_S-es címrés (Timeline.cuts)."""
    gap = round(CUT_TITLE_GAP_S * fps) if show else 0
    return round(spec.black_s * fps) + round(spec.fade_in_s * fps) + gap


def cut_lead_frames(spec: "CutSpec", lead_s: float, show: bool, fps: int) -> int:
    """A vágás fekete első kockája és a fejezet kockája közti kockák száma, ha a fejezet kulcsa
    egész kockán áll (Timeline.cuts: _round_half_up(fejezet − lead_s·fps) − _cut_tail_frames). Az
    `auto_keys.skip` ennyivel teszi a fejezet kulcsát a `tól` kulcsa + 1 kocka mögé, így a vágás
    pontosan a `tól` kulcsa utáni kockára esik (k3 review P2-2)."""
    return _cut_tail_frames(spec, show, fps) + math.ceil(lead_s * fps - 0.5)


def _pinned_chapter_frame(timeline: "Timeline", cut: "Cut") -> int:
    """A vágás utáni fejezet egész kockája, ahová az évugrás után a fejezet éve kerül, úgy, hogy
    a vágás ugyanarra a kockára essen (Timeline.cuts: _round_half_up(fejezet − lead_s·fps) =
    start). A feltétel egy egység hosszú, balról zárt intervallum ([start + lead − 0,5,
    start + lead + 0,5)), így mindig pontosan egy egész felel meg neki, és a fejezet mostani
    kockája (frame_at) is benne van: legfeljebb egy kockányit mozdul. Kulcsévnél maga a kulcs."""
    cap = next(c for c in timeline.captions_in_range() if c.year == cut.year)
    lead = cap.lead_s * timeline.fps
    start = _round_half_up(timeline.chapter_frame(cut.year) - lead)
    return math.ceil(start + lead - 0.5)


def with_cut_jumps(timeline: "Timeline") -> list[tuple[int, float]]:
    """Az idővonal kulcsai a vágások évugrásával (CutSpec.jump_year): a fekete előtti kockán az év
    a meglévő módon áll, a fekete első kockáján a fejezet évére (JUMP_EPS alá) ugrik, és onnan a
    fejezet kockájáig (_pinned_chapter_frame) éri el a fejezet évét. A fejezet kockája így a régi
    marad (Codex P2-2: a beszúrt kulcsok nélküle a fejezetet és vele a vágást korábbra húzták, az
    ugrás pedig a régi helyén, a kivilágosodásban maradt), a vágás kockája (Timeline.cuts) is.
    Minden vágás kockája, a fejezet kockája és az ugrás előtti év a módosítás ELŐTTI idővonalról
    mérődik (Codex k3c P2-2: egyenként, a már beszúrt kulcsok idővonaláról mérve a második ugrás
    vágása 1601-ről 1784-re csúszott), és a kulcsok egy lépésben cserélődnek.

    Idempotens: a kész kulcsokra ismét hívva ugyanazt adja (a prepare és a plan_check is
    feloldja a konfigot, config.with_resolved_keys) – a második hívásban a fejezet kockája már
    kulcs, az ugrás előtti év a beszúrt kulcs éve, így ugyanazok a kulcsok cserélődnek
    ugyanazokra."""
    jumps = []
    for c in timeline.cuts:
        before, to = timeline.year_at(c.frame - 1), c.year - JUMP_EPS
        if c.jump_year and to > before:
            jumps.append((c, before, to, _pinned_chapter_frame(timeline, c)))
    keys = list(timeline.keys)
    for c, before, to, chapter in jumps:
        # az ugrás és a fejezet közti kulcs (pl. `key_years`) kiesik: az év nem mehet vissza
        keys = [k for k in keys if not c.frame - 1 <= k[0] <= chapter]
        keys += [(c.frame - 1, before), (c.frame, to), (chapter, float(c.year))]
    return sorted(keys)


# a kiemelt út „szellemterve” (issue #17, konkurencia-k11: a NYC-videóban az 1811-es rácsterv
# halványan látszik az építés előtt): ennyivel a kirajzolás előtt úszik be, ilyen halványan
# k21 (kritika-k21 P3-8: az elkerülő út 2 s-mal a címe előtt rajzolódott ki): 2,0 → 0,5 s – a
# címmel együtt úszik be (plan_check „esemény a cím előtt”), a kirajzolás alatt marad a terv
ROUTE_GHOST_S, ROUTE_GHOST_ALPHA, ROUTE_GHOST_FADE_S = 0.5, 0.3, 0.5


def route_ghost_keys(*, start: float, end: float, fps: int, first: int
                     ) -> list[tuple[float, float]]:
    """A szellemterv átlátszóságának kulcsai (kocka, alfa): ROUTE_GHOST_S-mal a kirajzolás
    (`start`) előtt beúszik, a kiemelés végéig (`end`) halványan marad, ott eltűnik."""
    a = max(start - ROUTE_GHOST_S * fps, float(first))
    fade = min(ROUTE_GHOST_FADE_S * fps, (end - a) / 2)  # rövid ablakban is sorrendben
    return [(a, 0.0), (a + fade, ROUTE_GHOST_ALPHA), (end - fade, ROUTE_GHOST_ALPHA), (end, 0.0)]


# éjszakai tűz (issue #32, a tulajdonos; konkurencia-k12: a lángok az egyetlen fény, hajnalra az
# újjáépült házak): alkony a tűz előtt, éjszaka a tűz alatt, hajnal utána – csak a filmben
# k14 (#61, a tulajdonos döntése; konkurencia-k13 P1-3: a referenciában hosszú alkony, gyors
# hajnal; kritika-k13 P3-6: 1,5 s-nál az éjszaka vágásszerűen borult): 1,5 / 2,5 volt
# k18 (#126, kritika-k17 P2-5: 1 s alatt lett nappal): a hajnal 2 s (a #61-es tulajdonosi döntés:
# gyors hajnal, legfeljebb 2 s)
# k20 (#184, kritika-k20 P2-7: az utolsó láng után a fény 1,5 s alatt jött vissza, a #126 legalább
# 2 s-ot kért): a hajnal rámpája 2,5 s – a legrövidebb, amit a kritika kér, így a #61-es „gyors
# hajnal” az alkonyhoz (4,5 s) mérve megmarad (plan_check „a tűz utáni hajnal”)
# k21 (kritika-k21 P3-7: a 2,5 s-os smoothstep közepe meredek, 10–90% 1,6 s, vágásszerű): a
# hajnal 2,75 s, lineárisan (10–90% 2,2 s) – a hajnal az alkonynál így is gyorsabb (#61)
NIGHT_DUSK_S, NIGHT_DAWN_S, NIGHT_DEPTH = 4.5, 2.75, 0.9
# a tűz üteme (ruins.ruin_schedule; itt, mert a beágyazott runtime-modul nem importálhat): egy
# ház az effekt idejének BURN_SHARE részéig ég (k15, #74: 0,45 → 0,25 – a kritika-k14 P2-4
# szerint égés közben dőljenek össze), a tűz FIRE_SPREAD_SHARE alatt terjed szét (k15, #74; 0,3
# → 0,36: a normalizált zaj lassít, Google k15 #7)
BURN_SHARE, FIRE_SPREAD_SHARE = 0.25, 0.36
# a láng az összedőlés után még ennyi (az égés idejéhez mért) ideig hal el; a füst tovább
# (a Blender effects.burning_node_group is ezeket használja)
FLAME_TAIL, SMOKE_TAIL = 0.8, 1.4


FIRE_OUT_S = 1.5  # a tűz ablaka után ennyi alatt alszik ki a láng és a füst (k14, #59)


def fire_clock_span(timeline: "Timeline", e: "Effect") -> tuple[float, float, float, float]:
    """A tűz órájának töréspontjai: (az ablak első és utolsó kockája, évei) – a ruins.burn_clock
    (előre) és a burn_frame (visszafelé) közös alapja."""
    start, end = timeline.effect_frames(e)
    return start, end, timeline.year_at(start), timeline.year_at(end)


def fire_clock_year(timeline: "Timeline", e: "Effect", frame: float, finish: float) -> float:
    """A tűz órája (év) a kockán, a tűz ablakában és a FIRE_OUT_S-os kifutásában: az ablakban a
    kockákkal egyenletesen, utána FIRE_OUT_S alatt a `finish`-ig (az utolsó füst vége). A
    ruins.burn_clock ezt kulcsolja a Blender lángjaira; a burn_frame az inverze."""
    start, end, y_s, y_e = fire_clock_span(timeline, e)
    if frame <= end:
        return y_s + (y_e - y_s) * (frame - start) / (end - start) if end > start else y_e
    stop = end + FIRE_OUT_S * timeline.fps
    return y_e + (max(finish, y_e) - y_e) * min((frame - end) / (stop - end), 1.0)


def burn_frame(timeline: "Timeline", e: "Effect", year: float, finish: float) -> float:
    """A tűz órájának (fire_clock_year) inverze: a kocka, amelyen az óra `year`-t mutat (Codex
    k18 #3: a hajnal így a lángokkal azonos órán indul)."""
    start, end, y_s, y_e = fire_clock_span(timeline, e)
    if year <= y_e or finish <= y_e:
        return start + (end - start) * min(max((year - y_s) / max(y_e - y_s, 1e-9), 0.0), 1.0)
    return end + FIRE_OUT_S * timeline.fps * min((year - y_e) / (finish - y_e), 1.0)


def fire_out_frame(timeline: "Timeline", e: "Effect") -> float:
    """Az utolsó láng kialvásának kockája: a házak ütemezéséből (`out_year`, `smoke_year`) a tűz
    óráján (burn_frame), különben a tűz ablakának FIRE_OUT_FALLBACK_SHARE részénél (az év
    szerint)."""
    if e.out_year is not None:
        return burn_frame(timeline, e, e.out_year, e.smoke_year or e.out_year)
    end = timeline.effect_window_years(e)[1]
    return timeline.frame_at(e.year + FIRE_OUT_FALLBACK_SHARE * (end - e.year))


# k18 (#125, kritika-k17 P2-4: minden ház ugyanannyi ideig égett, a tűz szabályos gyűrűben aludt
# ki): a ház égési ideje BURN_SHARE ennyiszerese, házanként sorsolva (ruins.ruin_schedule)
BURN_SPREAD = (0.6, 1.4)
# Fowler k19 #2: a hajnal a házak ütemezéséből (ruins.fire_out_years → Effect.out_year) indul;
# ütemezés nélkül (a prepare előtt, házak nélküli tűznél) a tűz ablakának végén. A korábbi
# fire_out_share() (a terjedés + a leghosszabb égés + az utóégés aránya) a k19-es szorzókkal
# (BURN_HEART, BURN_STONE_FACTOR) kb. 2,25 lett, és a min(…, 1)-gyel mindig 1-et adott – a
# kimondott konstans ugyanezt teszi, félrevezető képlet nélkül
FIRE_OUT_FALLBACK_SHARE = 1.0


def dawn_end_frame(timeline: "Timeline", e: "Effect") -> float:
    """A tűz utáni teljes nappali fény kockája: az utolsó láng kialvása (fire_out_frame) után
    NIGHT_DAWN_S-mal, legfeljebb a film végén. A cserépre váltás innen indul (ruins.
    tile_swap_frames; k20, #184)."""
    return min(fire_out_frame(timeline, e) + NIGHT_DAWN_S * timeline.fps,
               float(timeline.frame_end))


def _night_windows(timeline: "Timeline") -> list[list[tuple[float, float]]]:
    """Tüzenként a (kocka, éjszaka 0..1) kulcsai: alkony, éjszaka a tűz alatt, hajnal."""
    out = []
    for e in timeline.effects:
        if e.kind != "fire":
            continue
        start, end = timeline.effect_frames(e)
        dusk = max(start - NIGHT_DUSK_S * timeline.fps, float(timeline.frame_start))
        # a hajnal az utolsó láng kialvásakor indul (k16, #90, kritika-k15 P3-7: a tűz után
        # 3,5 s üres, sötét éjszaka maradt a cím alatt) – a Blender lángjainak óráján
        # (fire_out_frame, burn_frame; k18, Codex #3)
        end = fire_out_frame(timeline, e)
        out.append([(dusk, 0.0), (start, 1.0), (end, 1.0), (dawn_end_frame(timeline, e), 0.0)])
    return out


def night_keys(timeline: "Timeline") -> list[tuple[float, float]]:
    """(kocka, éjszaka 0..1) kulcsok a tűz-effektek körül, kockaszám szerint rendezve (a Blender
    a nap és az égbolt fényét az első és az utolsó közt night_factor szerint halványítja); tűz
    nélkül üres."""
    return sorted(k for window in _night_windows(timeline) for k in window)


DAWN_SEGMENT = 2  # a _night_windows kulcsai közül a hajnal szakasza (kialvás → nappal)


def dawn_curve(x: float) -> float:
    """A hajnal görbéje 0..1-en: lineáris (k21, kritika-k21 P3-7: a smoothstep közepe meredek)."""
    return min(max(x, 0.0), 1.0)


def night_factor(timeline: "Timeline", frame: float) -> float:
    """Az éjszaka mértéke a kockán: a tüzenkénti görbék (smoothstep a kulcsok között, a hajnal
    dawn_curve szerint) maximuma – átfedő vagy fordított sorrendű tüzeknél is (Codex/Google k13);
    a prológusban 0. A Blender (scenekit.camera.animate_night) is ezt mintavételezi."""
    if frame > timeline.frame_end:
        return 0.0
    best = 0.0
    for keys in _night_windows(timeline):
        for i, ((f0, v0), (f1, v1)) in enumerate(zip(keys, keys[1:], strict=False)):
            if f0 <= frame <= f1 and f1 > f0:
                ease = dawn_curve if i == DAWN_SEGMENT else smoothstep
                best = max(best, v0 + (v1 - v0) * ease((frame - f0) / (f1 - f0)))
    return best


def cloud_clock(timeline, frame: float) -> float:
    """A felhőárnyékok órája (s) a kockán: a filmben a filmidő, a prológusban (a nyitás
    visszatekerése) lineárisan vissza 0-ra, így a prológus utolsó kockája és a film első kockája
    egyezik (k15: a k14 nyitásának varratán a felhők egy kockán 280 s-ot ugrottak). A Blender
    (common.animate_clouds) ennek kulcsait állítja be."""
    if frame <= timeline.frame_end or not timeline.prologue_frames:
        return timeline.seconds_at(min(frame, timeline.frame_end))
    # TikTok-k7 (#322, #323): a prológus első kockája a film utolsó kockájának órája (prologue_t)
    return timeline.film_length() * (1.0 - timeline.prologue_t(frame))


def epilogue_cloud_offset(timeline, frame: float) -> float:
    """A felhők órájának eltolása (s) az epilógus saját kockáján (k24, #252, a tulajdonos: „a
    végén a felhők mozgása ne álljon meg, a fadeout alatt is finoman élő maradhat a kép”; „a
    kitartás ugye nem teljes freeze, szóval felhők mozognak tovább”): minden kitartott kocka (az
    `epilogue_positions`-ben az előzővel azonos pozíció) a filmidő ütemében tovább viszi – a
    kitartásokon a város áll, a felhők úsznak; a mozgó szakaszokon az eltolás állandó, így a
    felhők a prológus órájával folytonosak. A runtime set_frame a cloud_clock mellé adja
    (blender_contract.CLOUD_OFFSET_NODE). Fowler/Google k24 #9: a kitartott kockák számát a
    prepare írja (`epilogue_cloud_frames`, post.epilogue_cloud_frames, a szakaszokból), nem a
    pozíciók lebegőpontos egyezéséből számoljuk vissza."""
    held = timeline.epilogue_cloud_frames
    k = round(frame) - timeline.last_frame - 1
    if not 0 <= k < len(held):
        return 0.0
    return held[k] / timeline.fps


LABEL_OUT_S = 0.4  # a prológuscímke kiúszása (k15, #71)
PROLOGUE_COUNT_SHARE = 0.8  # a visszatekerés ennyi része az elemek, a többi az évek szerint


def prologue_curve(years: list[float], *, first: float, last: float, n: int = 129,
                   count_share: float = PROLOGUE_COUNT_SHARE) -> list[float]:
    """A prológus évei `n` egyenletes lépésben a mai évtől (`last`) a kezdetekig (`first`): a
    lépések `count_share` része a megjelenő elemek (házak elkészülése, események) száma, a többi
    az évek szerint oszlik el (issue #26, a tulajdonos: „ne az idő egyenletessége számítson
    (hiszen évszázadokig nem történik semmi, aztán meg pár év alatt rengeteg minden), hanem az
    elemek megjelenésének egyenletessége”). Egy elem a növekedése alatt (grow_years_for)
    egyenletesen számít (review k12: az elkészülés évén lépcső volt). Üres lista: üres görbe."""
    if not years:
        return []
    lo, hi = math.floor(first), math.ceil(last)
    span = max(last - first, 1e-9)
    density = [0.0] * (hi - lo + 1)  # évenként a megjelenés (a növekedés ideje alatt szétkenve)
    for y in years:
        y = min(max(y, first), last)
        grow = max(grow_years_for(y), 1.0)
        a, b = max(y - grow, first), y
        share = 1.0 / max(b - a, 1.0)
        for k in range(max(math.floor(a), lo) - lo, min(math.ceil(b), hi) - lo + 1):
            density[k] += share
    cum, acc = [], 0.0  # a(z) lo + k év végéig megjelent rész
    for v in density:
        acc += v
        cum.append(acc)
    total = max(acc, 1e-9)

    def weight(year: float) -> float:  # 0 → first, 1 → last; monoton
        k = min(max(year - lo, 0.0), len(cum) - 1.0)
        i = int(k)
        frac = cum[i] + (cum[min(i + 1, len(cum) - 1)] - cum[i]) * (k - i)
        return count_share * frac / total + (1.0 - count_share) * (year - first) / span
    out = []
    for i in range(n):
        target = 1.0 - i / (n - 1)  # a mai évtől visszafelé
        a, b = first, last
        for _ in range(48):  # felezés: a monoton súly inverze
            mid = (a + b) / 2
            a, b = (mid, b) if weight(mid) < target else (a, mid)
        out.append(round(b, 2))
    out[0], out[-1] = last, first
    return out


def format_thousands(n: int, sep: str = " ") -> str:
    """Ezres tagolás: alapból magyar, szóközzel (6. kör: a videó magyar, „27 500”), az angol
    filmben vesszővel (`timeline.thousands_separator`); a lakosságszám mellett ember-ikon áll
    (Latos), ezért nincs „fő” szó."""
    return f"{n:,}".replace(",", sep)


def built_year(now: float, year: float, gone: float, rebuild: float) -> float:
    """Az épülési év, amellyel a növekedést számoljuk: a pusztulás évétől az újjáépülés
    (elkészülés) éve, előtte az eredeti. A Blender Grow node-csoportja ugyanezt számolja."""
    return rebuild if now >= gone else year


# a betelepülés évtizedében a (fa)házak gyorsan, néhány év alatt „kipattannak” (Paris PH3:
# 1690–1710 között 3 év), utána fokozatosan a teljes GROW_YEARS
EARLY_GROW_YEARS, EARLY_GROW_UNTIL, EARLY_GROW_RAMP = 3.0, 1710.0, 30.0


def grow_years_for(built: float) -> float:
    """Ennyi év alatt nő ki a `built` évben elkészülő ház (a Grow node ugyanígy számolja)."""
    t = min(max((built - EARLY_GROW_UNTIL) / EARLY_GROW_RAMP, 0.0), 1.0)
    return EARLY_GROW_YEARS + (GROW_YEARS - EARLY_GROW_YEARS) * t


def grow_years_of(row: dict) -> float:
    """A ház (scene.json-sor) kinövésének ideje: a saját `grow_years`, ha van (és nem 0),
    különben grow_years_for (Fowler/Google k23 #6: egy helyen, nem `or`-os másolatokban)."""
    return row.get("grow_years") or grow_years_for(row["year"])


def regrow_years_of(row: dict) -> float:
    """Az újjáépülés ideje: a saját `regrow_years` (scene.cap_rise), különben
    grow_years_for(rebuild)."""
    return row.get("regrow_years") or grow_years_for(row["rebuild"])


def sink_years_of(row: dict) -> float:
    """Az elhagyott ház süllyedésének ideje: a saját `sink_years`, különben ABANDON_YEARS."""
    return row.get("sink_years") or ABANDON_YEARS


def rises(row: dict) -> bool:
    """A műemlék (`landmark`) a földből emelkedik ki (12. kör, #22), a többi ház a talajtól
    nyúlik fel (k23) – building_z `rise`, a Blender `rise` attribútuma, a cap_rise kivétele."""
    return "landmark" in row


def rise_spans(row: dict) -> list[tuple[str, float, float]]:
    """(mi, kezdő év, záró év): a ház kinövése, újjáépülése és az elhagyott ház süllyedése –
    a scene.cap_rise ezeket rövidíti, a plan_check.check_slow_rise ezeket méri."""
    out = [("kinövése", grow_start_year(row), row["year"])]
    if (rebuild := row.get("rebuild")) is not None:
        out.append(("újjáépülése", rebuild - regrow_years_of(row), rebuild))
    if row.get("abandoned") and (gone := row.get("gone_from")) is not None:
        out.append(("süllyedése", gone, gone + sink_years_of(row)))
    return out


def grow_start_year(b: dict) -> float:
    """A ház (scene.json-sor) kinövésének kezdete (év), ahogy a Grow node számolja: a saját
    `grow_years`, ha van (és nem 0), különben grow_years_for (a betelepüléskor 3 év, 1740-re 12).
    k20 (#187, kritika-k20 P3-10): a telek és az utca addig a rögzített GROW_YEARS-ből számolt –
    1690-ben 9 évvel a ház előtt –, így az utcák 1 s-mal, a telkek 2 s-mal a házak előtt
    látszottak. Fowler k21-1 #4: a scene.py-ból ide került (a plan_check.plot_leads másolta)."""
    return b["year"] - grow_years_of(b)


# 2026-11-02 (a tulajdonos a végleges filmről, a Belgrád-székesegyház mellett: „a cserepes tetős
# házak … a földben vannak javarészt, csak a tetejük lóg ki”; „nem jó megoldás, hogy úgyis csak
# rövid ideig látszanak rosszul”): a ház a talajtól felfelé nyúlik, nem a föld alól emelkedik, és a
# kinövés, az újjáépülés, a süllyedés legfeljebb ennyi filmmásodperc (scene.cap_rise)
RISE_MAX_S = 1.2  # a kezdő állomány házainak behangolt ideje (9. kör; scene.SETTLE_GROW_S ez)
# a kinövés alsó határa (év) csak a nullával osztás ellen. Sydney k3: 0,01 év volt; az 1788-as
# flottaérkezés alatt egy év kb. 6 perc film, így 3,4–4,3 s-os kinövés lett. Fowler k3 #10: az
# évben mért alsó határ minden város órájához újrahangolást kért volna; a felső határ (RISE_MAX_S)
# filmidőben van.
RISE_GUARD_YEARS = 1e-4


def growth_factor(now: float, built: float, grow_years: float | None = None) -> float:
    """0 → még nincs meg, 1 → kész. Az épület `built` évben készül el, előtte
    `grow_years` (alapból grow_years_for) évig nő. Ugyanezt számolja a Grow node-csoport."""
    grow = grow_years_for(built) if grow_years is None else grow_years
    return min(max((now - (built - grow)) / grow, 0.0), 1.0)


# az effekt idejének arányai; kritika-k5 P1-7: hamar lebontják (csak árvízkor áll)
RUIN_FACTOR = 0.2  # a leégett/összedőlt ház az újjáépítésig ekkora (romfal) marad
# k29 (rendező 2026-11-06: „a templom végénél egy rész kilóg a földből kiemelkedés közben”): a
# földből kiemelkedő műemlék még föld alatti része ennyivel a talp (a telek legalacsonyabb
# pontja, terrain.seat_buildings) alatt lapul össze – a talpon a talajjal egy síkban látszott
RISE_BURY_M = 2.0


# k20 (#187, kritika-k20 P3-10: az elvándorlás házainak fehér alapfalai 1720–1750 között ház
# nélküli telek-körvonalnak látszottak): a nem leégett, elhagyott ház ennyi év alatt visszasüllyed
# a földbe (a kinövés fordítva), nem marad romfal
ABANDON_YEARS = 3.0


def _ruin_floor(now: float, gone: float, wall: bool, sink: float | None = None) -> float:
    """A pusztulás utáni legkisebb magasság-szorzó: a leégett vagy árvízben összedőlt ház
    (`wall`) RUIN_FACTOR-os romfala, az elhagyotté `sink` (alapból ABANDON_YEARS) év alatt
    1-ről 0-ra fogy."""
    if now < gone:
        return 0.0
    if wall:
        return RUIN_FACTOR
    return max(1.0 - (now - gone) / (sink or ABANDON_YEARS), 0.0)  # now ≥ gone: legfeljebb 1


def _grown(now: float, year: float, gone: float, rebuild: float, grow: float | None,
           regrow: float | None) -> float:
    """growth_factor a built_year szerint, a sor saját kinövési (`grow`) vagy újjáépülési
    (`regrow`) idejével (0 vagy None: grow_years_for)."""
    built = built_year(now, year, gone, rebuild)
    return growth_factor(now, built, (regrow if now >= gone else grow) or None)


def solid_factor(now: float, *, year: float, gone: float, rebuild: float,
                 wall: bool = True, grow: float | None = None, regrow: float | None = None,
                 sink: float | None = None) -> float:
    """A tömör ház magasság-szorzója: a növekedés (growth_factor a built_year szerint),
    de a pusztulás után legalább RUIN_FACTOR: alacsony alapfalak maradnak, és ezek fölé
    nő ki az új ház (a hasonló videók: Konstantinápoly 1203 után). Az elhagyott (`wall` hamis:
    elvándorlás, a sor `abandoned` jelölése) ház romfal nélkül süllyed el (_ruin_floor, k20; a
    k21-es review: az árvízben összedőlt ház romfala marad). A Grow node-csoport ugyanezt
    számolja (a ház akkor rejtett, ha ez 0). A `grow`, `regrow`, `sink` a sor saját ideje
    (scene.cap_rise)."""
    grown = _grown(now, year, gone, rebuild, grow, regrow)
    return max(grown, _ruin_floor(now, gone, wall, sink))


# k24 (#253): a kinövés (előbb a fal, utána a tető, a fedél csak WALL_FIRST_M falmagasság fölött)
# képlete és állandói a formulas-ban vannak, a Blender Grow node-csoportja ugyanazt hívja
# (Fowler/Google k24 #4).


def house_growth(grown: float) -> tuple[float, float]:
    """(fal, tető): a növekedésből (0..1) a fal nyúlása (talptól az ereszig) és a tető
    emelkedése (eresztől a gerincig) – formulas.house_growth a számoló építővel."""
    return _house_growth(NUM, grown)


def _house_grown(now: float, *, year: float, gone: float, rebuild: float, wall: bool,
                 grow: float | None, regrow: float | None, sink: float | None) -> float:
    """A növekedés a csúcsokhoz (building_z, lid_shown): az elhagyott (`wall` hamis) ház
    egészben süllyed (a padló a pusztulás előtt 0)."""
    grown = _grown(now, year, gone, rebuild, grow, regrow)
    if not wall:
        grown = max(grown, _ruin_floor(now, gone, wall, sink))
    return grown


def building_z(z: float, *, now: float, base: float, height: float, year: float,
               gone: float, rebuild: float, wall: bool = True, rise: bool = False,
               grow: float | None = None, regrow: float | None = None,
               sink: float | None = None, eave: float | None = None) -> float:
    """Egy csúcs magassága az épülés alatt: a ház a talajtól (`base`) felfelé nyúlik (2026-11-02,
    a tulajdonos: a föld alól emelkedő ház „a földben van, csak a teteje lóg ki”), előbb a fal
    (a talptól az `eave` ereszig), utána a tető a fal tetején (house_growth; k24, #253: a lapított
    tető a füvön feküdt). `eave` híján (lapos tető, templom) az egész ház fal. A műemlék (`rise`)
    a földből emelkedik ki, a tető végig teljes alakú – a ház (1 − növekedés)·magasság-gal a
    talaj alá süllyesztve, RISE_BURY_M-rel a talp alatt levágva (12. kör, a tulajdonos, issue
    #22: a 8. körös emelkedő vágósík a lapított felső szintek színét szintenként váltotta –
    villódzott; k29: a talpon lapuló alj a talajjal egy síkban látszott).
    Pusztulás után tető nélküli, RUIN_FACTOR magasságú alapfal marad, és fölötte nő ki az új ház;
    az elhagyott (`wall` hamis) ház egészben zsugorodik vissza (k20). A Grow node-csoport
    ugyanezt számolja."""
    grown = _house_grown(now, year=year, gone=gone, rebuild=rebuild, wall=wall, grow=grow,
                         regrow=regrow, sink=sink)
    if rise:
        risen = max(z - (1.0 - grown) * height, base - RISE_BURY_M)
    else:
        top = base + height if eave is None else eave
        walls, roof = house_growth(grown)
        risen = base + (min(z, top) - base) * walls + max(z - top, 0.0) * roof
    if wall and now >= gone:  # a romfal: a tető nélküli alapfal a RUIN_FACTOR magasságig
        return max(risen, min(z, base + RUIN_FACTOR * height))
    return risen


def lid_shown(*, now: float, base: float, height: float, year: float, gone: float,
              rebuild: float, wall: bool = True, rise: bool = False,
              grow: float | None = None, regrow: float | None = None,
              sink: float | None = None, eave: float | None = None,
              slope_top: float = 0.0) -> bool:
    """Látszanak-e a ház tetőlapjai (a kontyolt tető, a lapos tető fedele): csak a már
    megkezdett házon, és a kinövés alatt csak akkor, ha a fal (building_z az eresznél) a lejtő
    felső pontja (a talp fölött `slope_top`, terrain.seat_buildings) fölött legalább
    WALL_FIRST_M, vagy a fal kész (k24, #253: a fal nélküli tető a füvön feküdt;
    formulas.lid_hidden). A műemlék (`rise`) tetője végig látszik. A romon (a pusztulás után,
    amíg az új ház a RUIN_FACTOR-nyi romfal alatt jár) nincs tető. A Grow node-csoport
    ugyanezt számolja."""
    kw = {"year": year, "gone": gone, "rebuild": rebuild, "wall": wall, "grow": grow,
          "regrow": regrow, "sink": sink}
    if solid_factor(now, **kw) < 0.001:  # a még el nem kezdett (eltűnt) ház törlődik
        return False
    grown = _house_grown(now, **kw)
    if wall and now >= gone and grown < RUIN_FACTOR:
        return False
    if rise:
        return True
    walls, _roof = house_growth(grown)
    top = base + height if eave is None else eave
    return lid_hidden(NUM, walls, top - base, slope_top) < 0.5


def grow_times(row: dict) -> dict:
    """A scene.json-sor kinövési időadatai a solid_factor, building_z, lid_shown kulcsaival
    (`year`, `gone`, `rebuild`, `wall`, `grow`, `regrow`, `sink`) – Fowler/Google k24 #3: a
    hívók kézi szótárából a `wall`, `regrow`, `sink` rendre kimaradt (grow.GrowRow)."""
    return {"year": row["year"], "gone": row.get("gone_from", math.inf),
            "rebuild": row.get("rebuild", math.inf), "wall": not row.get("abandoned"),
            "grow": row.get("grow_years"), "regrow": row.get("regrow_years"),
            "sink": row.get("sink_years")}


def standing(row: dict, now: float) -> bool:
    """Áll-e (látszik-e) a ház (scene.json-sor) a `now` évben: kinőni kezdett (grow_start_year),
    és nem süllyedt el – az elhagyott (`abandoned`) ház `sink_years` után az újjáépülés
    kinövéséig nincs meg; a leégett és az árvízben összedőlt ház romfala áll (solid_factor).
    Codex k21-1 #7: a tools/layer_map ezzel jelöli a foglalt telket."""
    gone = row.get("gone_from", math.inf)
    if now < gone:
        return now >= grow_start_year(row)
    return solid_factor(now, year=row["year"], gone=gone, rebuild=row.get("rebuild", math.inf),
                        wall=not row.get("abandoned"), regrow=row.get("regrow_years"),
                        sink=sink_years_of(row)) > 0.0


def upright(row: dict, now: float) -> bool:
    """Ép házként áll-e (scene.json-sor) a `now` évben: kinőni kezdett, és nincs a pusztulása
    (`gone_from`: lebontott, leégett, elhagyott) és az újjáépülés kinövése között – a standing-gel
    szemben a romfal nem számít. Székesfehérvár k2 review P3: a visszatekerés keretezése
    (camera_plan.prologue_fit_keys) és mérése (plan_check.rewind_cut_share) ezzel számol."""
    gone = row.get("gone_from", math.inf)
    if now < gone:
        return now >= grow_start_year(row)
    return _grown(now, row["year"], gone, row.get("rebuild", math.inf), row.get("grow_years"),
                  row.get("regrow_years")) > 0.0


def _known(cls, d: dict) -> dict:
    """Csak az osztály mezőit adja tovább; a konfigban `_note` és társai megjegyzések."""
    names = {f.name for f in fields(cls)}
    return {k: v for k, v in d.items() if k in names}


def _pop_year(y) -> int | float:
    """A népességadat éve: egész évnél int (a régi konfigok változatlanok), törtévnél float
    (Sydney k3, kritika-sydney-k3 P3-1: a partraszállás 1788. jan. 26., az első összeírás 1788
    közepe – az 1788-as számláló különben a nyitás 47 másodpercében áll)."""
    return int(y) if float(y) == int(y) else float(y)


@dataclass(frozen=True)
class Timeline:
    fps: int
    keys: list[tuple[int, float]]  # (képkocka, évszám), szigorúan növekvő képkocka
    captions: list[Caption]
    labels: list[Label] = field(default_factory=list)
    highlights: list[Highlight] = field(default_factory=list)
    eras: list[Era] = field(default_factory=list)
    population: list[tuple[float, int]] = field(default_factory=list)  # (év, lakos)
    effects: list[Effect] = field(default_factory=list)
    ease: str = "smooth"  # "smooth": az idő a kulcséveknél lelassul; "linear": egyenletes
    caption_seconds: float | None = None  # a fejezetcím ennyi ideig látszik (None: végig)
    # k28 (#331): a címsáv alja ennyi másodperc alatt csúszik le (a cím ablakának elején), a
    # szöveg csak utána úszik be, a végén fordítva; None: a sáv a szöveggel együtt áttűnik
    caption_band_slide_s: float | None = None
    # nyitó „időhámozás” (CityEons 0:04): a fő kockák után ennyi másodpercnyi kocka, amelyen
    # az év a zárókameraállásban visszafut az elejére; a compose.py teszi a film elé
    prologue_seconds: float = 0.0
    # ezres tagolás a lakosságszámban: " " a magyar („27 500”), "," az angol („5,230,000”)
    thousands_separator: str = " "
    # a prológus évei egyenletes lépésekben (a sor elejétől a végéig: a mai évtől a kezdetekig);
    # üres: lágyított egyenletes idő (issue #26: az elemek megjelenése legyen egyenletes)
    prologue_curve: tuple[float, ...] = ()
    # TikTok-k6 (#312): a visszatekerés horga – a videó első `seconds` másodpercében legalább a
    # `year`-ig teker vissza (prologue_ease); None: lágy indulás
    prologue_hook: HookSpec | None = None
    # k23 (#234): az epilógus saját kockái a prológus tört időpontjain (post.epilogue_positions;
    # a prológus után, last_frame + 1-től renderelve)
    epilogue_positions: tuple[float, ...] = ()
    # Fowler/Google k24 #9: kockánként a felhők órájának eltolása kockában (epilogue_cloud_offset)
    epilogue_cloud_frames: tuple[int, ...] = ()
    # a prológus első kockáján csak a városnév (a nyitó állókép, k18 #121); a körbefutó TikTokon
    # nem, mert ott a film vége és ez a kocka egymás után jön (Codex k18 2. kör #2)
    title_only_opening: bool = False
    # k21 (P3-3): fejezetév → városrész neve a HUD-on (scene.resolve_places; alapból üres)
    places: dict[int, str] = field(default_factory=dict)
    # TikTok-k2 (#278, kritika-tiktok-k1 P3-7): a HUD lakosságszáma csak ettől az évtől látszik
    # (population_at); az adatsor maga (a beépülés üteme, scene.pace_years) nem változik
    population_from: int | None = None
    # Szfv k12 (#526a, kritika-szekesfehervar-k11 HUD 4.): a megállás jele – "dim" (alapból, k21:
    # az évszám halványul) vagy "underline" (az évszám fehér marad, alatta vonal úszik be;
    # blender_contract.YEAR_RULE)
    year_stop_mark: str = "dim"
    # TikTok-k2 (#271, kritika-tiktok-k1 P2-4, ⚑): a film utolsó ennyi másodpercében a középső
    # cím (városnév, évszám) már áll – záró szöveg a mai képen, a körbefutó nyitás címe
    # (blender_contract.title_weight `closing_s`; alapból 0)
    closing_title_s: float = 0.0
    # Szfv k13 (#532/4, kritika-szekesfehervar-k12 P3-4: a zárás csak az utolsó fél másodpercben
    # érte el a nyitókép évét, 1,5 s-mal előtte a 990-es házak álltak): a visszatekerés ennyi
    # másodperccel a prológus vége előtt ér a kezdőévre, onnan a nyitókép áll (alapból 0)
    prologue_hold_s: float = 0.0
    # Szfv k16 (#559: a k14-es próbarenderen a CISZTERCI TEMPLOM címkéje a to_year-jénél egy kocka
    # alatt tűnt el, check_render „villanás 117,92 s”): a címke az éve és a fejezetablaka határán
    # is áttűnik (labels.motion_weights `fade_hidden`, LABEL_FADE_S; alapból nem – Sydney)
    label_edge_fade: bool = False
    # Szfv k16 (#543, rendező 2026-11-21: „ha ég a tűz, ne menjen az idő, amíg el nem alszik”): a
    # tűzesemény (FIRE_STOP_KINDS) a fejezete megállásáig ég, és alatta az év áll (auto_keys
    # `still`); alapból nem – Sydney változatlan
    fire_stops_time: bool = False
    # Szfv k16 (#547, k16-os próbarender P1-1: a záró visszatekerés a kész film kockáit játszotta
    # vissza – vágással, éjszakai villanásokkal, feliratokkal): a film utáni saját renderelt
    # szakasz hossza (s; a konfig `output.rewind_s`-e, ha `output.rewind_rendered`). Az év a
    # jelenből egyenletes év/s-mal fogy a kezdőévig, a végén CLOSING_HOLD_S-ig a nyitókép áll; a
    # kocka a prológus azonos évű tört időpontjában renderelődik (frame_position), így a kamera,
    # a házak, a tábor és a felhők a nyitó visszatekerés útját járják, a HUD és a feliratok nélkül
    # (closing_overlay_off). 0: nincs saját szakasz, a compose a régi módon a film kockáit
    # játssza vissza (Sydney)
    closing_rewind_seconds: float = 0.0

    def __post_init__(self) -> None:
        object.__setattr__(self, "eras", sorted(self.eras, key=lambda e: e.year))
        object.__setattr__(self, "population", sorted(self.population))
        if len(self.population) > 1:
            validate_keys(self.population)
        validate_keys(self.keys)
        object.__setattr__(self, "captions", sorted(self.captions, key=lambda c: c.year))
        highlights = sorted(self.highlights, key=lambda h: h.year)
        object.__setattr__(self, "highlights", highlights)
        # Átfedő kiemelésnél a kamera és a sáv más-más épületre mutatna: ezt nem engedjük.
        for a, b in zip(highlights, highlights[1:], strict=False):
            if b.year - GROW_YEARS <= a.year + a.hold:
                raise ValueError(f"átfedő kiemelések: {a.title} ({a.year}) és "
                                 f"{b.title} ({b.year})")

    @property
    def frame_start(self) -> int:
        return self.keys[0][0]

    @property
    def frame_end(self) -> int:
        return self.keys[-1][0]

    @property
    def prologue_frames(self) -> int:
        return round(self.prologue_seconds * self.fps)

    @property
    def last_frame(self) -> int:
        """Az utolsó renderelendő kocka (a prológussal együtt)."""
        return self.frame_end + self.prologue_frames

    def prologue_render_frames(self) -> list[int]:
        """A prológus kockái (mindig mind: rövid, és a visszafutás folyamatos legyen)."""
        return list(range(self.frame_end + 1, self.last_frame + 1))

    def epilogue_render_frames(self) -> list[int]:
        """Az epilógus saját kockái (k23, #234): a prológus után, folytonos sorszámmal; a
        render a frame_position szerinti tört prológus-időpontban értékeli ki őket."""
        return list(range(self.last_frame + 1, self.last_frame + 1 + len(self.epilogue_positions)))

    def after_film_frames(self, step: int = 1) -> list[int]:
        """A film utáni renderelendő kockák: a prológus, 1-es lépésközzel utána az epilógus
        saját kockái is (Fowler/Google k23 #5: a build_scene és a render_counts is ebből), a
        végén a saját záró visszatekerés kockái (Szfv k16, #547; minden lépésközzel, mint a
        prológus: a compose a film után ezeket fűzi)."""
        return (self.prologue_render_frames()
                + (self.epilogue_render_frames() if step == 1 else [])
                + self.closing_rewind_render_frames())

    @property
    def closing_frames(self) -> int:
        """A saját záró visszatekerés kockáinak száma (Szfv k16, #547): `closing_rewind_seconds`
        × fps; prológus nélkül 0 (a szakasz a prológus útjára képeződik le)."""
        return round(self.closing_rewind_seconds * self.fps) if self.prologue_frames else 0

    @property
    def closing_first(self) -> int:
        """A saját záró visszatekerés első renderazonosítója: az epilógus saját kockái után."""
        return self.last_frame + len(self.epilogue_positions) + 1

    def closing_rewind_render_frames(self) -> list[int]:
        """A saját záró visszatekerés renderazonosítói (Szfv k16, #547), időrendben."""
        return list(range(self.closing_first, self.closing_first + self.closing_frames))

    def is_closing(self, frame: float) -> bool:
        """A kocka a saját záró visszatekerésé-e."""
        n = self.closing_frames
        return n > 0 and self.closing_first <= frame <= self.closing_first + n - 1

    @property
    def closing_hold_frames(self) -> int:
        """A saját záró visszatekerés végi megállás (a nyitókép) kockái: CLOSING_HOLD_S, de
        legfeljebb a szakasz negyede."""
        return min(round(CLOSING_HOLD_S * self.fps), self.closing_frames // 4)

    def closing_year(self, frame: float) -> float:
        """A saját záró visszatekerés éve: a jelen évéből (a film utolsó kulcsa) egyenletes
        év/s-mal a kezdőévig, ahová a szakasz vége előtt `closing_hold_frames` kockával ér, és ott
        áll (#547, rendező 2026-11-21: „a visszatekerés a végén rohan”)."""
        hi, lo = self.keys[-1][1], self.keys[0][1]
        arrive = max(self.closing_frames - self.closing_hold_frames, 1)
        k = min(max(frame - self.closing_first, 0.0), float(arrive))
        return hi - (hi - lo) * k / arrive

    @cached_property
    def closing_positions(self) -> tuple[float, ...]:
        """A saját záró kockák helye a prológusban (tört kocka): ahol a prológus éve a záró
        kocka évével egyezik (felezéssel; a prológus éve monoton fogy), a végi megállás alatt
        egyenletesen a prológus utolsó kockájáig (a nyitópóz, a kinőtt tábor), és az utolsó
        CLOSING_TAIL_S pontosan azon. A sor CLOSING_WARP_SMOOTH_S-sel simított (a két lassuló
        prológusvégen az egyenletes év különben ugrásszerű kamerautat kérne)."""
        n = self.closing_frames
        if not n:
            return ()
        a0, b0 = float(self.frame_end + 1), float(self.last_frame)

        def at(year: float) -> float:
            if self.year_at(a0) <= year:
                return a0
            a, b = a0, b0
            for _ in range(48):
                m = (a + b) / 2
                a, b = (m, b) if self.year_at(m) > year else (a, m)
            return b
        arrive = max(n - self.closing_hold_frames, 1)
        first = self.closing_first
        out = [at(self.closing_year(first + k)) for k in range(min(arrive, n - 1) + 1)]
        reach = out[-1]
        # a végi megállás: a prológus megállásán át az utolsó kockájáig (ott a pálya a nyitópózon
        # áll, camera_plan._pinned_prologue_hold), az utolsó CLOSING_TAIL_S pontosan azon
        tail = min(max(2, round(CLOSING_TAIL_S * self.fps)), n - 1 - arrive)
        stop = n - tail
        out += [reach + (b0 - reach) * min((k - arrive) / max(stop - 1 - arrive, 1), 1.0)
                for k in range(arrive + 1, n)]
        out = [min(v, b0) for v in out[:stop]]
        # a lépések (prológuskocka / záró kocka) simítva, a két végén nyugalomból, és újra a
        # teljes útra skálázva: a hely a0-ból pontosan b0-ig ér, az utolsó CLOSING_TAIL_S ott áll
        steps = [b - a for a, b in zip(out, out[1:], strict=False)]
        steps = _smoothed_steps(steps, CLOSING_WARP_SMOOTH_S * self.fps)
        total = sum(steps)
        pos, acc = [out[0]], out[0]
        for d in steps:
            acc += d * (b0 - out[0]) / total if total > 0 else 0.0
            pos.append(min(acc, b0))
        pos[-1] = b0
        return tuple(pos) + (b0,) * (n - stop)

    def closing_overlay_off(self, frame: float) -> bool:
        """A saját záró visszatekerésben nincs HUD, fejezetcím, címke, fotókártya és banner (a
        runtime ennek alapján rejti a feliratréteget; blender_contract.closing_hidden)."""
        return self.is_closing(frame)

    def frame_position(self, frame: int) -> float:
        """A renderelt kocka helye az idővonalon: az epilógus és a saját záró visszatekerés
        kockájáé a prológus tört időpontja, a többié önmaga."""
        if self.is_closing(frame):
            return self.closing_positions[round(frame) - self.closing_first]
        k = frame - self.last_frame - 1
        return self.epilogue_positions[k] if 0 <= k < len(self.epilogue_positions) else frame

    def prologue_gone_frame(self, year: float) -> int | None:
        """A prológus (a nyitó visszatekerés, az év visszafelé fut) első kockája, amelyen az év
        már `year` előtt jár: ettől a `year`-ben épült elem nem látszik (Codex k7 #1: a mai
        töltés; 2026-11-02: a hidak a római évekig a képen maradtak)."""
        return next((f for f in self.prologue_render_frames() if self.year_at(f) < year), None)

    def render_frames(self, step: int = 1) -> list[int]:
        """Minden `step`-edik képkocka; az utolsó mindig benne van, hogy a videó a záró
        állapottal (a mai várossal) érjen véget."""
        if step < 1:
            raise ValueError(f"a lépésköz legalább 1 legyen (most {step})")
        frames = list(range(self.frame_start, self.frame_end + 1, step))
        if frames[-1] != self.frame_end:
            frames.append(self.frame_end)
        return frames

    def seconds_at(self, frame: float) -> float:
        """A kocka ideje a film elejétől (s)."""
        return (frame - self.frame_start) / self.fps

    def film_seconds(self, year: float) -> float:
        """Az év filmideje (s a film elejétől; frame_at)."""
        return self.seconds_at(self.frame_at(year))

    def film_length(self) -> float:
        """A film (a prológus nélkül) hossza az utolsó kocka kezdetéig (s)."""
        return self.seconds_at(self.frame_end)

    @cached_property
    def hook_params(self) -> PrologueHook | None:
        """A visszatekerés horga (prologue_ease) a `prologue_hook`-ból, vagy None: a `year` helye a
        görbén (curve_position) és a `seconds` a prológus arányában. Ha a cél a HOOK_SHARE_MAX-os
        lökéssel sem érhető el (pl. {2 s, 101}), ValueError – nem teljesül csendben (review Codex
        P3); a scene.build_document a prepare-ben kéri, így ott bukik el."""
        if self.prologue_hook is None or not self.prologue_seconds:
            return None
        spec = self.prologue_hook
        tk = min(spec.seconds / self.prologue_seconds, 1.0)
        if len(curve := self.prologue_curve) >= 2:
            u = curve_position(curve, spec.year)
        else:
            first, last = self.keys[0][1], self.keys[-1][1]
            u = (last - spec.year) / max(last - first, 1e-9)
        share = hook_share(u, tk)
        if share > HOOK_SHARE_MAX:
            raise ValueError(f"timeline.prologue_hook {tuple(spec)}: {spec.seconds:g} s alatt "
                             f"{spec.year:g}-ig nem érhető el (a lökés {share:.2f} kellene, "
                             f"legfeljebb {HOOK_SHARE_MAX}; későbbi év vagy több másodperc)")
        return PrologueHook(tk, share) if share > 0.0 else None

    def prologue_t(self, frame: float) -> float:
        """A prológus kockájának helye a visszatekerésben (0..1): az első kockája (frame_end + 1)
        0 – a mai év, a film utolsó kockájának állapota –, az utolsó (last_frame) 1, a film első
        kockája. TikTok-k7 (#322, a tulajdonos: „2013-tól indulunk az elején, az 2026 legyen”;
        #323: a körbefutó videó első és utolsó kockája egyezzen): eddig az első kocka már egy
        lépéssel a visszatekerésben járt (t = 1/N), a horog-lökéssel 2026 → 2013."""
        if self.prologue_frames <= 1:
            return 1.0
        i, last = frame - self.frame_end - 1, self.prologue_frames - 1
        if (hold := self.prologue_hold_frames) <= 0:
            return min(max(i / last, 0.0), 1.0)
        # Szfv k13 (#532/4): a `prologue_hold_s` alatt már a kezdőév áll; a visszatekerés eleje
        # (PROLOGUE_HOLD_FROM része) a régi ütemben megy, csak a második része gyorsul – az egész
        # sűrítése a kamera 2,4 s-nál lévő lassú fordulását is 60° fölé vitte (plan_check
        # „megfordulás menet közben”)
        mid = PROLOGUE_HOLD_FROM * last
        if i <= mid:
            return max(i / last, 0.0)
        end = max(last - hold, mid + 1)
        return min(PROLOGUE_HOLD_FROM + (1 - PROLOGUE_HOLD_FROM) * (i - mid) / (end - mid), 1.0)

    @property
    def prologue_hold_frames(self) -> int:
        """Szfv k13 (#532/4): a prológus végi megállás kockái (`prologue_hold_s`)."""
        return min(round(self.prologue_hold_s * self.fps), max(self.prologue_frames // 4, 0))

    def year_at(self, frame: float) -> float:
        """Szakaszonként lágyított (smoothstep) átmenet: a kulcsévszámoknál lassul,
        így a fejezetcímeknél megáll egy pillanatra az idő."""
        if self.is_closing(frame):  # Szfv k16 (#547): a saját zárás, egyenletes év/s-mal
            return self.closing_year(frame)
        if frame > self.frame_end and self.prologue_frames:  # prológus: lágyan vissza
            ease = prologue_ease(self.prologue_t(frame), self.hook_params)
            if len(curve := self.prologue_curve) >= 2:  # az elemek megjelenése szerint
                return curve_year(curve, ease)
            first, last = self.keys[0][1], self.keys[-1][1]
            return last - (last - first) * ease
        return self._year_table.at(frame, self._ease_fn)

    @cached_property
    def _year_table(self) -> PiecewiseTable:
        """A kulcsok keresőtáblája (#446): a year_at és a frame_at közös, egyszer épített alapja
        (a piecewise hívásonként újraépítette a kulcslistát)."""
        return PiecewiseTable(self.keys)

    @cached_property
    def _ease_fn(self):
        return smoothstep if self.ease == "smooth" else None

    @cached_property
    def _frame_memo(self) -> dict[float, float]:
        return {}

    def title_weight(self, frame: float) -> float:
        """A középső cím súlya a kockán (title_weight a film két végével, az fps-sel és a záró
        cím `closing_title_s`-ével; review F2: a runtime és a plan_check innen hívja)."""
        return title_weight(frame, self.frame_start, self.frame_end, self.fps,
                            self.closing_title_s)

    def opening_title_frames(self) -> list[int]:
        """A film első felének kockái, amelyeken a (nyitó) középső cím látszik (title_alpha > 0;
        review Fowler P3-1: a plan_check több ellenőrzése közös helyről)."""
        from .blender_contract import title_alpha

        mid = (self.frame_start + self.frame_end) // 2
        return [f for f in range(self.frame_start, mid)
                if title_alpha(self.title_weight(f)) > 0.0]

    def closing_title_frames(self) -> list[int]:
        """A film második felének kockái, amelyeken a záró középső cím látszik."""
        from .blender_contract import title_alpha

        mid = (self.frame_start + self.frame_end) // 2
        return [f for f in range(mid, self.frame_end + 1)
                if title_alpha(self.title_weight(f)) > 0.0]

    def caption_at(self, year: float) -> Caption | None:
        started = [c for c in self.captions if c.year <= year]
        if not started:
            return None
        c = started[-1]
        if c.hold is not None and year > c.year + c.hold:
            return None
        return c

    def caption_at_frame(self, frame: float,
                         fade_seconds: float = 0.5) -> tuple[Caption, float] | None:
        """(fejezetcím, átlátszóság 0..1) a képkockán. `caption_seconds` mellett a cím az
        évének képkockájától ennyi ideig látszik, ki- és beúszással (Latos: 4–6 s, utána
        szünet); nélküle a következő címig, teljes erővel.

        Szerződés (#340, k28 review P3-7): a cím ablakán belül mindig (cím, átlátszóság) – az
        átlátszóság 0 is lehet (a csúszó címsáv nyílása és zárása, a zárás felirat nélküli vége);
        az ablakon kívül None. A „van-e itt fejezetcím” kérdés így mindkét filmtípusban ugyanaz
        (banner_at_frame, a runtime műemléksávja); a láthatóság az átlátszóság."""
        if frame > self.frame_end:  # a prológus alatt nincs fejezetcím
            return None
        shown = self._caption_at_frame(frame, fade_seconds)
        clear = self.closing_clear_frame()
        if shown is None or clear is None:
            return shown
        # a zárás vége felirat nélkül (Paris PE1) – minden címre, mindkét módban; a fejezet
        # ablaka (kamera, szürkítés) nem rövidül (Codex iter2)
        return shown[0], shown[1] * self._closing_factor(frame, clear, fade_seconds)

    def _closing_factor(self, frame: float, clear: float, fade_seconds: float) -> float:
        """A zárás felirat nélküli vége előtti kiúszás 0..1 (a fejezetcímnek és a csúszó
        címsávnak közös; review P2-2)."""
        return min(max((clear - frame) / (fade_seconds * self.fps), 0.0), 1.0)

    def _slide_frames(self, start: float, end: float) -> float:
        """A címsáv csúszásának hossza kockában: `caption_band_slide_s`, de legfeljebb az ablak
        negyede – a rövid (a következő cím által elvágott) ablakban is marad szövegidő (k28 review,
        Codex P2-2: 0,5 s-os ablakban 0,4 s-os csúszással a szöveg sosem látszott)."""
        return min((self.caption_band_slide_s or 0.0) * self.fps, max(end - start, 0.0) / 4)

    def text_window(self, cap: Caption) -> tuple[float, float]:
        """A fejezetcím szövegének ablaka (az olvashatóság mérése): a caption_window, csúszó
        címsávnál a látszás ablaka (title_window, a `lead_s`-sel együtt) mindkét végén a
        csúszással szűkítve (k28 review P2-1; Codex a javításra: nem a caption_window-ból)."""
        if self.caption_band_slide_s is None or self.caption_seconds is None:
            return self.caption_window(cap)
        start, end = self.title_window(cap)
        slide = self._slide_frames(start, end)
        return start + slide, end - slide

    def _caption_at_frame(self, frame: float,
                          fade_seconds: float) -> tuple[Caption, float] | None:
        if self.caption_seconds is None:
            cap = self.caption_at(self.year_at(frame))
            return (cap, 1.0) if cap and cap.show else None
        first, last = self.keys[0][1], self.keys[-1][1]
        started = [c for c in self.captions  # az idővonalon kívüli címek sosem látszanak
                   if first <= c.year <= last and c.show
                   and self.title_window(c)[0] <= frame]
        if not started:
            return None
        cap = started[-1]
        start, end = self.title_window(cap)
        if frame >= end:
            return None
        fade = fade_seconds * self.fps
        # #331: csúszó sávnál a szöveg a sáv kinyílása után jön, és bezárása előtt megy
        slide = self._slide_frames(start, end)
        alpha = min((frame - start - slide) / fade, (end - slide - frame) / fade, 1.0)
        return cap, max(alpha, 0.0)

    def caption_band_at_frame(self, frame: float, fade_seconds: float = 0.5) -> float:
        """A címsáv kiterjedése 0..1 a képkockán (k28, #331: „csík alja lecsúszik, szöveg
        megjelenik, szöveg eltűnik, csík alja visszacsúszik”). `caption_band_slide_s` mellett
        a cím ablakának elején és végén ennyi ideig nyílik és zárul (smoothstep), közben a
        szöveg nem látszik; nélküle a szöveg átlátszósága (a sáv vele együtt áttűnik)."""
        if self.caption_band_slide_s is None or self.caption_seconds is None:
            shown = self.caption_at_frame(frame, fade_seconds)
            return shown[1] if shown else 0.0
        shown = self._caption_at_frame(frame, fade_seconds) if frame <= self.frame_end else None
        if shown is None:
            return 0.0
        start, end = self.title_window(shown[0])
        slide = max(self._slide_frames(start, end), 1e-9)
        open_ = smoothstep(min(max(min((frame - start) / slide, (end - frame) / slide), 0.0), 1.0))
        if (clear := self.closing_clear_frame()) is not None:  # a zárás vége felirat nélkül
            open_ *= self._closing_factor(frame, clear, fade_seconds)
        return open_

    def caption_window(self, cap: Caption) -> tuple[float, float]:
        """A fejezet első és utolsó utáni képkockája: `caption_seconds` (vagy dwell)
        ideig, de legfeljebb a következő fejezetig; időzítés nélkül a következő
        fejezetig, a `hold` végéig vagy az idővonal végéig."""
        start = self.frame_at(cap.year)
        later = [self.frame_at(c.year) for c in self.captions_in_range() if c.year > cap.year]
        limit = min([*later, float(self.frame_end + 1)])  # az utolsó kocka is látszik
        if self.caption_seconds is not None:  # mint a caption_at_frame időzített módja
            end = start + max(self.caption_seconds, cap.dwell_seconds or 0) * self.fps
        elif cap.hold is not None and cap.year + cap.hold < self.keys[-1][1]:
            end = self.frame_at(cap.year + cap.hold)  # mint a caption_at: a hold végéig
        else:
            end = limit
        return start, min(end, limit)

    def title_window(self, cap: Caption) -> tuple[float, float]:
        """A fejezetcím látszásának ablaka: mint a caption_window (a kamera, a fotók és a
        kiemelések ezt használják, az nem változik), de `lead_s`-sel korábban kezdődik, és
        csak a látható (show) következő cím vágja el (KF1/KE1, Codex iter3)."""
        start, end = self.caption_window(cap)
        start -= cap.lead_s * self.fps
        if self.caption_seconds is not None:
            end = start + cap.lead_s * self.fps \
                + max(self.caption_seconds, cap.dwell_seconds or 0) * self.fps
        later = [self.frame_at(c.year) - c.lead_s * self.fps for c in self.captions_in_range()
                 if c.year > cap.year and c.show]
        return start, min([end, *later, float(self.frame_end + 1)])

    def closing_clear_frame(self) -> float | None:
        """Innentől a film végéig nincs felirat és címke, csak a város és az évszám (Paris
        PE1: a néző „megnézi” a végeredményt); csak záróképes (heritage) filmben."""
        if not any(c.heritage for c in self.captions_in_range()):
            return None
        return float(self.frame_end + 1) - CLOSING_CLEAR_S * self.fps

    def captions_in_range(self) -> list[Caption]:
        """A fejezetek, amelyeknek az éve az idővonal kulcsai közé esik (csak ezek látszanak)."""
        first, last = self.keys[0][1], self.keys[-1][1]
        return [c for c in self.captions if first <= c.year <= last]

    def visible_captions(self, lo: float, hi: float) -> list[Caption]:
        """A látható (show) fejezetcímek a [lo, hi] évtartományban, az idővonalon belül, a
        konfig sorrendjében (k22, Google k21 #9: egy szabály a vonatnak, a telepeseknek és az
        ellenőrzéseknek)."""
        return [c for c in self.captions_in_range() if c.show and lo <= c.year <= hi]

    def visible_caption(self, year: float) -> Caption | None:
        """Az évhez tartozó látható fejezetcím (azonos évnél az első), vagy None."""
        return next(iter(self.visible_captions(year, year)), None)

    def caption_progress_at_frame(self, frame: float) -> tuple[Caption, float] | None:
        """Az éppen látszó fejezet (mint a caption_at_frame: a legutóbb kezdődött, az
        idővonalon belüli) és hogy az idejének hányadánál tart (0..1); a fotókártya
        ehhez igazodik, így egyszerre csak egy kártya látszik."""
        if self.closing_overlay_off(frame):
            return None
        started = [c for c in self.captions_in_range() if self.frame_at(c.year) <= frame]
        if not started:
            return None
        cap = max(started, key=lambda c: c.year)
        start, end = self.caption_window(cap)
        if not start <= frame < end:
            return None
        return cap, (frame - start) / (end - start)

    def frame_at(self, year: float) -> float:
        """A `year_at` inverze (az év monoton nő): a legkorábbi kocka, ahol az év eléri a `year`-t,
        60 lépéses felezéssel. #446: a felezés a keresőtáblán fut (interp.PiecewiseTable
        .first_at_least: csak a célt tartalmazó szakaszon számol), és évenként megjegyzett –
        az eredmény bitre a régi (tests/test_frame_at_table.py)."""
        memo = self._frame_memo
        if (got := memo.get(year)) is None:
            if len(memo) >= FRAME_MEMO_MAX:  # korlátos memória (Codex #446 review)
                memo.clear()
            got = memo[year] = self._year_table.first_at_least(year, self._ease_fn)
        return got

    # --- vágások (2026-11-09, CutSpec): csak a `cut`-os fejezetek előtt ---

    def chapter_frame(self, year: float) -> float:
        """A fejezet kockája a vágásokhoz: kulcsévnél a (legelső ilyen) kulcs pontos kockája,
        különben frame_at. A smoothstep a kulcsnál lapos, így a felezés ott a kockát csak
        ~1e-4-re találja el (az évugrás pinelt kulcsánál 792,9998 a 793 helyett), és a pontos
        félnél ez egy kockát tévesztett a vágáson (Codex k3c P2-1)."""
        key = next((float(f) for f, y in self.keys if y == year), None)
        return self.frame_at(year) if key is None else key

    @cached_property
    def cuts(self) -> tuple[Cut, ...]:
        """A vágások időrendben. A fekete első kockája úgy esik, hogy a kivilágosodás a fejezetcím
        megjelenése (a fejezet kockája − `lead_s`) előtt CUT_TITLE_GAP_S-sel érjen véget: a cím a
        kivilágosodás után jön. Vágás nélküli filmen üres (a régi működés)."""
        out = []
        for cap in self.captions_in_range():
            if cap.cut is None:
                continue
            spec = cap.cut
            start = _round_half_up(self.chapter_frame(cap.year) - cap.lead_s * self.fps)
            # Sydney k3 P3-5: a látható cím a kivilágosodás vége után CUT_TITLE_GAP_S-sel indul
            # (a kép előbb „leül”, aztán jön a felirat); a rejtett (show: false) fejezetnél
            # nincs mire várni
            frame = start - _cut_tail_frames(spec, cap.show, self.fps)
            out.append(Cut(frame, spec.fade_out_s, spec.black_s, spec.fade_in_s, cap.year,
                           spec.jump_year))
        return tuple(sorted(out))

    def cut_frames(self) -> list[int]:
        """A vágások kockái (a fekete első kockája: itt ugrik a póz)."""
        return [c.frame for c in self.cuts]

    def transition_before(self, year: float) -> str:
        """A `year` fejezet előtti átmenet fajtája: CUT (vágás: elsötétülés, fekete,
        kivilágosodás, a póz a feketében ugrik) vagy FLY (a kamera repül, a régi működés). A
        fejezet `cut` mezőjét csak ez és a `cuts` olvassa (Fowler/Google P1-2)."""
        return CUT if self.cut_at(year) is not None else FLY

    def cut_at(self, year: float) -> int | None:
        """A `year` fejezet előtti vágás kockája, vagy None (repülés)."""
        return next((c.frame for c in self.cuts if c.year == year), None)

    def segments(self) -> list[tuple[int, int]]:
        """A film szakaszai (képei) a vágások közt (első, utolsó kocka; az utolsóban a prológus
        is). A szakaszolás egyetlen forrása: a kamerapálya szakaszonként épül és simul
        (camera_plan.segmented, smooth_segments), az ellenőrzés szakaszonként mér
        (plan_check.segment_plans), a kockapár-mérés a `crosses_cut`-tal hagyja ki a határt."""
        bounds = [self.frame_start, *self.cut_frames(), self.last_frame + 1]
        return [(a, b - 1) for a, b in zip(bounds, bounds[1:], strict=False)]

    def crosses_cut(self, a: float, b: float) -> bool:
        """Az (a, b] kockaköz átível-e szakaszhatáron (vágáson): a két kocka két külön képhez
        tartozik (a `segments` határai)."""
        return any(a < c.frame <= b for c in self.cuts)

    def cut_zones(self) -> list[tuple[int, int]]:
        """Az áttűnések kockái [első, utolsó utáni) (Cut.zone): a check_render kivételei
        (video_time.video_cut_windows). Az áttűnést a post.cut_fade_filter teszi a képre,
        ugyanezekből a kockákból (Cut.fade_frames, a post.json `cuts`-a)."""
        return [c.zone(self.fps) for c in self.cuts]

    def highlight_at(self, year: float,
                     grow_years: float = GROW_YEARS) -> tuple[Highlight, str] | None:
        """(kiemelés, "building" | "done"), ha épp épül vagy nemrég készült el."""
        for h in self.highlights:
            if h.year - grow_years <= year < h.year:
                return h, "building"
            if h.year <= year <= h.year + h.hold:
                return h, "done"
        return None

    def banner_at_frame(self, frame: float) -> tuple[Highlight, str] | None:
        """A műemléksáv a képkockán: a kiemelés (highlight_at), de csak a saját fejezetének
        címe alatt – a fejezetek közti résben a kamera már másfelé tart, a sáv ott a képpel
        ellentmondó épületről szólna (kritika-2, kritika-3)."""
        if self.closing_overlay_off(frame):
            return None
        shown = self.highlight_at(self.year_at(frame))
        if shown is None:
            return None
        cap = self.caption_at_frame(frame)
        # a cím látszik (alpha > 0): a zárás felirat nélküli végén nincs sáv (#340 szerződése;
        # Fowler k29 2. kör P3-2)
        return shown if cap is not None and cap[1] > 0 and cap[0].year == shown[0].year else None

    def population_at(self, year: float) -> int | None:
        """Lakosságszám lineáris interpolációval; az első adat előtt None (a számláló ott
        nem látszik), az utolsó után a legutolsó érték."""
        if (first := self.population_shown_year()) is None or year < first:  # Fowler 5
            return None
        if len(self.population) == 1 or year < self.population[0][0]:
            # Szfv k12 (#523): a korábbi `population_from` az első adat értékét mutatja, „~”-mal
            # (population_estimated)
            return self.population[0][1]
        return round(piecewise(self.population, year))

    def population_shown_year(self) -> float | None:
        """Az első év, amikor a lakosságszám látszik (első adat, `population_from`), vagy None."""
        if not self.population:
            return None
        # Szfv k12 (#523, kritika-szekesfehervar-k11 HUD 6.: a számláló 0:10-kor jelent meg, a HUD
        # többi eleme 0:04-től látszott): a `population_from` az első adat előtti is lehet – addig
        # becsült érték (population_estimated)
        return self.population_from if self.population_from is not None \
            else self.population[0][0]

    def population_estimated(self, year: float) -> bool:
        """Szfv k12 (#523): az első adat előtti (a `population_from`-mal korábbra húzott) szám
        becsült: a HUD „~” jellel írja (hud_state)."""
        return bool(self.population) and year < self.population[0][0]

    def population_alpha(self, frame: float) -> float:
        """A lakosságszám átlátszósága (#292): a filmben megjelenő számláló POPULATION_FADE_S
        alatt úszik be; a film első kockáján már látszó számláló végig 1 (a HUD áttűnése szoroz)."""
        first = self.population_shown_year()
        if first is None:
            return 1.0
        start = self.frame_at(first)
        if start <= self.frame_start or frame > self.frame_end:
            return 1.0
        return min(max((frame - start) / (POPULATION_FADE_S * self.fps), 0.0), 1.0)

    @property
    def duration_s(self) -> float:
        """A videó hossza másodpercben (az utolsó kocka is beleszámít)."""
        return (self.frame_end - self.frame_start + 1) / self.fps

    def effect_frames(self, effect: Effect) -> tuple[float, float]:
        """Az effekt első és utolsó utáni képkockája (legalább a felirata idejéig)."""
        start = self.frame_at(effect.year)
        end = self.frame_at(effect.year + effect.years)
        if self.fire_stops_time and effect.kind in FIRE_STOP_KINDS and self.caption_seconds:
            # Szfv k16 (#543): a tűz a fejezet megállásán belül ég ki (az év alatta áll), az
            # `years` itt nem nyújtja a futó évekbe
            return self._stand_span(effect.year)
        if self.caption_seconds is not None:
            dwell = max((c.dwell_seconds or 0 for c in self.captions if c.year == effect.year),
                        default=0)
            end = max(end, start + max(self.caption_seconds, dwell) * self.fps)
        return start, end

    def _stand_span(self, year: float) -> tuple[float, float]:
        """Az év fejezetének megállója (első, utolsó utáni kocka)."""
        dwell = max((c.dwell_seconds or 0 for c in self.captions if c.year == year), default=0)
        # a kulcsév pontos kockája (chapter_frame): a frame_at felezése a lapos kulcsnál
        # 490,9999-et adott, és az előző kocka (az év még fut) a tűzhöz tartozott
        start = self.chapter_frame(year)
        return start, start + max(self.caption_seconds or 0, dwell) * self.fps

    def fire_stand_spans(self) -> list[tuple[float, float]]:
        """Szfv k16 (#543): a tűzesemények égési ablakai (első, utolsó utáni kocka), ha a
        `fire_stops_time` be van kapcsolva – alatta az év áll; különben üres."""
        if not self.fire_stops_time:
            return []
        lo, hi = self.keys[0][1], self.keys[-1][1]
        return sorted(self.effect_frames(e) if e.kind in FIRE_STOP_KINDS else self._stand_span(y)
                      for e in self.effects
                      if (y := stop_year(e.kind, e.year, e.params)) is not None and lo <= y <= hi)

    def effect_window_years(self, effect: Effect) -> tuple[float, float]:
        """(a teljes erő kezdetének éve, a vége éve): a pusztulás a csúcson történik, az
        újjáépítés csak a vége után kezdődhet (citylapse.ruins)."""
        if self.caption_seconds is None:
            return effect.year + 0.25 * effect.years, effect.year + effect.years
        start, end = self.effect_frames(effect)
        return self.year_at(start + 0.25 * (end - start)), self.year_at(end)

    def effect_intensity(self, effect: Effect, frame: float) -> float:
        """Az effekt erőssége a képkockán. Ha a fejezetcímek időzítettek
        (`caption_seconds`), az effekt legalább addig tart, amíg a felirata látszik
        (különben pl. a tűz kialszik, mielőtt a „TŰZVÉSZ” felirat eltűnne)."""
        if self.caption_seconds is None:
            return effect.intensity(self.year_at(frame))
        if not self.keys[0][1] <= effect.year <= self.keys[-1][1]:
            return 0.0  # az idővonalon kívül kezdődő effekt (a frame_at a végekre szorítana)
        start, end = self.effect_frames(effect)
        if not start <= frame < end:
            return 0.0
        p = (frame - start) / (end - start)
        return smoothstep(min(p / 0.25, (1 - p) / 0.25, 1.0))

    def active_effects(self, year: float) -> list[Effect]:
        return [e for e in self.effects if e.intensity(year) > 0]

    def era_at(self, year: float) -> Era | None:
        started = [e for e in self.eras if e.year <= year]
        return started[-1] if started else None

    def year_dim_spans(self) -> list[tuple[float, float]]:
        """A halvány évszám szakaszai (első kocka, utolsó utáni kocka): az egymást követő
        álló kulcsszakaszok (YEAR_DIM_RATE alatt) összevonva, a `flow` fejezetek ablakán kívül,
        legalább YEAR_DIM_MIN_S hosszan. Egyszer számolva (a runtime minden kockán kérdezi)."""
        return self._year_dim_spans

    @cached_property
    def _year_dim_spans(self) -> list[tuple[float, float]]:
        # k22 (Fowler #10): cached_property – a frozen dataclass __dict__-jébe ír, a
        # dataclasses.replace új példánya üres gyorsítótárral indul
        spans: list[list[float]] = []
        for (fa, ya), (fb, yb) in zip(self.keys, self.keys[1:], strict=False):
            if (yb - ya) / ((fb - fa) / self.fps) >= YEAR_DIM_RATE:
                continue
            if spans and spans[-1][1] >= fa:
                spans[-1][1] = fb
            else:
                spans.append([float(fa), float(fb)])
        flows = [self.caption_window(c) for c in self.captions_in_range() if c.flow]
        out = []
        for a, b in spans:  # a `flow` fejezet alatt megy az idő (#115): ott sosem halvány
            pieces = [(a, b)]
            for fa, fb in flows:
                pieces = [p for x, y in pieces
                          for p in ((x, min(y, fa)), (max(x, fb), y)) if p[1] > p[0]]
            out += [p for p in pieces if p[1] - p[0] >= YEAR_DIM_MIN_S * self.fps]
        return out

    def year_dim(self, frame: float) -> float:
        """0 = fut az idő, 1 = áll: a halvány évszám súlya (P2-2). A tartáson belül
        YEAR_DIM_FADE_S alatt úszik be és ki; a prológusban és az epilógusban 0."""
        if frame > self.frame_end:
            return 0.0
        fade = YEAR_DIM_FADE_S * self.fps
        for a, b in self.year_dim_spans():
            if a <= frame < b:
                return smoothstep(min((frame - a) / fade, (b - frame) / fade, 1.0))
        return 0.0

    def year_alpha(self, frame: float) -> float:
        """A bal alsó évszám átlátszósága a halványításból (a HUD áttűnése szorozza)."""
        if self.year_stop_mark == "underline":  # Szfv k12 (#526a): fehér marad
            return 1.0
        return 1.0 - YEAR_DIM_DEPTH * self.year_dim(frame)

    def year_rule(self, frame: float) -> float:
        """Az évszám alatti vonal átlátszósága (0–1; #526a): `year_stop_mark` „underline”
        mellett a megállás súlya (year_dim), különben 0."""
        return self.year_dim(frame) if self.year_stop_mark == "underline" else 0.0

    def place_at_frame(self, frame: float) -> str | None:
        """Az éppen tartó megálló városrésze (`places`, P3-3), ha a megálló legalább
        PLACE_MIN_S hosszú; különben None."""
        shown = self.caption_progress_at_frame(frame)
        if shown is None or not (place := self.places.get(shown[0].year)):
            return None
        start, end = self.caption_window(shown[0])
        return place if (end - start) / self.fps >= PLACE_MIN_S else None

    def hud_state(self, frame: float) -> "HudState":
        """A HUD állapota a kockán (hud_state; 4. review, FR4-4)."""
        return hud_state(self, frame)

    def hud_row_lift(self, lay, frame: float) -> float:
        """A felső HUD-sor korszakonként állandó emelése a kockán (hud_row_lift; GR4-4)."""
        return hud_row_lift(self, lay, frame)

    def era_text(self, frame: float) -> str:
        """A HUD korszakszövege: a korszak rövid neve, a megállón a városrész nevével."""
        era = self.era_at(self.year_at(frame))
        name = (era.label or era.name) if era else ""
        place = self.place_at_frame(frame)
        return PLACE_SEP.join(p for p in (name, place) if p)

    def visible_labels_at(self, frame: float) -> list[Label]:
        """A képkockán látható feliratok: `chapters` esetén csak a felsorolt fejezetek
        ablakában (caption_window: a rejtett fejezeteké is), különben az évszabály."""
        if self.closing_overlay_off(frame):
            return []
        year, windows = self.year_at(frame), self._chapter_windows()
        return [lb for lb in self.labels if self._label_visible(lb, frame, year, windows)]

    def label_visibility(self, frames) -> list[list[bool]]:
        """Címkénként (a `labels` sorrendjében) a `frames` kockáin: látható-e (mint a
        `visible_labels_at`, de a fejezetablakokat egyszer számolja – a labels.label_motion
        a teljes pályán kéri; k19, arXiv-k19 P1-3)."""
        windows = self._chapter_windows()
        years = [self.year_at(f) for f in frames]
        return [[self._label_visible(lb, f, y, windows) for f, y in zip(frames, years, strict=True)]
                for lb in self.labels]

    def _chapter_windows(self) -> dict[float, tuple[float, float]]:
        return {c.year: self.caption_window(c) for c in self.captions
                if any(lb.chapters and c.year in lb.chapters for lb in self.labels)}

    def _label_visible(self, lb: Label, frame: float, year: float,
                       windows: dict[float, tuple[float, float]]) -> bool:
        if self.closing_overlay_off(frame):
            return False
        if lb.prologue_s is not None and frame > self.frame_end:
            return frame - self.frame_end <= lb.prologue_s * self.fps
        if lb.chapters is None:
            return (lb.from_year is None or lb.from_year <= year) and (
                lb.to_year is None or year <= lb.to_year)
        # k24 (#245): a fejezetablakban is csak a `from_year` után (a falu templomcímkéje a
        # templom kinövése után, scene.anchor_village_labels)
        # Szfv k12 (#526b): a `to_year` is (a fejezetcímke a hosszú megálló végéig sem áll)
        return (lb.from_year is None or lb.from_year <= year) and (
            lb.to_year is None or year <= lb.to_year) and any(
            (w := windows.get(y)) is not None and w[0] <= frame < w[1] for y in lb.chapters)

    def label_weight(self, lb: Label, frame: float) -> float:
        """A felirat időbeli súlya (0..1): a `prologue_s` címke a prológusbeli ablaka végén
        LABEL_OUT_S alatt elhalványul (k15, #71: kiúszás nélkül villant), máskor 1."""
        if lb.prologue_s is None or frame <= self.frame_end:
            return 1.0
        left = lb.prologue_s * self.fps - (frame - self.frame_end)
        return min(max(left / (LABEL_OUT_S * self.fps), 0.0), 1.0)

    def visible_labels(self, year: float) -> list[Label]:
        return [lb for lb in self.labels if (lb.from_year is None or lb.from_year <= year)
                and (lb.to_year is None or year <= lb.to_year)]

    @classmethod
    def from_dict(cls, d: dict) -> "Timeline":
        return cls(
            fps=d["fps"],
            keys=[(int(f), float(y)) for f, y in d["keys"]],
            captions=[Caption(**{**_known(Caption, c), "cut": CutSpec.from_value(c.get("cut"))})
                      for c in d.get("captions", [])],
            labels=[Label(**{**_known(Label, lb), **({"chapters": tuple(lb["chapters"])}
                                                     if lb.get("chapters") else {})})
                    for lb in d.get("labels", [])],
            highlights=[Highlight(**_known(Highlight, h)) for h in d.get("highlights", [])],
            eras=[Era(**_known(Era, e)) for e in d.get("eras", [])],
            population=[(_pop_year(y), int(n)) for y, n in d.get("population", [])],
            effects=[Effect(**_known(Effect, e)) for e in d.get("effects", [])],
            ease=d.get("ease", "smooth"),
            caption_seconds=d.get("caption_seconds"),
            caption_band_slide_s=d.get("caption_band_slide_s"),
            prologue_seconds=d.get("prologue_seconds", 0.0),
            thousands_separator=d.get("thousands_separator", " "),
            prologue_curve=tuple(float(y) for y in d.get("prologue_curve", ())),
            prologue_hook=(HookSpec(float(h["seconds"]), float(h["year"]))
                           if (h := d.get("prologue_hook")) else None),
            epilogue_positions=tuple(float(p) for p in d.get("epilogue_positions", ())),
            epilogue_cloud_frames=tuple(int(n) for n in d.get("epilogue_cloud_frames", ())),
            title_only_opening=d.get("title_only_opening", False),
            places={int(p["year"]): p["place"] for p in d.get("places", [])},
            population_from=d.get("population_from"),
            year_stop_mark=d.get("year_stop_mark", "dim"),
            closing_title_s=float(d.get("closing_title_s", 0.0)),
            prologue_hold_s=float(d.get("prologue_hold_s", 0.0)),
            label_edge_fade=d.get("label_edge_fade", False),
            fire_stops_time=d.get("fire_stops_time", False),
            closing_rewind_seconds=float(d.get("closing_rewind_seconds", 0.0)),
        )


class HudState(NamedTuple):
    """A HUD egy kockán (Timeline.hud_state): az évszám szövege és értéke, a korszak (Era | None)
    és a szövege (a városrésszel), a lakosság szövege ("" ha nincs adat), hogy látszik-e
    (beúszott), és hogy van-e adat (az ember-ikon ettől látszik). 4. review (FR4-3, FR4-4): egy
    NamedTuple, a runtime, a plan_check kártyái és a varrat-állapot is ebből ír."""
    year: str
    year_value: float
    era: "Era | None"
    era_text: str
    population: str
    population_visible: bool
    has_population: bool

    @property
    def flag(self):
        """A korszak zászlaja (None: nincs)."""
        return self.era.flag if self.era is not None and self.era.flag else None


def hud_state(timeline: "Timeline", frame: float) -> HudState:
    """A HUD szövegei a kockán, ahogy a runtime írja és a plan_check méri (3. review, FR3-3: eddig
    a runtime update-je, a plan_check.card_texts és a hud-dobozok külön rakták össze): az évszám
    egészre vágva, a lakosság százasra kerekítve (Constantinople KF5: a becsült szám ne tűnjön
    fejpontosnak). A Timeline.hud_state(frame) metódus ezt hívja."""
    year = timeline.year_at(frame)
    pop = timeline.population_at(year)
    text = format_thousands(round(pop, -2), timeline.thousands_separator) if pop else ""
    if text and timeline.population_estimated(year):  # Szfv k12 (#523): becsült szám
        text = POPULATION_ESTIMATE_MARK + text
    return HudState(str(int(year)), year, timeline.era_at(year), timeline.era_text(frame), text,
                    bool(text) and timeline.population_alpha(frame) > 0, pop is not None)


def hud_row_lift(timeline: "Timeline", lay, frame: float) -> float:
    """A felső HUD-sor emelése a kockán (blender_contract.top_row_lift), korszakonként állandó
    (4. review, GR4-4: a HABSBURG-KOR-on belül a lakosság feltűnésekor a sor 2,7 px-t ugrott): a
    korszak alatt előforduló lakosság-állapotok (látszik / nem látszik; a beúszás egyirányú, ezért
    a korszak első és utolsó kockája adja) emelésének közepe – a kártyán mért felső és alsó hely
    egyik állapotban sem tér el a fele ugrásnál többel."""
    from .blender_contract import top_row_lift

    if lay.soft_bands:  # a lágy szélű (fekvő) képen nincs emelés (top_row_lift)
        return 0.0
    st = timeline.hud_state(frame)
    states = {st.population_visible}
    if st.era is not None:
        later = [e.year for e in timeline.eras if e.year > st.era.year]
        a = max(timeline.frame_start, math.ceil(timeline.frame_at(st.era.year)))
        b = min(timeline.frame_end, math.floor(timeline.frame_at(later[0])) - 1) if later \
            else timeline.frame_end
        states |= {timeline.hud_state(f).population_visible for f in (a, b) if a <= f <= b}
    lifts = [top_row_lift(lay, st.era_text, flag=st.flag, population=v) for v in sorted(states)]
    return (min(lifts) + max(lifts)) / 2
