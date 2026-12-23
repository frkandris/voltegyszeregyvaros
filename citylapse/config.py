"""Város-konfiguráció betöltése és korai ellenőrzése (ne Blenderben derüljön ki a hiba)."""

import json
import math
import re
from pathlib import Path
from typing import NamedTuple

from . import research_gate
from .blast import BLAST_DELAY_S, BLAST_S, COLLAPSE_YEARS
from .blender_contract import TITLE_FADE_S, layout
from .geo import expand_bbox
from .interp import validate_keys
from .timeline import (
    EFFECT_KINDS,
    LABEL_ANCHORS,
    YEAR_DIM_RATE,
    YEAR_RUN_RATE,
    CutSpec,
    Timeline,
    auto_keys,
    cut_lead_frames,
    with_cut_jumps,
)

REQUIRED = ("name", "title", "bbox", "center", "core", "terrain", "year_range",
            "proxy_years", "timeline", "camera")
# a név könyvtárnévként és `rm -rf` célpontjaként is szerepel: csak biztonságos karakterek
_SAFE_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
# a visszatekerés végén legalább ennyi állókép a film indulása előtt (#113); a változat
# plan_check.rest_min_s-e csak lazíthat rajta. TikTok-k1 re-review #3: itt, hogy a konfig
# ellenőrzése ne függjön a plan_check-től (az innen importálja)
REST_MIN_S = 2.5
# a fejezetcím közepén a látható pontok legfeljebb ennyi része üres rét (plan_check.check_meadow;
# itt, hogy a plan_check.meadow_accepted ellenőrzése ne importálja a plan_check-et)
MAX_MEADOW = 0.65
# TikTok-k2 (#272, kritika-tiktok-k1 P3-1: „A NAGY ÁRVÍZ” 1815-ös évszámnál jelent meg, 23 évvel az
# árvíz előtt): a fejezetcím megjelenésekor a HUD éve legfeljebb ennyivel jár a fejezet éve előtt
# (a hosszú filmben a lead_s-es címek 6,1 évvel)
TITLE_LEAD_YEARS = 10.0
# TikTok-k2 (#273, kritika-tiktok-k1 P3-2): a középső cím és a fejezetcím legfeljebb ennyi ideig
# látszik együtt (s; a hosszú film 0,33 s)
TITLE_OVERLAP_S = 0.5
# k24 (#254): az utolsó cím után a film végéig legfeljebb ennyi (s; plan_check „címritmus”)
TITLE_TAIL_MAX_S = 20.0
# konkurencia-k22 1.: két látható fejezetcím között legfeljebb ennyi (s; plan_check „címritmus”)
TITLE_GAP_MAX_S = 22.0
# kritika-k6–k8: ennél hosszabb szakasz látható fejezet nélkül „üres” (s; plan_check „tempó”)
EMPTY_MAX_S = 18.0
# Szfv k16 (#555, rendező 2026-11-21: „most ne spórolj a hosszszal, majd rövidítgetünk később”; a
# hosszkorlátok lazíthatók, ha a vágás nélküli repülés – #542 – több időt kér): a három ritmushatár
# változatonként legfeljebb ennyire lazítható
RHYTHM_MAX_S = 40.0
# Szfv k16 (#564, K9): a videó elején legfeljebb ennyi s állókép – a #121-es (rendező, 2026-10-31:
# „jelenjen meg először a … felirat, még 3 másodperc így nagytotálban”) 3 s-os címes tartás és egy
# kocka (a Szfv és a Sydney k14-es tervén 3,04 s)
OPENING_HOLD_MAX_S = 3.1
TAGLINE_MAX = 16  # a horogsor (output.intro.tagline) egy sorban fér el a függőleges képen


class _Limit(NamedTuple):
    """A `plan_check` konfigból felülírható határa (review F3/F5: egy táblában): alapérték (None:
    alapból nincs ilyen szabály), az engedett tartomány (`lo` nyitott-e), és hogy a változat
    lazít vagy szigorít-e (csak a dokumentációhoz)."""
    default: float | None
    lo: float
    hi: float
    lo_open: bool = False
    hi_open: bool = False


# a változat (`plan_check.<kulcs>`) felülírhatja; a tartományon kívüli érték ConfigError
PLAN_CHECK_LIMITS = {
    "rest_min_s": _Limit(REST_MIN_S, 0.0, REST_MIN_S, lo_open=True),  # csak lazít, nem 0
    "title_lead_years": _Limit(TITLE_LEAD_YEARS, 0.0, TITLE_LEAD_YEARS),  # csak szigorít
    "title_overlap_s": _Limit(TITLE_OVERLAP_S, 0.0, TITLE_OVERLAP_S),  # csak szigorít
    "title_tail_max_s": _Limit(TITLE_TAIL_MAX_S, 0.0, RHYTHM_MAX_S, lo_open=True),
    # Szfv k16 (#555): a címritmus és a tempó határa (alapból a konstansok; Sydney változatlan)
    "title_gap_max_s": _Limit(TITLE_GAP_MAX_S, 0.0, RHYTHM_MAX_S, lo_open=True),
    "empty_max_s": _Limit(EMPTY_MAX_S, 0.0, RHYTHM_MAX_S, lo_open=True),
    # TikTok-k2 (#266); Szfv k16 (#564, vágási elv K9: „az első kockától mozogjon”) óta minden
    # városon mér: alapból a #121-es 3 s-os címes nagytotál (output.intro.hold_s) és egy kocka
    "opening_hold_max_s": _Limit(OPENING_HOLD_MAX_S, 0.0, math.inf),
    # TikTok-k2 (#267, review F14): a pangás határa (alapból plan_check.STAGNANT_MAX_S, 4 s);
    # csak szigorít – a kritikus mércéje a rövid filmre: 2 s-nál hosszabb holt idő ne legyen
    "stagnant_max_s": _Limit(None, 0.0, 4.0, lo_open=True),
    # #270: bekapcsolja; a doboz mérete ÉS a belső 60% együtt (egy mérés, review F11)
    "group_min_area": _Limit(None, 0.0, 1.0, lo_open=True, hi_open=True),
    # TikTok-k3 (#287): bekapcsolja a hanglyuk-mérést (tools/audio_check.py duck_holes); a hosszú
    # film „levegővétele” (a zene az effekt előtt 9 dB-lel halkul, Constantinople KA1) szándékos
    "duck_hole_max_db": _Limit(None, 0.0, 30.0, lo_open=True),
    # TikTok-k3 (#295): bekapcsolja (plan_check.check_camera_departs); a cím vége → a kamera
    # indulása legfeljebb ennyi s
    "departure_max_s": _Limit(None, 0.0, 5.0),
    # TikTok-k3 (#291); Szfv k16 (#564, E6) óta alapból 20: a front romjainak legkisebb mérete (px,
    # a végleges képen; a kritika-tiktok-k2 P3-4 „a romok nem látszanak” a 20 px alattiakról szólt)
    "front_ruin_min_px": _Limit(20.0, 0.0, 100.0, lo_open=True),
    # Szfv k16 (rendező 2026-11-22: „Külön közeli kép” a 4. front romjaira): bekapcsolja; a rom
    # méretét nem csak az összedőlése után RUIN_LOOK_S-mal, hanem az összedőlésétől legfeljebb
    # ennyi s-ig (a film idején, az újjáépülése előtt) bármely nyugodt képen méri – a front utáni,
    # közelebbi megálló is mutathatja (a lángok a nyíl ablakán belül alszanak ki)
    "front_ruin_look_s": _Limit(None, 0.0, 30.0, lo_open=True),
    # TikTok-k3 (#288): bekapcsolja; a horog eltűnő épületeinek a belső 60%-ra eső része
    "hook_centre_min": _Limit(None, 0.0, 1.0, lo_open=True),
    # TikTok-k4 (#300): bekapcsolja; a kiemelt fejezet épületeinek legkisebb magassága (px, 1080p)
    "focus_min_px": _Limit(None, 0.0, 500.0, lo_open=True),
    # k29 (#321, #344): a címablakban kinövő kiemelt épületek legkisebb száma (plan_check.
    # check_focus_size; alapból FOCUS_MIN_COUNT = 2, csak lazít: a megállás nélküli templompályán
    # egyszerre egy templom nő ki – rendező 2026-11-05: „egyszerre egy van a középpontban”)
    "focus_min_count": _Limit(2, 1, 2),
    # TikTok-k7 (#321; Szfv k16, #564, K6 óta alapból 0,15, a TikTok értéke): plan_check.
    # check_focus_close – a templomszakasz (church_close_years, ennek híján a templomtúra:
    # event_checks.tour_spans) minden elért temploma a kinövése alatt legalább 1 s-ig ekkora része
    # a képmagasságnak, a kép közepéhez közel (CHURCH_CENTRE_MAX; 3. review, CR3-5)
    "focus_close_min": _Limit(0.15, 0.0, 1.0, lo_open=True),
    # TikTok-k7 (#321; Szfv k16, #564, E9 óta alapból 1,0): plan_check.check_desaturation_full; a
    # kiemelés teljes ideje alatt (a be- és kiúszás nélkül) a kép többi része legalább ennyire
    # szürke
    "desaturate_min": _Limit(1.0, 0.0, 1.0, lo_open=True),
    # k29 (#344): a teljes útréteg egy kódlépésében megjelenő rész (plan_check.check_street_growth;
    # alapból plan_check.STREET_STEP_MAX): a rövid idővonalon a vasutak (WHOLE_ROAD_KINDS, egyben)
    "street_step_max": _Limit(0.05, 0.0, 0.1, lo_open=True),
    # Sydney (2026-11-08): a városi útréteg (city_streets) egy kódlépésében megjelenő rész
    # (alapból plan_check.STREET_STEP_MAX); a nagyváros korai évtizedeiben egy 2,4 s-os
    # kódlépésre az utak 5–8%-a esik
    "city_street_step_max": _Limit(0.05, 0.0, 0.1, lo_open=True),
    # TikTok-k4 (#301): bekapcsolja; a nyitás utáni leghosszabb álló kamerás szakasz (s)
    "still_max_s": _Limit(None, 0.0, 60.0, lo_open=True),
    # Székesfehérvár k5 (#479): bekapcsolja (plan_check.check_still_shot); két vágás között a kép
    # legfeljebb ennyi s-ig áll (a nem vágásos filmben a still_max_s ugyanez)
    "still_shot_max_s": _Limit(None, 0.0, 60.0, lo_open=True),
    # Szfv k12 (#527): bekapcsolja (plan_check.check_uniform_motion); egy fejezetben legfeljebb
    # ennyi s-ig egyenletes a képmozgás (a becslés szórása UNIFORM_STD alatt)
    "uniform_motion_max_s": _Limit(None, 0.0, 60.0, lo_open=True),
    # Szfv k12 (#526b): bekapcsolja (plan_check.check_label_max_time); egy címke legfeljebb ennyi
    # s-ig látszik egyfolytában
    "label_max_s": _Limit(None, 0.0, 60.0, lo_open=True),
    # Szfv k12 (#527b): bekapcsolja (plan_check.check_year_stand); az évszám legfeljebb ennyi
    # s-ig áll
    "year_stand_max_s": _Limit(None, 0.0, 60.0, lo_open=True),
    # TikTok-k4 (#298): bekapcsolja (tools/audio_check.py sfx_level_drops); a lehalkított effekt
    # alatti hang legfeljebb ennyi dB-lel a film mediánja alatt
    "sfx_level_drop_max_db": _Limit(None, 0.0, 30.0, lo_open=True),
    # TikTok-k6 (#314): bekapcsolja (plan_check.check_title_year_hold); a HUD éve a fejezetcím
    # alatt (a `flow` fejezeteknél is) és a nyitócím kiúszásakor legfeljebb ennyi évvel tér el
    "title_year_max_drift": _Limit(None, 0.0, 50.0),
    # TikTok-k6 (#312): bekapcsolja (plan_check.check_hook_years); a videó első HOOK_S
    # másodpercében legalább ennyi évet teker vissza
    "hook_min_years": _Limit(None, 0.0, 2000.0, lo_open=True),
    # TikTok-k6 (#313, #318): bekapcsolja (plan_check.check_visible_still); a nézőnek álló kamerás
    # szakasz a film egészén legfeljebb ennyi s
    "visible_still_max_s": _Limit(None, 0.0, 60.0, lo_open=True),
    # TikTok-k6 (#313; Szfv k16, #564, W10 óta alapból 25, a TikTok értéke): plan_check.
    # check_settlement_framing; a tábor a címablakban a kép belső 60%-án, a falu házainak mediánja
    # legalább ennyi px (1080p)
    "settlement_house_min_px": _Limit(25.0, 0.0, 500.0, lo_open=True),
    # TikTok-k6 (#319): bekapcsolja (plan_check.check_focus_growth_in_title); a kiemelt épület
    # kinövésének legalább ennyi része a címablakban
    "focus_grow_in_title_min": _Limit(None, 0.0, 1.0, lo_open=True),
    # k28 (#330): a HUD évszámának legnagyobb sebessége (év/s; plan_check.check_year_speed) – a
    # TikTok az üres mezőn (a római kor után) gyorsabban teker (a tulajdonos kérése)
    "max_years_per_s": _Limit(150.0, 10.0, 2000.0),
    # k28 review (Fowler/Google P2-4): a lazított `max_years_per_s` csak eddig az évig érvényes,
    # utána az alapérték (None: az egész filmre)
    "max_years_per_s_until": _Limit(None, 0.0, 3000.0, lo_open=True),
    # Sydney k3: bekapcsolja (plan_check.check_built_contrast); a nagytotál kockáin a beépült és a
    # beépítetlen szárazföld talajszínének átlagai közt legalább ennyi ΔE (CIE76, Lab)
    "built_contrast_min": _Limit(None, 0.0, 100.0, lo_open=True),
    # Sydney k3 P2-5: bekapcsolja (plan_check.check_built_lightness); a beépült talaj (udvarszín) és
    # a beépítetlen szárazföld minden számottevő színe közt legalább ennyi ΔL* (CIE L*)
    "built_lightness_min": _Limit(None, 0.0, 100.0, lo_open=True),
    # Sydney k3 P3-4: bekapcsolják (plan_check.check_top_third); a közeli képek felső harmadának
    # átlagos vignetta-szorzója legalább ennyi, ill. az elmosása (px, 1920 px-en) legfeljebb ennyi
    "top_third_gain_min": _Limit(None, 0.0, 1.0, lo_open=True),
    "top_coc_max_px": _Limit(None, 0.0, 100.0, lo_open=True),
    # Szfv k17 (#572, #570): a tempóőrök bekapcsolói (plan_check.tempo_checks): egy irányba
    # legalább 15°-os fordulás hossza (s), két új kép köze (s), a tűzesetek száma, két nagytotál
    # köze (s) és a nagytotál legkisebb kameratávolsága (m)
    "slow_turn_max_s": _Limit(None, 0.0, 60.0, lo_open=True),
    "new_image_max_gap_s": _Limit(None, 0.0, 60.0, lo_open=True),
    "fire_chapters_max": _Limit(None, 0.0, 20.0),
    "wide_gap_max_s": _Limit(None, 0.0, 600.0, lo_open=True),
    "wide_min_m": _Limit(2500.0, 0.0, 20000.0, lo_open=True),
}


PACE_MAX = 2.0  # a `camera.pace` legnagyobb értéke (TikTok-k5 #306; camera_plan.pace)


def _check_camera_pace(pace: object) -> None:
    """`camera.pace` (TikTok-k5, #306): szám, 1 ≤ érték ≤ PACE_MAX – csak gyorsít, korlátosan
    (review Fowler P2-2, Google P3-2: a határ egy konstansban)."""
    if not (_number(pace) and 1.0 <= pace <= PACE_MAX):
        raise ConfigError(f"hibás camera.pace: {pace!r} (szám, 1 ≤ érték ≤ {PACE_MAX:g})")


def _check_max_wait(value: object, captions: list | None = None) -> None:
    """`camera.max_wait_s` (TikTok-k7, #324): null vagy {fejezetév: szám}, 0 < érték ≤ MAX_WAIT_S
    (a `_` kezdetű kulcs megjegyzés). TikTok-k7 review: csak évenként (Google P3-1: a szám alak a
    prológusra és a záró kihúzásra is hatott), és az év egy látható fejezeté (Fowler P3-2, Google
    P3-2: a hibás évkulcs csendben hatástalan volt)."""
    if value is None:
        return
    shown = {float(c["year"]) for c in captions or [] if c.get("show", True)}
    shape = (f"{{látható fejezetév: szám}}, 0 < érték ≤ {MAX_WAIT_S:g}; a látható fejezetek: "
             f"{', '.join(f'{y:g}' for y in sorted(shown))}")
    if not isinstance(value, dict):
        raise ConfigError(f"hibás camera.max_wait_s: {value!r} ({shape})")
    for year, v in value.items():
        if str(year).startswith("_"):
            continue
        if not (_number(v) and 0.0 < v <= MAX_WAIT_S and _year_key(year)
                and (captions is None or float(year) in shown)):
            raise ConfigError(f"hibás camera.max_wait_s: {year!r}: {v!r} ({shape})")


def _year_key(key: object) -> bool:
    try:
        float(key)
    except (TypeError, ValueError):
        return False
    return True


MAX_WAIT_S = 11.0  # ennél hosszabb várakozás már nem „kitartás”, hanem álló film


def pc_value(cfg: dict | None, key: str):
    """A `plan_check.<key>` nyers értéke (a hiányzó vagy `null` `plan_check` is None)."""
    return ((cfg or {}).get("plan_check") or {}).get(key)


def pc_entries(cfg: dict | None, key: str) -> list:
    """A `plan_check.<key>` lista (kivételek, szakaszok); a hiányzó és a null üres lista (4. review,
    FR4-6: egy helyen a hatszor ismételt minta)."""
    return list(pc_value(cfg, key) or [])


def pc_limit(cfg: dict | None, key: str) -> float | None:
    """A `plan_check.<key>` határ a konfigból, vagy a PLAN_CHECK_LIMITS alapértéke (a hiányzó
    vagy `null` `plan_check` is alapérték; review F3)."""
    value = pc_value(cfg, key)
    return PLAN_CHECK_LIMITS[key].default if value is None else float(value)


class ConfigError(ValueError):
    pass


def _require(d: dict, key: str, fields: tuple[str, ...], where: str = "") -> None:
    missing = [f for f in fields if f not in d[key]]
    if missing:
        raise ConfigError(f"{where}{key}: hiányzó mező(k): {', '.join(missing)}")


# --- vágások (2026-11-09, decisions/2026-11-09-vagasos-szerkezet.md) ---
# a fejezet `cut` mezője (true, vagy a felülírt mezők) és a `camera.cuts` alapértékei
CUT_DEFAULTS = {"fade_out_s": 0.5, "black_s": 0.2, "fade_in_s": 0.5, "jump_year": False}
MIN_SHOT_S = 4.0  # a vágások közti kép legalább ennyi (`camera.cuts.min_shot_s`; plan_check)
CUT_CAMERA_FIELDS = (*CUT_DEFAULTS, "min_shot_s")
# a vágás két oldalán a felvétel egyszerű megállás: a pályás (`path`), az utcaszintű (`from`) és a
# `hold_until`-os felvétel saját ütemezését a vágás nem tudja kitartani
CUT_SHOT_EXCLUDED = ("path", "from", "hold_until")


def cut_defaults(camera: dict | None) -> dict:
    """A vágások alapértékei: CUT_DEFAULTS a `camera.cuts` felülírásaival."""
    own = (camera or {}).get("cuts") or {}
    return {**CUT_DEFAULTS, **{k: v for k, v in own.items() if k in CUT_DEFAULTS}}


def min_shot_s(camera: dict | None) -> float:
    """A vágások közti kép legkisebb hossza (s)."""
    return float(((camera or {}).get("cuts") or {}).get("min_shot_s", MIN_SHOT_S))


def has_cut(cap: dict) -> bool:
    """Kér-e vágást a konfig fejezete: a `cut` mező megvan, és nem `false` (a `true` és a `{}`
    is alapértékes vágás; Fowler/Google P2-9: egy szabály a konfigban és a
    CutSpec.from_value-ban)."""
    return cap.get("cut") not in (None, False)


def _own_fields(spec: dict) -> dict:
    """A vágás objektumának mezői a `_` kezdetű (megjegyzés) kulcsok nélkül (Codex P3-6)."""
    return {k: v for k, v in spec.items() if not str(k).startswith("_")}


def _normalized_cuts(cfg: dict) -> dict:
    """A fejezetek `cut` mezője teljes alakban (CutSpec mezői, a `camera.cuts` alapértékeivel, a
    megjegyzések nélkül); vágás nélküli konfignál a konfig változatlan (a többi város bitre
    ugyanaz)."""
    tl = cfg["timeline"]
    if not any(has_cut(c) for c in tl.get("captions", [])):
        return cfg
    base = cut_defaults(cfg.get("camera"))
    caps = []
    for c in tl.get("captions", []):
        c = dict(c)
        if has_cut(c):
            c["cut"] = {**base, **(_own_fields(c["cut"]) if isinstance(c["cut"], dict) else {})}
        else:
            c.pop("cut", None)
        caps.append(c)
    return {**cfg, "timeline": {**tl, "captions": caps}}


def _with_cut_jumps(cfg: dict) -> dict:
    """A vágások évugrása (CutSpec.jump_year) a kulcskockákba (timeline.with_cut_jumps)."""
    tl = cfg["timeline"]
    if not any(isinstance(c.get("cut"), dict) and c["cut"].get("jump_year")
               for c in tl.get("captions", [])):
        return cfg
    probe = Timeline.from_dict({**tl, "labels": [], "highlights": [], "effects": []})
    return {**cfg, "timeline": {**tl, "keys": [[f, y] for f, y in with_cut_jumps(probe)]}}


def _check_cut_fields(spec: object, where: str, fields: tuple[str, ...]) -> None:
    """Egy vágás-objektum (`camera.cuts` vagy a fejezet `cut`-ja) mezői: ismertek (a `_` kezdetű
    megjegyzés), pozitív áttűnés, nemnegatív fekete, logikai `jump_year`."""
    if not isinstance(spec, dict):
        raise ConfigError(f"{where}: objektum vagy true legyen")
    spec = _own_fields(spec)
    if bad := set(spec) - set(fields):
        raise ConfigError(f"{where}: ismeretlen mező(k): {', '.join(sorted(bad))}")
    for k in ("fade_out_s", "fade_in_s", "min_shot_s"):
        if k in spec and not (_number(spec[k]) and spec[k] > 0):
            raise ConfigError(f"{where}.{k}: pozitív szám legyen (most {spec[k]!r})")
    if "black_s" in spec and not (_number(spec["black_s"]) and spec["black_s"] >= 0):
        raise ConfigError(f"{where}.black_s: nemnegatív szám legyen")
    if "jump_year" in spec and not isinstance(spec["jump_year"], bool):
        raise ConfigError(f"{where}.jump_year: true vagy false legyen")


def _check_cuts(cfg: dict) -> None:
    """A vágások konfigja: a `camera.cuts` és a fejezetek `cut` mezője ismert mezőkkel, pozitív
    áttűnéssel; az első fejezet előtt nincs vágás; a vágás két oldalán egyszerű légi felvétel
    (CUT_SHOT_EXCLUDED)."""
    if (own := (cfg.get("camera") or {}).get("cuts")) is not None:
        _check_cut_fields(own, "camera.cuts", CUT_CAMERA_FIELDS)
    caps = cfg.get("timeline", {}).get("captions", [])
    order = sorted(range(len(caps)), key=lambda i: caps[i]["year"])
    for pos, i in enumerate(order):
        cap = caps[i]
        if not has_cut(cap):
            continue
        spec = cap["cut"]
        where = f"timeline.captions[{cap['year']}].cut"
        if spec is not True:
            _check_cut_fields(spec, where, tuple(CUT_DEFAULTS))
        if pos == 0:
            raise ConfigError(f"{where}: az első fejezet előtt nincs vágás (a film eleje "
                              "a prológusból vagy kivilágosodással indul)")
        for side in (caps[order[pos - 1]], cap):
            shot = side.get("shot")
            if not isinstance(shot, dict):
                raise ConfigError(f"{where}: a vágás két oldalán saját felvétel (shot) kell "
                                  f"(a {side['year']}-es fejezetnek nincs)")
            if used := [k for k in CUT_SHOT_EXCLUDED if k in shot]:
                raise ConfigError(f"{where}: a vágás mellett a {side['year']}-es felvétel "
                                  f"egyszerű megállás legyen ({', '.join(used)} nélkül)")


def with_resolved_keys(cfg: dict) -> dict:
    """Ha a forgatókönyv `auto_keys`-t ad meg, a kulcskockák a fejezetcímek éveiből
    számolódnak (minden eseménynél lelassul az idő); egyébként a megadott `keys` marad. A
    vágások (`cut`) teljes alakra bővülnek, és ahol kérik, a feketében ugrik az év."""
    cfg = _normalized_cuts(cfg)
    tl = cfg["timeline"]
    if "auto_keys" not in tl:
        return _with_cut_jumps(cfg)
    lo, hi = cfg["year_range"]
    ak = tl["auto_keys"]
    # `start_year`: az idővonal a házak évtartománya előtt kezdődhet (7. kör: római előzmény);
    # a házak éve ettől függetlenül a `year_range`-be szorul
    lo = ak.get("start_year") or lo  # null: a változat (pl. TikTok) nem kéri
    # a `hold_until` éve is kulcs: a kamera útjának pótléka (pad) az utána jövő szakaszra kerül
    holds = _hold_years(tl.get("captions", []))
    # `key_years`: fejezet nélküli kulcsévek – egy hosszú szakasz részei külön időt kapnak
    # (11. kör, kritika-k10 P2-4: a falu hanyatlása 1541–1690 a szakasz végére szorult)
    extra = [float(y) for y in ak.get("key_years", [])]
    skip = _skips(ak, tl.get("captions", []), tl["fps"])
    extra += [a for a, _b in skip]
    keys = auto_keys(lo, hi, [c["year"] for c in tl.get("captions", [])] + holds + extra,
                     ak.get("frames_per_segment"), frames_per_year=ak.get("frames_per_year"),
                     min_frames=_min_frames(ak.get("min_frames", 1)),
                     max_frames=ak.get("max_frames"),
                     dwell=_dwells(tl, hi),
                     rate=[tuple(r) for r in ak["rate"]] if ak.get("rate") else None,
                     # a kamera útjához számolt pótlék (scene.build_scene, camera_plan)
                     pad={float(y): int(f) for y, f in ak.get("_pad", {}).items()},
                     skip=skip,
                     # Szfv k12 (#527b): az évszám legfeljebb ennyi s-ig áll a megállóban
                     stand=round(ak["stand_s"] * tl["fps"]) if ak.get("stand_s") else None,
                     fps=tl["fps"], run_rate=ak.get("run_rate", YEAR_RUN_RATE),
                     stand_years=ak.get("stand_years"),
                     still=_fire_years(tl))
    return _with_cut_jumps({**cfg, "timeline": {**tl, "keys": [[f, y] for f, y in keys]}})


def _check_labels_focus_only(tl: dict) -> None:
    """Szfv k16 (#556, rendező 2026-11-21: „csak akkor jelenjen meg valami épülethez vagy bármihez
    kapcsolódó felirat, ha az a jelenet főszereplője”): a `timeline.labels_focus_only` mellett
    minden címke egy (vagy több) fejezethez kötött (`chapters`, a fejezet éve a captions közt):
    a címke csak a fejezete ablakában áll, évszabályból (from_year/to_year) magában nem
    jelenhet meg. Alapból ki – Sydney változatlan."""
    flag = tl.get("labels_focus_only", False)
    if not isinstance(flag, bool):
        raise ConfigError(f"hibás timeline.labels_focus_only: {flag!r} (true vagy false)")
    if not flag:
        return
    years = {c["year"] for c in tl.get("captions", [])}
    for lb in tl.get("labels", []):
        chapters = lb.get("chapters")
        if not chapters:
            raise ConfigError(f"timeline.labels_focus_only: a(z) {lb.get('text')!r} címke nincs "
                              "fejezethez kötve – adj neki `chapters`-t (annak a fejezetnek az "
                              "évét, amelynek a főszereplője), vagy vedd ki")
        if bad := [y for y in chapters if y not in years]:
            raise ConfigError(f"timeline.labels_focus_only: a(z) {lb.get('text')!r} címke "
                              f"fejezete ({bad}) nincs a captions közt")


def _fire_years(tl: dict) -> set[float]:
    """Szfv k16 (#543): a `timeline.fire_stops_time` mellett a tűzesemények (FIRE_STOP_KINDS) évei
    – a megállásukban az év áll (timeline.auto_keys `still`)."""
    from .timeline import stop_year

    if not tl.get("fire_stops_time"):
        return set()
    return {float(y) for e in tl.get("effects", [])
            if (y := stop_year(e.get("kind"), e.get("year"), e.get("params"))) is not None}


def _check_stand(ak: dict) -> None:
    """`auto_keys.stand_s` (Szfv k12, #527b: a megállás első része, s) és `auto_keys.run_rate`
    (Szfv k13, #532/5: utána az idő év/s-a, csak a stand_s mellett)."""
    stand = ak.get("stand_s")
    if stand is not None and not (_number(stand) and stand > 0):
        raise ConfigError(f"hibás auto_keys.stand_s: {stand!r} (szám > 0, másodperc)")
    run = ak.get("run_rate")
    if run is not None and not (_number(run) and run > 0 and stand is not None):
        raise ConfigError(f"hibás auto_keys.run_rate: {run!r} (szám > 0, év/s; csak a stand_s "
                          "mellett)")
    sy = ak.get("stand_years")
    # a megállás álló évszám marad (timeline.YEAR_DIM_RATE alatt), és a kijelzett szám nem vált
    if sy is not None and not (_number(sy) and stand is not None and 0 < sy < 1
                               and sy / stand < YEAR_DIM_RATE):
        raise ConfigError(f"hibás auto_keys.stand_years: {sy!r} (0 és 1 közti év, csak a stand_s "
                          f"mellett, és a stand_s alatt legfeljebb {YEAR_DIM_RATE:g} év/s)")


def _skips(ak: dict, captions: list[dict], fps: int) -> dict[tuple[float, float], int]:
    """`auto_keys.skip` (Sydney k3 P2-2, timeline.auto_keys): [tól, ig] párok; az `ig` egy
    évugrásos vágású fejezet éve (különben a köztes évek a következő kép elején futnának le), a
    `tól` kisebb nála, és a kettő közt nincs más fejezet. Értéke a pár → az `ig` fejezet vágásának
    átmenete kockában (timeline.cut_lead_frames, k3 review P2-2); a `cut` itt már teljes alakú
    (_normalized_cuts)."""
    out = {}
    years = sorted(c["year"] for c in captions)
    for pair in ak.get("skip", []):
        ok = (isinstance(pair, list) and len(pair) == 2 and all(map(_number, pair))
              and pair[0] < pair[1])
        cap = next((c for c in captions if ok and c["year"] == pair[1]), None)
        cut = (cap or {}).get("cut")
        if not (cap and isinstance(cut, dict) and cut.get("jump_year") is True
                and not any(pair[0] < y < pair[1] for y in years)):
            raise ConfigError(f"hibás timeline.auto_keys.skip: {pair!r} ([tól, ig]: az `ig` "
                              "egy jump_year-es vágású fejezet éve, köztük nincs fejezet)")
        spec = CutSpec.from_value(cut)
        out[(float(pair[0]), float(pair[1]))] = cut_lead_frames(
            spec, float(cap.get("lead_s", 0.0)), cap.get("show", True), fps)
    return out


def _dwells(tl: dict, end_year: int) -> dict[float, int]:
    """Év → megállás (kocka): a fejezetek `dwell_seconds`-e, és (TikTok-k2 review C3, #271) a záró
    cím (`closing_title_s`) idejére a film végéve is megáll – a cím a kész képen áll, az évszám
    nem fut alatta. TikTok-k3 (#289, kritika-tiktok-k2 P3-2: a beúszás első 0,25 s-ában 2025 állt
    alatta): a megállás a cím beúszásával kezdődik – a cím a TITLE_FADE_S második felében úszik be
    (blender_contract.title_alpha), ennyivel hosszabb."""
    fps = tl["fps"]
    out = {c["year"]: round(c["dwell_seconds"] * fps)
           for c in tl.get("captions", []) if c.get("dwell_seconds")}
    if closing := tl.get("closing_title_s"):
        out[end_year] = max(out.get(end_year, 0), round((closing + TITLE_FADE_S / 2) * fps))
    return out


def _hold_years(captions: list[dict]) -> list[float]:
    """A felvételek `hold_until` évei (camera_plan: a kamera eddig marad a felvételen). Az év a
    felvétel éve és a következő fejezet éve közé essen (review k11: különben a kamera egy
    kocka alatt érne át, vagy a pótlék a felvétel előtti szakaszra kerülne)."""
    years = sorted(c["year"] for c in captions)
    out = []
    for c in captions:
        if "hold_until" not in (shot := c.get("shot") or {}):
            continue
        until, later = shot["hold_until"], [y for y in years if y > c["year"]]
        if not c["year"] < until < (later[0] if later else float("inf")):
            raise ConfigError(f"{c['year']}: shot.hold_until ({until}) a fejezet éve és a "
                              f"következő fejezet ({later[0] if later else '–'}) közé essen")
        out.append(until)
    return out


def _min_frames(spec) -> "int | list[tuple[float, int]]":
    """`auto_keys.min_frames`: egész, vagy [[év, kocka], …] (évszakaszonként)."""
    if isinstance(spec, list):
        if not spec or not all(isinstance(p, list) and len(p) == 2 for p in spec):
            raise ConfigError(f"hibás auto_keys.min_frames: {spec!r} ([[év, kocka], …])")
        return [(float(y), int(f)) for y, f in spec]
    return int(spec)


def validate_config(cfg: dict) -> dict:
    missing = [k for k in REQUIRED if k not in cfg]
    if missing:
        raise ConfigError(f"hiányzó kulcs(ok): {', '.join(missing)}")
    if (not isinstance(cfg["name"], str) or not _SAFE_NAME.fullmatch(cfg["name"])
            or cfg["name"] == "raw"):
        raise ConfigError(f"érvénytelen name: {cfg['name']!r} (kisbetű, szám, _ és -)")
    _require(cfg, "bbox", ("south", "west", "north", "east"))
    _require(cfg, "camera", ("start", "end", "target", "lens_mm"))
    for key in ("start", "end", "target"):
        _require(cfg["camera"], key, ("x", "y", "z"), where="camera.")
    bb = cfg["bbox"]
    if not (bb["south"] < bb["north"] and bb["west"] < bb["east"]):
        raise ConfigError(f"a bbox fordított vagy üres: {bb}")
    lo, hi = cfg["year_range"]
    if not lo < hi:
        raise ConfigError(f"a year_range növekvő legyen: {cfg['year_range']}")
    try:
        research_gate.validate(cfg)
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc
    # k17 (#97): a visszatekerés nagytotáljának éve a film évei közt (Fowler k17 #6: az elgépelt
    # év csendben hatástalan volt)
    if (until := cfg.get("camera", {}).get("prologue_wide_until")) is not None \
            and not lo < until < hi:
        raise ConfigError(f"camera.prologue_wide_until ({until}) a year_range ({lo}–{hi}) "
                          "belsejébe essen")
    fires = sorted((e["year"], e["year"] + e.get("years", 0))
                   for e in cfg.get("timeline", {}).get("effects", []) if e.get("kind") == "fire")
    if any(b0 >= a0 and b0 < a1 + 1 for (a0, a1), (b0, _) in zip(fires, fires[1:], strict=False)):
        # timeline.burn_frame tüzenként fordítja vissza az órát (Codex k18 2. kör #1)
        raise ConfigError("timeline.effects: két tűz ideje átfed (legalább 1 év köz kell)")
    _check_prologue_hook(cfg.get("timeline", {}), lo, hi)
    _check_prologue_count_share(cfg.get("timeline", {}))
    _check_cuts(cfg)
    _check_subtitles(cfg)
    _check_camera_pace(cfg.get("camera", {}).get("pace", 1.0))
    _check_max_wait(cfg.get("camera", {}).get("max_wait_s"), cfg["timeline"].get("captions", []))
    if not isinstance(ramp := cfg.get("camera", {}).get("eased_ramp_s", 0.0), (int, float)) \
            or isinstance(ramp, bool) or not 0.0 <= ramp <= 3.0:
        raise ConfigError(f"camera.eased_ramp_s ({ramp!r}) 0 és 3 s közti szám legyen (k2)")
    fill = cfg.get("camera", {}).get("prologue_fill", 0.3)
    if fill is not False and (isinstance(fill, bool) or not isinstance(fill, (int, float))
                              or not 0.0 < fill < 1.0):
        raise ConfigError(f"camera.prologue_fill ({fill!r}) false vagy 0 és 1 közti képarány "
                          "legyen (k16, #560: a nyitó visszatekerés városburkának legkisebb része)")
    if not isinstance(cfg.get("camera", {}).get("prologue_fit", False), bool):
        raise ConfigError("camera.prologue_fit true vagy false legyen (#420)")
    if not 0.0 <= (drift := cfg.get("camera", {}).get("prologue_drift", 0.0)) < 1.0:
        raise ConfigError(f"camera.prologue_drift ({drift}) 0 és 1 közé essen (#112)")
    _check_motion_limits(cfg.get("camera", {}).get("motion_limits", []), cfg.get("camera"),
                         _path_ranges(cfg))
    _check_fast_motion(cfg.get("camera", {}))
    for spec in cfg.get("depicted_years", []):  # #342: betöltéskor, nem csak a prepare-ben
        check_depicted_spec(spec)
    if (uh := cfg.get("urban_height")) is not None:
        _check_urban_height(uh)
    _check_proxy_extras(cfg["proxy_years"])
    if "far_buildings" in cfg:
        _check_far(cfg["far_buildings"])
    if "extra_buildings" in cfg:
        if cfg["extra_buildings"] not in ("microsoft",):
            raise ConfigError(f"hibás extra_buildings: {cfg['extra_buildings']!r} (microsoft)")
        if "far_buildings" in cfg:
            raise ConfigError("az extra_buildings és a far_buildings együtt nem használható")
    if "city_boundary" in cfg:
        _check_city_boundary(cfg["city_boundary"])
    if "ground_colors" in cfg:
        _check_ground_colors(cfg["ground_colors"])
    if "hall_roofs" in cfg:
        _check_hall_roofs(cfg["hall_roofs"])
    if "roof_forms" in cfg:
        _check_roof_forms(cfg["roof_forms"])
    if "rail_lines" in cfg:
        _check_rail_lines(cfg["rail_lines"], lo, hi)
    if "lost_buildings" in cfg:
        _check_lost_buildings(cfg["lost_buildings"])
    if not isinstance(cfg.get("dry_buildings", False), bool):  # Szfv k16 (#554)
        raise ConfigError(f"hibás dry_buildings: {cfg['dry_buildings']!r} (true/false: a ház ne "
                          "álljon az évének vizén vagy mocsarán; scene.apply_wet_years)")
    if cfg.get("land_source", "overpass") not in ("overpass", "overture"):
        raise ConfigError(f"hibás land_source: {cfg['land_source']!r} (overpass | overture)")
    if "audio" in cfg:
        _check_audio(cfg["audio"])
    if "vegetation" in cfg:
        _check_vegetation(cfg["vegetation"])
    if (pc := cfg.get("parcels")) is not None and not (
            isinstance(pc, dict) and all(_number(pc.get(k)) and pc[k] > 0
                                         for k in ("min_area", "max_area", "min_width"))):
        raise ConfigError("a parcels {min_area, max_area, min_width} pozitív számok legyenek")
    if not isinstance(cfg["proxy_years"].get("predecessors", False), bool):
        raise ConfigError("a proxy_years.predecessors true vagy false legyen")
    _check_rate(cfg["timeline"].get("auto_keys", {}))
    _check_stand(cfg["timeline"].get("auto_keys", {}))
    tl = cfg["timeline"]
    if "auto_keys" in tl and tl.get("captions") and not _number(tl.get("caption_seconds")):
        # a kamera a cím végéig áll; cím-időtartam nélkül a cím a következő fejezetig tartana, és
        # az útra nem maradna idő (review k8)
        raise ConfigError("az auto_keys mellett a timeline.caption_seconds kötelező (szám)")
    _check_start_year(cfg)
    _check_settle(cfg)
    _check_plan_check_limits(cfg)
    _check_intro(cfg)
    _check_variant_timeline(tl)
    if (gf := cfg["terrain"].get("ground_filter_m")) is not None and not (
            _number(gf) and gf > 0):
        raise ConfigError(f"hibás terrain.ground_filter_m: {gf!r} (pozitív méter)")
    aa = cfg["terrain"].get("water_aa", 0)  # Sydney k3 P2-6: élsimított vízmaszk (alsorok)
    if not (isinstance(aa, int) and not isinstance(aa, bool) and (aa == 0 or 2 <= aa <= 16)):
        raise ConfigError(f"hibás terrain.water_aa: {aa!r} (0: bináris, 2–16: élsimított)")
    if (sf := cfg["terrain"].get("street_far")) is not None:  # Szfv k12 (#528a)
        keys = {k for k in sf if not k.startswith("_")} if isinstance(sf, dict) else None
        if not (keys == {"near_m", "far_m", "keep"}
                and all(_number(sf[k]) for k in keys)
                and 0 <= sf["near_m"] < sf["far_m"] and 0 <= sf["keep"] <= 1):
            raise ConfigError(f"hibás terrain.street_far: {sf!r} (Szfv k12, #528a: "
                              "{near_m, far_m, keep} – a távoli utak látszása near_m alatt 1, "
                              "far_m fölött keep, 0 ≤ near_m < far_m, 0 ≤ keep ≤ 1)")
    if not isinstance(cfg["terrain"].get("clock_fade_full", False), bool):  # #276, review F13
        raise ConfigError(f"hibás terrain.clock_fade_full: {cfg['terrain']['clock_fade_full']!r} "
                          "(logikai)")
    validate_places(cfg.get("hud_places"), {c["year"] for c in tl.get("captions", [])})
    _check_epilogue((cfg.get("output") or {}).get("epilogue"))
    vig = (cfg.get("output") or {}).get("vignette")  # Sydney k3 P3-4
    if vig is not None and not (isinstance(vig, dict) and set(vig) <= {"spotlight_angle"}
                                and _number(vig.get("spotlight_angle", 0.8))
                                and 0.0 <= vig.get("spotlight_angle", 0.8) <= 1.2):
        raise ConfigError(f"hibás output.vignette: {vig!r} ({{spotlight_angle: 0–1,2 rad}})")
    out_cfg = cfg.get("output") or {}
    if not isinstance(out_cfg.get("rewind_even_years", False), bool):  # Szfv k16 (#547)
        raise ConfigError(f"hibás output.rewind_even_years: {out_cfg['rewind_even_years']!r} "
                          "(true vagy false)")
    if not isinstance(out_cfg.get("rewind_rendered", False), bool):  # Szfv k16 (#547)
        raise ConfigError(f"hibás output.rewind_rendered: {out_cfg['rewind_rendered']!r} "
                          "(true: a záró visszatekerés saját renderelt szakasz, nem a film "
                          "kockáinak visszajátszása)")
    if "rewind_s" in out_cfg and not (_number(out_cfg["rewind_s"]) and out_cfg["rewind_s"] >= 0):
        raise ConfigError(f"hibás output.rewind_s: {out_cfg['rewind_s']!r} (nemnegatív szám, s)")
    if not isinstance((cfg.get("output") or {}).get("caption_band", True), bool):  # Sydney k3 P2-7
        raise ConfigError(f"hibás output.caption_band: {cfg['output']['caption_band']!r} (logikai)")
    far = cfg["camera"].get("far_motion_m", 0.0)  # Szfv k16 (#547): screen_motion.hit `far`
    if not (_number(far) and 0.0 <= far <= 20000.0):
        raise ConfigError(f"hibás camera.far_motion_m: {far!r} (0–20000 m: a képmozgás-becslés "
                          "sugara a legmagasabb felszín alá érés után legalább ennyit halad)")
    if (wide := cfg["camera"].get("wide")) is not None and not (
            isinstance(wide, dict) and all(_number(wide.get(k)) for k in ("lat", "lon"))
            and all(_number(wide.get(k, 1.0)) for k in ("distance", "pitch", "heading"))):
        raise ConfigError(f"hibás camera.wide: {wide!r} (lat, lon, és szám distance/pitch/heading)")
    if wide is not None and "close_hold_s" in wide and not (
            _number(wide["close_hold_s"]) and 0.0 <= wide["close_hold_s"] <= 10.0):
        raise ConfigError(f"hibás camera.wide.close_hold_s: {wide['close_hold_s']!r} "
                          "(0–10 s: a záró fejezet képe az évének kockája után ennyit kitart)")
    cfg = with_resolved_keys(cfg)
    try:
        validate_keys(cfg["proxy_years"]["stops"])
        # a feliratok itt még specifikációk; helyi koordinátát a scene.resolve_labels ad nekik
        Timeline.from_dict({**cfg["timeline"], "labels": [], "highlights": [], "effects": []})
    except (ValueError, KeyError, TypeError) as exc:
        raise ConfigError(f"hibás proxy_years vagy timeline: {exc}") from exc
    if (anc := cfg.get("ancient_road")) is not None:  # k21 (konkurencia-k21 P2-1)
        box = anc.get("box") if isinstance(anc, dict) else None
        if not (isinstance(box, dict) and _number(anc.get("year"))
                and isinstance(anc.get("names"), list) and anc["names"]
                and all(_number(box.get(k)) for k in ("south", "west", "north", "east"))
                and box["south"] < box["north"] and box["west"] < box["east"]):
            raise ConfigError(f"hibás ancient_road: {anc!r} (year, names: [OSM-név, …], "
                              "box: {south, west, north, east})")
        if "until" in anc and not (_number(anc["until"]) and anc["until"] > anc["year"]):
            raise ConfigError(f"hibás ancient_road.until: {anc['until']!r} (év a year után; #410)")
    for net in cfg["timeline"].get("networks", []):
        if not (isinstance(net, dict) and net.get("kind") in ("rail", "light_rail", "major")
                and _number(net.get("year")) and _number(net.get("years")) and net["years"] > 0):
            raise ConfigError(f"hibás network: {net!r} "
                              "(kind: rail/light_rail/major, year, years > 0)")
        if "yard_m" in net and not (_number(net["yard_m"]) and net["yard_m"] > 0
                                    and isinstance(net.get("terminus"), dict)):
            raise ConfigError(f"hibás network.yard_m: {net['yard_m']!r} (> 0, terminus kell: az "
                              "állomás körüli vágányok a hálózat évében nyílnak; #544)")
        if "coaches" in net and not (isinstance(net["coaches"], int)
                                     and not isinstance(net["coaches"], bool)
                                     and 1 <= net["coaches"] <= 12):
            raise ConfigError(f"hibás network.coaches: {net['coaches']!r} (1–12 kocsi; #544)")
        if not isinstance(net.get("station", True), bool):  # Szfv k16 (#544)
            raise ConfigError(f"hibás network.station: {net['station']!r} (true/false: épüljön-e "
                              "állomásépület a pálya végére; false, ha az adatban van)")
    caps = cfg["timeline"].get("captions", [])
    # Szfv k14 (#537): a film záró felvétele a legkésőbbi fejezet
    closing_cap = max(caps, key=lambda c: c.get("year", -1e9) if _number(c.get("year")) else -1e9,
                      default=None)
    for cap in caps:
        _check_desaturate_rest(cap)
        _check_focus_until(cap)
        _check_hold_tail(cap, closing=cap is closing_cap)
        _check_move_after_title(cap)
        _check_drift_split(cap)
        _check_split_push(cap)
        _check_path(cap)
        if "structure" in (cap.get("shot") or {}):
            _check_structure_ref(cap["shot"]["structure"], cfg["timeline"].get("effects", []),
                                 f"{cap.get('year')}: shot")
        if not isinstance((cap.get("shot") or {}).get("subject", ""), str):  # review F9
            raise ConfigError(f"{cap.get('year')}: hibás shot.subject (épülettípus, pl. church)")
        photo = cap.get("photo")
        if photo is not None and not (isinstance(photo, dict) and isinstance(
                photo.get("commons"), str) and photo["commons"].startswith("File:")
                and photo.get("mode", "card") in ("card", "match", "fade")):
            raise ConfigError(f"hibás photo a {cap.get('year')}-es fejezetnél: "
                              "{\"commons\": \"File:…\", \"credit\": …} kell")
    for spec in cfg["timeline"].get("labels", []):
        if "text" not in spec or not ({"osm_name", "osm_id", "structure"} & spec.keys()
                                      or {"lat", "lon"} <= spec.keys()):
            raise ConfigError(f"hibás label: {spec} (text + osm_name, osm_id, structure vagy "
                              "lat/lon kell)")
        if "structure" in spec:
            _check_structure_ref(spec["structure"], cfg["timeline"].get("effects", []),
                                 f"label {spec['text']!r}")
        fact = spec.get("fact", "-")
        if not (isinstance(fact, str) and fact.strip() and len(fact) <= FACT_MAX_CHARS):
            raise ConfigError(f"label {spec['text']!r}: hibás fact: {fact!r} (egy sor, legfeljebb "
                              f"{FACT_MAX_CHARS} karakter)")
        if spec.get("anchor", "station") not in LABEL_ANCHORS:  # Google k24 #19: az elírás
            raise ConfigError(f"ismeretlen label anchor: {spec['anchor']!r} ({spec['text']}; "
                              f"lehet: {', '.join(LABEL_ANCHORS)})")
    for lm in cfg.get("landmarks", []):  # #428: a kéttornyos homlokzat (style.church_towers)
        if "towers" in lm and (isinstance(lm["towers"], bool) or lm["towers"] not in (1, 2)):
            raise ConfigError(f"hibás landmarks.towers: {lm['towers']!r} ({lm.get('osm_id')}; "
                              "1 vagy 2)")
    for spec in cfg["timeline"].get("effects", []):
        if spec.get("kind") not in EFFECT_KINDS:
            raise ConfigError(f"ismeretlen effect kind: {spec.get('kind')} ({spec})")
        if not ({"year", "years", "radius"} <= spec.keys()
                and ("osm_name" in spec or "osm_id" in spec or {"lat", "lon"} <= spec.keys())):
            raise ConfigError(f"hibás effect: {spec} (year, years, radius + hely kell)")
        if spec["kind"] == "fleet":
            _check_fleet(spec)
        if spec["kind"] == "structure":
            _check_structure(spec, cfg["timeline"].get("effects", []))
            _check_blast(spec, cfg["timeline"].get("captions", []))
        if spec["kind"] == "marsh":
            _check_marsh(spec, cfg)
        if spec["kind"] == "army":
            _check_army(spec)
        if spec["kind"] == "settlers":
            _check_settlers(spec)
    for spec in cfg["timeline"].get("highlights", []):
        if not {"osm_name", "title", "subtitle"} <= spec.keys():
            raise ConfigError(f"hibás highlight: {spec} (osm_name, title, subtitle kell)")
    if "dated_water" in cfg:
        _check_dated_water(cfg["dated_water"])
    return cfg


DATED_WATER_KEYS = ("year", "tags", "straight_share", "straight_m", "max_vertices", "ids")


def _check_dated_water(rule) -> None:
    """k9 (#509): a mesterséges tavak szabálya (landuse.is_dated_water): `year` (az építés éve,
    kötelező), `tags` (OSM-kulcs → értékek listája), `straight_share` (0..1), `straight_m` (> 0),
    `max_vertices` (≥ 3 egész), `ids` (OSM út- és reláció-azonosítók); `_`-os kulcs megjegyzés
    (forrás)."""
    if not isinstance(rule, dict) or not _number(rule.get("year")):
        raise ConfigError(f"hibás dated_water: {rule!r} (a `year` kötelező szám)")
    if bad := sorted(k for k in rule if not k.startswith("_") and k not in DATED_WATER_KEYS):
        raise ConfigError(f"ismeretlen dated_water kulcs: {', '.join(bad)} (lehet: "
                          f"{', '.join(DATED_WATER_KEYS)})")
    tags = rule.get("tags", {})
    if not (isinstance(tags, dict) and all(isinstance(v, list) and all(isinstance(x, str)
                                                                         for x in v)
                                           for v in tags.values())):
        raise ConfigError(f"hibás dated_water.tags: {tags!r} (kulcs → értékek listája)")
    if "straight_share" in rule and not (_number(rule["straight_share"])
                                         and 0 < rule["straight_share"] <= 1):
        raise ConfigError(f"hibás dated_water.straight_share: {rule['straight_share']!r}")
    if "straight_m" in rule and not (_number(rule["straight_m"]) and rule["straight_m"] > 0):
        raise ConfigError(f"hibás dated_water.straight_m: {rule['straight_m']!r}")
    ids = rule.get("ids", [])
    if not (isinstance(ids, list) and all(isinstance(i, int) and not isinstance(i, bool)
                                          for i in ids)):
        raise ConfigError(f"hibás dated_water.ids: {ids!r} (OSM-azonosítók listája)")
    mv = rule.get("max_vertices", 3)
    if not (isinstance(mv, int) and not isinstance(mv, bool) and mv >= 3):
        raise ConfigError(f"hibás dated_water.max_vertices: {mv!r} (legalább 3 egész)")


# k3 (#437): war.has_tanks; k4 (#463): war.shaft_width; Szfv k16 (#549): war.head_len,
# siege.troops_of
ARMY_PARAMS = ("tanks", "shaft_scale", "head_scale", "troops", "bearing_deg", "bearing_source",
               "column")
ARMY_BEARING_TOL_DEG = 20.0  # Szfv k16 (#549): a nyíl iránya ennyire térhet el a forrásolttól


def _check_army(spec: dict) -> None:
    """A sereg `params`-a: csak ismert kulcs, a `tanks` logikai érték (war.has_tanks); a tank
    nélküli seregnek nyíl (`from`) kell, különben a kapcsoló hatástalan; a `shaft_scale` a nyíl
    szárának szorzója (war.shaft_width, SHAFT_SCALE_RANGE), szintén csak nyíllal."""
    params = spec.get("params", {})
    if not isinstance(params, dict):
        raise ConfigError(f"hibás army.params: {params!r}")
    if bad := sorted(k for k in params if not k.startswith("_") and k not in ARMY_PARAMS):
        raise ConfigError(f"ismeretlen army.params: {', '.join(bad)} (lehet: "
                          f"{', '.join(ARMY_PARAMS)})")
    if "tanks" in params and not isinstance(params["tanks"], bool):
        raise ConfigError(f"hibás army.params.tanks: {params['tanks']!r} (true vagy false)")
    if params.get("tanks") is False and "from" not in spec:
        raise ConfigError("az army.params.tanks: false csak frontnyíllal (`from`) értelmes")
    if "shaft_scale" in params:  # k4 (#463): a nyíl szárának szélessége (war.shaft_width)
        from .war import SHAFT_SCALE_RANGE

        v, (lo, hi) = params["shaft_scale"], SHAFT_SCALE_RANGE
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
            raise ConfigError(f"hibás army.params.shaft_scale: {v!r} ({lo:g}..{hi:g})")
        if "from" not in spec:
            raise ConfigError("az army.params.shaft_scale csak frontnyíllal (`from`) értelmes")
    if "head_scale" in params:  # Szfv k16 (#549): a nyíl fejének mérete (war.head_len)
        from .war import HEAD_SCALE_RANGE

        v, (lo, hi) = params["head_scale"], HEAD_SCALE_RANGE
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
            raise ConfigError(f"hibás army.params.head_scale: {v!r} ({lo:g}..{hi:g})")
        if "from" not in spec:
            raise ConfigError("az army.params.head_scale csak frontnyíllal (`from`) értelmes")
    _check_bearing(spec, params)
    _check_troops(spec, params)
    _check_column(params)


def _check_bearing(spec: dict, params: dict) -> None:
    """Szfv k16 (#549, rendező: „kutasd meg, h jó irányból mutat-e a nyíl”): a `bearing_deg` (a
    sereg haladási iránya, fok, É = 0, K = 90) és a `bearing_source` (a forrás vagy a becslés
    leírása) együtt adható, csak frontnyíllal; a nyíl (`from` → a cél) legfeljebb
    ARMY_BEARING_TOL_DEG-gal térhet el tőle."""
    if "bearing_deg" not in params and "bearing_source" not in params:
        return
    deg, src = params.get("bearing_deg"), params.get("bearing_source")
    if isinstance(deg, bool) or not isinstance(deg, (int, float)) or not 0 <= deg < 360:
        raise ConfigError(f"hibás army.params.bearing_deg: {deg!r} (0 ≤ fok < 360)")
    if not (isinstance(src, str) and src.strip()):
        raise ConfigError("az army.params.bearing_deg mellé `bearing_source` kell (a forrás)")
    frm = spec.get("from")
    if not isinstance(frm, dict) or "lat" not in spec:
        raise ConfigError("az army.params.bearing_deg csak frontnyíllal (`from`) értelmes")
    dx = (spec["lon"] - frm["lon"]) * math.cos(math.radians(spec["lat"]))
    dy = spec["lat"] - frm["lat"]
    arrow = math.degrees(math.atan2(dx, dy)) % 360
    if abs((arrow - deg + 180) % 360 - 180) > ARMY_BEARING_TOL_DEG:
        raise ConfigError(f"{spec.get('year')}: a frontnyíl iránya {arrow:.0f}°, a forrásolt "
                          f"{deg:g}° (legfeljebb {ARMY_BEARING_TOL_DEG:g}° eltérés) – fordítsd a "
                          "`from` pontot a forrás szerinti irányba")


def _check_troops(spec: dict, params: dict) -> None:
    """Szfv k16 (#549) `army.params.troops`: a kora újkori sereg elemei (siege.TROOP_KINDS), csak
    frontnyíllal; a gyalog- és lovasoszlop a tankok pályáján halad, ezért mellettük `tanks: false`
    kell; a `camp` (lat/lon pontok) a tábor helye, csak a `camp` elemmel."""
    from .siege import COLUMN_KINDS, TROOP_KINDS

    troops = params.get("troops")
    if troops is None:
        if "camp" in spec:
            raise ConfigError("az army.camp csak az army.params.troops `camp` elemével értelmes")
        return
    if not (isinstance(troops, list) and troops and all(t in TROOP_KINDS for t in troops)
            and len(set(troops)) == len(troops)):
        raise ConfigError(f"hibás army.params.troops: {troops!r} (nem üres lista, ismétlés "
                          f"nélkül; lehet: {', '.join(TROOP_KINDS)})")
    if "from" not in spec:
        raise ConfigError("az army.params.troops csak frontnyíllal (`from`) értelmes")
    if any(t in COLUMN_KINDS for t in troops) and params.get("tanks") is not False:
        raise ConfigError("a gyalog- és lovasoszlop (army.params.troops) a tankok helyén halad: "
                          "állítsd be mellé a `tanks: false`-t")
    camp = spec.get("camp")
    if camp is not None and not (
            "camp" in troops and isinstance(camp, list) and camp
            and all(isinstance(p, dict) and _number(p.get("lat")) and _number(p.get("lon"))
                    for p in camp)):
        raise ConfigError(f"hibás army.camp: {camp!r} (lat/lon pontok, a troops `camp` elemével)")


def _check_column(params: dict) -> None:
    """Szfv k17 (#573) `army.params.column`: a vonuló menetoszlop (citylapse.march) – `sections`
    (4–6) és `flag` (#rrggbb), gyalogos vagy lovas `troops`-szal (a nyilat és a `tanks: false`-t
    a _check_troops kéri)."""
    from .march import FLAG_DEFAULT, SECTIONS_DEFAULT, SECTIONS_RANGE
    from .siege import COLUMN_KINDS

    if "column" not in params:
        return
    col, (lo, hi) = params["column"], SECTIONS_RANGE
    if not isinstance(col, dict) or (bad := sorted(set(col) - {"sections", "flag"})):
        raise ConfigError(f"hibás army.params.column: {col!r} (sections, flag)"
                          + (f" – ismeretlen kulcs: {', '.join(bad)}"
                             if isinstance(col, dict) else ""))
    n, flag = col.get("sections", SECTIONS_DEFAULT), col.get("flag", FLAG_DEFAULT)
    if isinstance(n, bool) or not isinstance(n, int) or not lo <= n <= hi:
        raise ConfigError(f"hibás army.params.column.sections: {n!r} ({lo}–{hi}, egész)")
    if not (isinstance(flag, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", flag)):
        raise ConfigError(f"hibás army.params.column.flag: {flag!r} (#rrggbb)")
    if not any(t in COLUMN_KINDS for t in params.get("troops") or ()):
        raise ConfigError("az army.params.column szakaszait a `troops` adja: legyen benne "
                          f"{' vagy '.join(COLUMN_KINDS)}")


BRIDGE_STAGES = ("start", "arch_from", "closed", "deck_until", "done")


def _latlon_line(value: object, min_points: int) -> bool:
    """Legalább `min_points` lat/lon pontból álló lista (Fowler k5 P3-1: a settlers, a
    landfill/palisade és a fleet `line`-ja közös ellenőrzése)."""
    return (isinstance(value, list) and len(value) >= min_points and all(
        isinstance(p, dict) and _number(p.get("lat")) and _number(p.get("lon")) for p in value))


def _check_drift_split(cap: dict) -> None:
    """Szfv k12 (#527): a `shot.drift_split` (0 < érték < 1) a megállás mozgásának az első felére
    jutó része (camera.with_holds `split`); a pályás felvétel mellett nincs (a pálya maga mozog)."""
    shot = cap.get("shot") or {}
    if "drift_split" not in shot:
        return
    v = shot["drift_split"]
    if not (_number(v) and 0 < v < 1) or "path" in shot:
        raise ConfigError(f"{cap.get('year')}: hibás shot.drift_split: {v!r} (0 < érték < 1, "
                          "shot.path nélkül; k12 #527)")


SPLIT_PUSH_RANGE = (0.5, 1.0)  # Szfv k14 (#535): a második fél legfeljebb a felére közelít


def _check_split_push(cap: dict) -> None:
    """Szfv k14 (#535, kritika-szekesfehervar-k13 P2-2): a `shot.split_push` a megállás második
    felének közelítése (camera.with_holds `split_push`: end_rise-szorzó, SPLIT_PUSH_RANGE-ben, 1
    alatt) – csak `drift_split`-tel (a tempóváltás fele)."""
    shot = cap.get("shot") or {}
    if "split_push" not in shot:
        return
    v, (lo, hi) = shot["split_push"], SPLIT_PUSH_RANGE
    if not (_number(v) and lo <= v < hi) or "drift_split" not in shot:
        raise ConfigError(f"{cap.get('year')}: hibás shot.split_push: {v!r} ({lo:g} ≤ érték < "
                          f"{hi:g}, shot.drift_split-tel; k14 #535)")


def _check_move_after_title(cap: dict) -> None:
    """k5 (#479): a `shot.move_after_title` igaz/hamis. Fowler k5 P3-8: mozgás nélkül (`push` 1 és
    `drift` 0: a cím után sincs mit indítani) csendben hatástalan lenne – ezt elutasítja. Az
    utóda nélküli felvételt a feloldott pózsor dönti el (Codex k6 P2: HoldPolicy.check_still)."""
    from .camera_plan import HOLD_DRIFT_DEG, HOLD_PUSH

    shot = cap.get("shot") or {}
    flag = shot.get("move_after_title", False)
    if not isinstance(flag, bool):
        raise ConfigError(f"{cap.get('year')}: a shot.move_after_title igaz/hamis (k5 #479)")
    if not flag:
        return
    if shot.get("push", HOLD_PUSH) == 1 and shot.get("drift", HOLD_DRIFT_DEG) == 0:
        raise ConfigError(f"{cap.get('year')}: a shot.move_after_title mozgás nélkül hatástalan "
                          "(push 1 és drift 0)")
    # Codex k6 P2: az utolsó feliratos felvétel után is jöhet póz (záró nagytotál, emelkedés),
    # ezért a „van-e utána beállítás” a feloldott pózsoron dől el
    # (camera_plan.HoldPolicy.check_still)


def _check_settlers(spec: dict) -> None:
    """k5 (#477): a telepesek saját útja (`line`, legalább 2 lat/lon pont, az érkezés irányából a
    cél felé) – az ősi út (`ancient_road`) helyett, ha a fejezet nem azon érkezik. k6 (#486): a
    `params.march_m` (> 0) a menetoszlop útja az út mentén a fejezetcím alatt, a `params.label`
    a címke neve, amely az érkezésükre mutat (settlers.SETTLERS_PARAMS). k9: a `settle_s` (> 0) a
    megérkezés utáni állás, a `homes` ([legalább, legfeljebb]) a helyükön kinövő házak száma."""
    from .settlers import SETTLERS_PARAMS, SETTLERS_SCALE_MAX

    if "line" in spec and not _latlon_line(spec["line"], 2):
        raise ConfigError(f"a settlers `line`-ja legalább 2 lat/lon pont (az érkezés irányából a "
                          f"cél felé): {spec['line']!r}")
    params = spec.get("params", {})
    if not isinstance(params, dict):
        raise ConfigError(f"hibás settlers.params: {params!r}")
    if bad := sorted(k for k in params if not k.startswith("_") and k not in SETTLERS_PARAMS):
        raise ConfigError(f"ismeretlen settlers.params: {', '.join(bad)} (lehet: "
                          f"{', '.join(SETTLERS_PARAMS)})")
    if "march_m" in params and not (_number(params["march_m"]) and params["march_m"] > 0):
        raise ConfigError(f"hibás settlers.params.march_m: {params['march_m']!r} (pozitív méter)")
    if "label" in params and not (isinstance(params["label"], str) and params["label"].strip()):
        raise ConfigError(f"hibás settlers.params.label: {params['label']!r} (a címke neve)")
    # k9 (Codex k8 P3, settlers.py:46): a megérkezés utáni állás és a házak száma effektenként
    if "settle_s" in params and not (_number(params["settle_s"]) and params["settle_s"] > 0):
        raise ConfigError(f"hibás settlers.params.settle_s: {params['settle_s']!r} "
                          "(pozitív másodperc)")
    if "scale" in params and not (_number(params["scale"])
                                  and 1.0 <= params["scale"] <= SETTLERS_SCALE_MAX):
        raise ConfigError(f"hibás settlers.params.scale: {params['scale']!r} (1 és "
                          f"{SETTLERS_SCALE_MAX:g} közti méretszorzó)")
    if "closing" in params and not isinstance(params["closing"], bool):
        raise ConfigError(f"hibás settlers.params.closing: {params['closing']!r} (true/false)")
    if "campfire" in params and not isinstance(params["campfire"], bool):  # Szfv k14 (#534)
        raise ConfigError(f"hibás settlers.params.campfire: {params['campfire']!r} (true/false)")
    if "smoke" in params and not isinstance(params["smoke"], bool):  # Szfv k16 (#552)
        raise ConfigError(f"hibás settlers.params.smoke: {params['smoke']!r} (true/false)")
    if "homes" in params:
        h = params["homes"]
        if not (isinstance(h, list) and len(h) == 2
                and all(isinstance(v, int) and not isinstance(v, bool) for v in h)
                and 1 <= h[0] <= h[1]):
            raise ConfigError(f"hibás settlers.params.homes: {h!r} ([legalább, legfeljebb] "
                              "egész, 1 ≤ legalább ≤ legfeljebb)")


def _check_structure(spec: dict, effects: list[dict] = ()) -> None:
    """Különleges szerkezet (Sydney k2 #351, citylapse.structures): ismert `shape`; az
    `arch_bridge`-nek `from` vége is kell; a `replaces` OSM-azonosítók listája."""
    from .structures import SHAPES

    if spec.get("shape") not in SHAPES:
        raise ConfigError(f"ismeretlen structure shape: {spec.get('shape')!r} "
                          f"(lehet: {', '.join(SHAPES)})")
    if spec["shape"] in ("arch_bridge", "deck_arch") and not isinstance(spec.get("from"), dict):
        raise ConfigError(f"a(z) {spec['shape']}-nek `from` vége is kell (osm_id vagy lat/lon)")
    if spec["shape"] in ("palisade", "basilica"):
        _check_medieval_structure(spec, effects)
    if spec["shape"] in ("landfill", "palisade"):
        line = spec.get("line")
        if not _latlon_line(line, 3):
            raise ConfigError(f"a(z) {spec['shape']}-nek `line` körvonal kell (legalább 3 lat/lon "
                              "pont): "
                              f"{line!r}")
    reps = spec.get("replaces", [])
    if not (isinstance(reps, list) and all(isinstance(i, int) for i in reps)):
        raise ConfigError(f"hibás structure.replaces: {reps!r} (OSM-azonosítók listája)")
    if not isinstance(spec.get("params", {}), dict):
        raise ConfigError(f"hibás structure.params: {spec.get('params')!r}")
    params = spec.get("params", {})
    stages = [params[k] for k in BRIDGE_STAGES if k in params]
    if spec["shape"] in ("arch_bridge", "deck_arch") and stages:
        # Fowler k2 #15: a híd szakaszai az effekt idejében, sorban (a fék és a plan_check a
        # `year`/`years`-et látja, a Blender a `params`-ot)
        lo, hi = spec.get("year"), (spec.get("year") or 0) + spec.get("years", 0)
        if not all(map(_number, stages)) or stages != sorted(stages) or (
                _number(lo) and not lo <= stages[0] <= stages[-1] <= hi):
            raise ConfigError(f"a(z) {spec['shape']} params ({', '.join(BRIDGE_STAGES)}) "
                              "nőjenek, és "
                              f"a year…year+years ({lo}…{hi}) közé essenek: {params!r}")


def _check_marsh(spec: dict, cfg: dict) -> None:
    """A mocsár (#425, citylapse.marsh): a `level` (tengerszint feletti m) a vízszint fölött, és
    legfeljebb egy `marsh` effekt (a terep-shader egy felső élt kulcsol)."""
    water = cfg.get("terrain", {}).get("water_level")
    level = spec.get("level")
    if not (_number(level) and (not _number(water) or level > water)):
        raise ConfigError(f"a marsh-nak `level` kell (a mocsár felső széle, m), a vízszint "
                          f"({water}) fölött: {level!r}")
    if sum(e.get("kind") == "marsh" for e in cfg["timeline"].get("effects", [])) > 1:
        raise ConfigError("legfeljebb egy marsh effekt lehet")
    # k10 (#514, Codex k9 P2): a tó színezésének többlettávja és előfutása effektenként
    from .marsh import MARSH_LAKE_PARAMS

    params = spec.get("params", {})
    if not isinstance(params, dict):
        raise ConfigError(f"a marsh `params`-a objektum legyen: {params!r}")
    if bad := sorted(k for k in params if not k.startswith("_") and k not in MARSH_LAKE_PARAMS):
        raise ConfigError(f"a marsh ismeretlen paramétere: {bad} (lehet: "
                          f"{', '.join(MARSH_LAKE_PARAMS)})")
    if "lake_reach_m" in params and not (_number(params["lake_reach_m"])
                                         and params["lake_reach_m"] >= 0):
        raise ConfigError(f"hibás marsh.params.lake_reach_m: {params['lake_reach_m']!r} (k11: "
                          "az a tó a mocsáré, amely egészében a sugár + ennyi m-en belül van; "
                          "legalább 0)")
    rings = params.get("lake_rings", [])
    need = {"lat", "lon", "radius", "member"}
    if not isinstance(rings, list) or not all(
            isinstance(r, dict) and need <= set(r)
            and all(_number(r[k]) for k in ("lat", "lon", "radius")) and r["radius"] > 0
            and isinstance(r["member"], bool)
            and not (set(r) - need - {k for k in r if k.startswith("_")})
            for r in rings):
        raise ConfigError(f"hibás marsh.params.lake_rings: {rings!r} (Szfv k12, #529: a tavak "
                          "tagsága körökkel, [{lat, lon, radius, member}], radius > 0 m, member "
                          "igaz/hamis)")
    if "lake_lead_s" in params and not (_number(params["lake_lead_s"])
                                        and params["lake_lead_s"] > 0):
        raise ConfigError(f"hibás marsh.params.lake_lead_s: {params['lake_lead_s']!r} (a tó "
                          "órájának előfutása, s, pozitív)")
    if "lake_blue" in params and not (  # Szfv k16 (#557, Codex k15 event_checks.py:781)
            isinstance(v := params["lake_blue"], list) and len(v) == 2
            and all(_number(x) for x in v) and 0 <= v[0] < v[1] <= 1):
        raise ConfigError(f"hibás marsh.params.lake_blue: {params['lake_blue']!r} ([alsó, felső], "
                          "0 ≤ alsó < felső ≤ 1: a tó órájának a kész képen mért kék sávja)")
    if "lake_open_until" in params and not _number(params["lake_open_until"]):
        raise ConfigError(f"hibás marsh.params.lake_open_until: {params['lake_open_until']!r} "
                          "(Szfv k13: az év, ameddig a tó a saját színén marad)")
    if "lake_screen_s" in params:  # Szfv k14 (#537, Codex k13 P2, event_checks.py:547)
        # Szfv k15 (#541, Codex k14 config.py:885): legalább MARSH_LAKE_SCREEN_MIN_S (a 0,01 s-os
        # sáv egy mintát sem mér); hogy a felülírás indokolt-e – a nyílt tó éve és a mocsár
        # visszatérése közt a közös sáv nem fér el –, azt a plan_check méri a jeleneten
        # („nincs világoskék tó a mocsár előtt”)
        from .marsh import MARSH_LAKE_SCREEN_MIN_S, MARSH_LAKE_SCREEN_S

        v = params["lake_screen_s"]
        if not (_number(v) and MARSH_LAKE_SCREEN_MIN_S <= v <= MARSH_LAKE_SCREEN_S
                and _number(params.get("lake_open_until"))):
            raise ConfigError(f"hibás marsh.params.lake_screen_s: {v!r} (s, "
                              f"{MARSH_LAKE_SCREEN_MIN_S:g} ≤ érték ≤ {MARSH_LAKE_SCREEN_S:g}, "
                              "a közös sávnál rövidebb; csak lake_open_until-lal: a nyílt tó éve "
                              "az ok)")
    if (isl := spec.get("island")) is not None:  # k5 (#478): a sziget körüli gyűrű
        from .marsh import ISLAND_EDGE_M

        # Fowler k5 P3-10: a gyűrű rámpája ISLAND_EDGE_M széles – ennél kisebb sugárnál a teljes
        # többlet sehol sem érvényesülne (formulas.marsh_island_top)
        if not (isinstance(isl, dict)
                and all(_number(isl.get(k)) for k in ("lat", "lon", "radius", "level", "until",
                                                       "years"))
                and isl["radius"] > ISLAND_EDGE_M and isl["years"] > 0
                and isl["level"] > level):
            raise ConfigError(f"a marsh `island`-je: lat, lon, radius > {ISLAND_EDGE_M:g} m (a "
                              f"gyűrű széle), level (a mocsár `level`-je fölött), until, "
                              f"years > 0 kell: {isl!r}")


# Székesfehérvár k2 (#426, #427): a palánkvár és a bazilika paraméterei (citylapse.structures)
PALISADE_PARAMS = {"height", "until", "church_until", "gate", "heading", "church"}
BASILICA_PARAMS = {"heading", "fires", "pipo", "choir", "decline", "ruin", "clear_until",
                   "tower_scale", "blast"}


def _check_medieval_structure(spec: dict, effects: list[dict]) -> None:
    """A `palisade` és a `basilica` paraméterei: ismert kulcsok, növekvő évpárok a kész szerkezet
    után (`until`, `pipo`, …), a bazilika `fires` elemei egy-egy `fire` effekt ablakában (a tető a
    tűz óráján omlik be, structures.key_frame), és időrendben."""
    params = spec.get("params", {})
    allowed = PALISADE_PARAMS if spec["shape"] == "palisade" else BASILICA_PARAMS
    if bad := sorted(k for k in params if not k.startswith("_") and k not in allowed):
        raise ConfigError(f"a(z) {spec['shape']} ismeretlen paramétere: {bad} "
                          f"(lehet: {', '.join(sorted(allowed))})")
    done = (spec.get("year") or 0) + spec.get("years", 0)

    def pair(name: str, value) -> tuple[float, float]:
        if not (isinstance(value, list) and len(value) == 2 and all(map(_number, value))
                and done <= value[0] < value[1]):
            raise ConfigError(f"hibás {spec['shape']}.params.{name}: {value!r} ([tól, ig], "
                              f"növekvő, a kész szerkezet ({done}) után)")
        return value[0], value[1]
    for name in ("until", "church_until", "pipo", "choir", "decline", "ruin"):
        if params.get(name) is not None:
            pair(name, params[name])
    for name in ("height", "heading", "clear_until", "tower_scale"):
        if name in params and not _number(params[name]):
            raise ConfigError(f"hibás {spec['shape']}.params.{name}: {params[name]!r} (szám)")
    if "gate" in params and not (isinstance(params["gate"], int)
                                 and not isinstance(params["gate"], bool)):
        raise ConfigError(f"hibás palisade.params.gate: {params['gate']!r} (a csúcs sorszáma)")
    fires = params.get("fires", [])
    if not isinstance(fires, list):
        raise ConfigError(f"hibás basilica.params.fires: {fires!r} (lista)")
    from .structures import STRUCTURE_MAX_FIRES

    if len(fires) > STRUCTURE_MAX_FIRES:  # a lángok azonosítója (structures.structure_flame_id)
        raise ConfigError(f"a basilica tüzei legfeljebb {STRUCTURE_MAX_FIRES} (most {len(fires)})")
    windows = [(e["year"], e["year"] + e.get("years", 0)) for e in effects
               if e.get("kind") == "fire" and _number(e.get("year"))]
    last = done
    for f in fires:
        if not isinstance(f, dict) or set(f) - {"burn", "rebuild"} or "burn" not in f:
            raise ConfigError(f"hibás basilica.params.fires elem: {f!r} ({{burn, rebuild}})")
        if "blast" in params and f.get("rebuild") is None:
            raise ConfigError("a basilica.params.blast mellett nem lehet újjáépítés nélküli "
                              f"`fires` elem ({f!r}): az is végleges omlás – vedd ki a tüzet")
        b0, b1 = pair("fires.burn", f["burn"])
        if not any(a <= b0 and b1 <= b for a, b in windows):
            raise ConfigError(f"a basilica tüze ({b0}–{b1}) egy `fire` effekt ablakába essen "
                              "(a tető a tűz óráján omlik be)")
        if b0 < last:
            raise ConfigError(f"a basilica tüzei időrendben, egymás után ({b0} < {last})")
        last = b1
        if f.get("rebuild") is not None:
            r0, r1 = pair("fires.rebuild", f["rebuild"])
            if r0 < b1:
                raise ConfigError(f"a basilica újjáépítése ({r0}) a tűz ({b1}) után kezdődjön")
            last = r1
    _check_decline(params)


def _check_blast(spec: dict, captions: list[dict]) -> None:
    """Szfv k17 (#570, citylapse.blast) `basilica.params.blast`: a tűz nélküli robbanás éve – egy
    megálló fejezeté, a szerkezet minden építése után, a romlása előtt, végleges tűz nélkül."""
    params = spec.get("params") or {}
    if "blast" not in params:
        return
    year = params["blast"]
    if spec.get("shape") != "basilica" or not _number(year):
        raise ConfigError(f"hibás {spec.get('shape')}.params.blast: {year!r} (a basilica "
                          "robbanásának éve, szám)")
    need = BLAST_DELAY_S + BLAST_S
    if not any(c.get("year") == year and (c.get("dwell_seconds") or 0) >= need for c in captions):
        raise ConfigError(f"a basilica.params.blast ({year}) évére megálló fejezet kell, legalább "
                          f"{need:g} s-os dwell_seconds-szel (captions): addig tart a látvány")
    built = [spec["year"] + spec["years"], *(f["rebuild"][1] for f in params.get("fires", [])),
             *(params[k][1] for k in ("pipo", "choir", "decline") if params.get(k))]
    if year <= max(built) or (params.get("ruin") and year + COLLAPSE_YEARS > params["ruin"][0]):
        raise ConfigError(f"a basilica.params.blast ({year}) az építések, a decline vége "
                          f"({max(built)}) után és a ruin ({params.get('ruin')}) előtt legyen")


def _check_decline(params: dict) -> None:
    """Székesfehérvár k2 review P3: a bazilika `decline` ablakába (a tető megroggyanása) nem
    eshet tűz, újjáépítés és a romosodás kezdete – a structures._declined az ablakon belüli
    töréspontokat eldobja (a tető ott nem égne le, nem épülne újra)."""
    if not params.get("decline"):
        return
    d0, d1 = params["decline"]
    marks = [("fires.burn", y) for f in params.get("fires", []) for y in f["burn"]]
    marks += [("fires.rebuild", y) for f in params.get("fires", []) for y in f.get("rebuild") or ()]
    if params.get("ruin"):
        marks.append(("ruin", params["ruin"][0]))
    if bad := [f"{name} {y:g}" for name, y in marks if d0 < y < d1]:
        raise ConfigError(f"a basilica.params.decline ({d0:g}–{d1:g}) ablakába esik: "
                          f"{', '.join(bad)} (a tető megroggyanása alatt nem éghet, nem épülhet "
                          "újra; tedd elé vagy utána)")


def _check_fleet(spec: dict) -> None:
    """Az első flotta (Sydney k2 #349, citylapse.fleet): `line` legalább két pont, `legs` növekvő
    évű és `upto`-jú szakaszok (`sail_s` > 0, vagy `jump: true`: a fejezete előtti vágás
    feketéjében; azonos év csak a jump-szakasz után jöhet), `camp` és `anchorage` opcionális
    pontlista."""
    def point(p: object) -> bool:
        return isinstance(p, dict) and _number(p.get("lat")) and _number(p.get("lon"))

    def leg_ok(g: object) -> bool:
        if not (isinstance(g, dict) and isinstance(g.get("upto"), int)
                and _number(g.get("year")) and g.get("jump", False) in (True, False)):
            return False
        if g.get("jump"):
            return not {"sail_s", "lead_s"} & g.keys()
        return (_number(g.get("sail_s")) and g["sail_s"] > 0
                and (g.get("lead_s") is None or (_number(g["lead_s"]) and g["lead_s"] >= 0)))
    line, legs = spec.get("line"), spec.get("legs")
    if not _latlon_line(line, 2):
        raise ConfigError(f"hibás fleet.line: {line!r} (legalább két lat/lon pont)")
    if not (isinstance(legs, list) and legs and all(
            leg_ok(g) and 0 < g["upto"] < len(line) for g in legs)):
        raise ConfigError(f"hibás fleet.legs: {legs!r} (upto: a line pontjának sorszáma, year; "
                          "sail_s > 0, lead_s ≥ 0, vagy jump: true sail_s és lead_s nélkül)")
    ups, years = [g["upto"] for g in legs], [g["year"] for g in legs]
    rising = all(b > a or (b == a and prev.get("jump"))
                 for a, b, prev in zip(years, years[1:], legs, strict=False))
    if ups != sorted(set(ups)) or not rising or years[0] != spec["year"]:
        raise ConfigError(f"a fleet.legs upto-i és évei nőjenek (azonos év csak jump-szakasz "
                          f"után), az első év az effekté ({legs!r})")
    if "camp_year" in spec and not (_number(spec["camp_year"]) and spec["camp_year"] >= years[-1]):
        raise ConfigError(f"hibás fleet.camp_year: {spec['camp_year']!r} (az utolsó szakasz után)")
    for key in ("camp", "anchorage"):
        if not (isinstance(spec.get(key, []), list) and all(map(point, spec.get(key, [])))):
            raise ConfigError(f"hibás fleet.{key}: {spec.get(key)!r} (lat/lon pontok)")
    if "hut_years" in spec:  # Sydney k3 (#353): a tábor kunyhói [-tól, -ig], az effekt vége előtt
        hy = spec["hut_years"]
        if not (isinstance(hy, list) and len(hy) == 2 and all(map(_number, hy))
                and years[-1] <= hy[0] < hy[1] < spec["year"] + spec.get("years", 0)
                and spec.get("camp")):
            raise ConfigError(f"hibás fleet.hut_years: {hy!r} ([-tól, -ig] az utolsó szakasz "
                              "után, az effekt vége előtt; `camp` kell hozzá)")


# shot.hold_tail_s (s): legfeljebb 2 s-mal a cím vége előtt indul (a cím alatti mozgást a plan_check
# „kamera áll a címek alatt” méri). Szfv k13 (#532/3: a 9,5 s-os záró cím alatt −2 s-mal a kihúzás
# 3:51-kor indult, a kép 3:50–3:51 között állt) → −3; Szfv k14 (#537, Codex k13 P2, config.py:996:
# a tágítás minden felvételre szólt, a Sydney korábban elutasított konfigjait is átengedte): a −3 s
# csak a film záró felvételére (az utolsó fejezet; CLOSING_HOLD_TAIL_MIN), a többire −2 marad
HOLD_TAIL_RANGE = (-2.0, 5.0)
CLOSING_HOLD_TAIL_MIN = -3.0


def _check_hold_tail(cap: dict, closing: bool = False) -> None:
    """TikTok-k3 (#295, review Fowler 4) `shot.hold_tail_s`: a cím vége után még ennyit áll a
    kamera (camera_plan.hold_tail_s) – szám a HOLD_TAIL_RANGE-ben; negatív: a cím kiúszása alatt
    indul, de legfeljebb 2 s-mal a vége előtt (a cím alatti mozgást a plan_check méri). A film
    záró felvétele (`closing`: az utolsó fejezet) legfeljebb 3 s-mal (CLOSING_HOLD_TAIL_MIN)."""
    if (value := (cap.get("shot") or {}).get("hold_tail_s")) is None:
        return
    lo, hi = HOLD_TAIL_RANGE
    if closing:
        lo = CLOSING_HOLD_TAIL_MIN
    if not (_number(value) and lo <= value <= hi):
        raise ConfigError(f"{cap.get('year')}: hibás shot.hold_tail_s: {value!r} "
                          f"(szám, {lo:g} és {hi:g} s között)")


PATH_KNOT_FIELDS = ("year", "lat", "lon", "heading", "pitch", "distance")


def _check_path(cap: dict) -> None:
    """k29 (#344) `shot.path`: megállás nélküli pálya (camera.path_track). `knots`: legalább két
    csomópont (év, lat, lon, heading, pitch, distance; `lift` opcionális szám), növekvő évekkel,
    köztük a fejezet éve (a pálya korábban is indulhat), az utolsó a `hold_until` (innen indul
    tovább a kamera); `looks`: nézési ablakok (osm_id, from < until), időrendben, egymást nem
    fedve és nem érintve, a pályán belül."""
    shot = cap.get("shot") or {}
    if (path := shot.get("path")) is None:
        return
    year = cap.get("year")
    knots = path.get("knots") if isinstance(path, dict) else None
    if not (isinstance(knots, list) and len(knots) >= 2 and all(
            isinstance(k, dict) and all(_number(k.get(f)) for f in PATH_KNOT_FIELDS)
            and k["distance"] > 0 and _number(k.get("lift", 0.0)) for k in knots)):
        raise ConfigError(f"{year}: hibás shot.path.knots: legalább két csomópont kell "
                          f"({', '.join(PATH_KNOT_FIELDS)}; distance > 0; lift szám)")
    years = [k["year"] for k in knots]
    # k29: a pálya a fejezet éve előtt is indulhat (az érkezéstől a címig is mozog), de a
    # fejezet éve csomópont
    if years != sorted(set(years)) or year not in years:
        raise ConfigError(f"{year}: a shot.path.knots évei nőjenek, a fejezet éve köztük legyen "
                          f"({years})")
    if {"push", "drift"} & shot.keys():
        raise ConfigError(f"{year}: a shot.path mellett nincs push és drift (a pálya mozog)")
    if shot.get("hold_until") != years[-1]:
        raise ConfigError(f"{year}: a shot.path az utolsó csomópontig ({years[-1]}) tart: a "
                          f"shot.hold_until ennyi legyen (most {shot.get('hold_until')!r})")
    end, first = years[0], True
    for look in path.get("looks", []):
        # két ablak nem érhet össze: köztük a célpont átcsúszik (Codex k29-3: összeérő
        # ablakoknál egy kocka alatt ugrott)
        if not (isinstance(look, dict) and isinstance(look.get("osm_id"), int)
                and _number(look.get("from")) and _number(look.get("until"))
                and (end <= look["from"] if first else end < look["from"])
                and look["from"] < look["until"] <= years[-1]):
            raise ConfigError(f"{year}: hibás shot.path.looks: {look!r} (osm_id, from < until; "
                              "időrendben, egymást nem fedve és nem érintve, a pályán belül)")
        end, first = look["until"], False


# a kiemelés célpontja a `shot`-ban: épület(csoport) vagy szerkezet (Szfv k17, #565)
FOCUS_TARGETS = {"focus_kind", "osm_name", "osm_id", "structure"}
FACT_MAX_CHARS = 40  # a címke ténysora (label.fact) egy rövid sor


def _check_structure_ref(value, effects: list[dict], where: str) -> None:
    """Szfv k17 (#565): a `shot.structure` és a `label.structure` egy szerkezet alakja, amelyből
    pontosan egy van a timeline.effects-ben."""
    n = sum(e.get("kind") == "structure" and e.get("shape") == value for e in effects)
    if not isinstance(value, str) or n != 1:
        raise ConfigError(f"{where}: hibás structure: {value!r} ({n} ilyen alakú szerkezet van a "
                          "timeline.effects-ben, pontosan 1 kell)")


def _check_focus_until(cap: dict) -> None:
    """TikTok-k7 3. review (GR3-1) `shot.focus_until`: a kiemelés (izzás, szürkítés) eddig az
    évig tart (focus.focus_window) – szám, legalább a fejezet éve, és kell kiemelt épület."""
    shot = cap.get("shot") or {}
    if (value := shot.get("focus_until")) is None:
        return
    if not (_number(value) and _number(cap.get("year")) and value >= cap["year"]):
        raise ConfigError(f"{cap.get('year')}: hibás shot.focus_until: {value!r} "
                          "(év, legalább a fejezet éve)")
    if not FOCUS_TARGETS & shot.keys():
        raise ConfigError(f"{cap.get('year')}: a shot.focus_until kiemelt épületet kíván "
                          "(focus_kind, osm_name, osm_id vagy structure)")


def _check_desaturate_rest(cap: dict) -> None:
    """k24 (#251) `shot.desaturate_rest`: a kiemelés idején a kép többi része szürkül
    (citylapse.focus.desaturation_keys) – true/false, vagy 0 < erősség ≤ 1; és kell kiemelt
    épület (`focus_kind`, `osm_name` vagy `osm_id`), különben a kép egésze szürke lenne."""
    shot = cap.get("shot") or {}
    if "desaturate_rest" not in shot:
        return
    value = shot["desaturate_rest"]
    if not (isinstance(value, bool) or (_number(value) and 0 < value <= 1)):
        raise ConfigError(f"{cap.get('year')}: hibás shot.desaturate_rest: {value!r} "
                          "(true/false vagy 0 < erősség ≤ 1)")
    if value and not FOCUS_TARGETS & shot.keys():
        raise ConfigError(f"{cap.get('year')}: a shot.desaturate_rest kiemelt épületet kíván "
                          "(focus_kind, osm_name, osm_id vagy structure)")


def validate_places(spec, chapter_years: set | None = None) -> None:
    """A k21-es (P3-3, #215) `hud_places` (városrész a HUD-on, „HABSBURG-KOR · ÓVÁROS”) nem
    használható: a tulajdonos a k23-ban kivette (decisions/2026-11-02-hud-csak-allamforma: „ez nem
    kell, az államforma maradjon”), és a nyitó-/záróképen és a visszatekerésben sem kér városrészt
    (#96, #107). Szfv k16 (#563): a kulcs ConfigError, hogy ne lehessen visszaírni."""
    if spec is None:
        return
    raise ConfigError("hud_places: a HUD-on az évszám mellett csak az államforma áll "
                      "– töröld a kulcsot; "
                      "a városrész a képből és a filmbeli 3D címkékből (timeline.labels) derül ki")


def terrain_bbox(cfg: dict) -> dict:
    """A domborzat területe: a város bbox-a `terrain.margin_m` méterrel kibővítve, hogy a
    terep a kép széléig (a párába) nyúljon, ne „terepasztal” legyen."""
    return expand_bbox(cfg["bbox"], cfg["terrain"].get("margin_m", 0))


def _number(v) -> bool:
    if not isinstance(v, int | float) or isinstance(v, bool):
        return False
    try:
        return math.isfinite(v)
    except OverflowError:  # 10**309 egész: a float-ba sem fér
        return False


def _check_vegetation(spec) -> None:
    """`vegetation` (k20, #189, #191; citylapse.vegetation): fasűrűségek 0–255 között, arányok
    0..1, pozitív évek és szögek; a `vineyards` [kezdet, vég] párjai növekvők (az irány
    körcikk, átfordulhat északon)."""
    def bad(why: str) -> ConfigError:
        return ConfigError(f"hibás vegetation: {why}")

    def density(v) -> bool:
        return isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 255

    if not isinstance(spec, dict) or not density(spec.get("grove_density")):
        raise bad("a grove_density (a liget fasűrűsége) 0–255 közötti egész legyen")
    if "field_density" in spec and not density(spec["field_density"]):
        raise bad("a field_density 0–255 közötti egész legyen")
    for key in ("garden_share", "estate_share"):
        if key in spec and not (_number(spec[key]) and 0 <= spec[key] <= 1):
            raise bad(f"a {key} 0 és 1 közötti szám legyen")
    for key in ("hill_slope_deg", "stream_grove_m", "regrow_years", "estate_from"):
        if key in spec and not (_number(spec[key]) and spec[key] > 0):
            raise bad(f"a {key} pozitív szám legyen")
    if (v := spec.get("vineyards")) is None:
        return
    if not isinstance(v, dict) or not all(_number(v.get(k)) for k in ("from", "to")) \
            or not v["from"] < v["to"]:
        raise bad("a vineyards from < to évszám legyen")
    for key in ("core_m", "elevation_m", "aspect_deg"):
        pair = v.get(key)
        if not (isinstance(pair, list) and len(pair) == 2 and all(_number(p) for p in pair)
                and (key == "aspect_deg" or pair[0] < pair[1])):
            raise bad(f"a vineyards.{key} [alsó, felső] számpár legyen")
    if "orchard_density" in v and not density(v["orchard_density"]):
        raise bad("a vineyards.orchard_density 0–255 közötti egész legyen")
    for key in ("plant_years", "fade_years", "min_slope_deg"):
        if key in v and not (_number(v[key]) and v[key] >= 0):
            raise bad(f"a vineyards.{key} nemnegatív szám legyen")
    if "share" in v and not (_number(v["share"]) and 0 < v["share"] <= 1):
        raise bad("a vineyards.share 0 és 1 közé essen (0 < share ≤ 1)")


def _check_urban_height(uh) -> None:
    ok = (isinstance(uh, dict) and all(_number(uh.get(k)) for k in ("radius", "full_at",
                                                                     "max_factor"))
          and uh["radius"] > 0 and uh["full_at"] > 0 and uh["max_factor"] >= 1)
    if not ok:
        raise ConfigError("az urban_height {radius > 0, full_at > 0, max_factor ≥ 1} véges "
                          "számokkal legyen")


def _check_rate(ak: dict) -> None:
    """auto_keys.rate: (év, szorzó) párok, szigorúan növekvő évvel, pozitív szorzóval."""
    rate = ak.get("rate")
    if rate is None:
        return
    ok = (isinstance(rate, list) and len(rate) >= 2
          and all(isinstance(r, list) and len(r) == 2 and _number(r[0]) and _number(r[1])
                  and r[1] > 0 for r in rate)
          and all(a[0] < b[0] for a, b in zip(rate, rate[1:], strict=False)))
    if not ok:
        raise ConfigError(f"hibás auto_keys.rate: {rate!r} ([[év, szorzó > 0], …], növekvő év)")


SETTLE_FROM_MIN_S = 5.0  # a betelepülés legfeljebb ennyivel a film előtt kezdődhet (#286)


def _check_settle(cfg: dict) -> None:
    """auto_keys.settle_stock: logikai (scene.settles_initial_stock, TikTok-k1); settle_from_s:
    szám, legalább −SETTLE_FROM_MIN_S (TikTok-k2, #266; negatív: a betelepülés a film előtt
    kezdődik, az első házak a visszatekerés végén állnak, TikTok-k3, #286)."""
    settle = cfg["timeline"].get("auto_keys", {}).get("settle_stock", False)
    if not isinstance(settle, bool):
        raise ConfigError(f"hibás auto_keys.settle_stock: {settle!r} (true vagy false)")
    from_s = cfg["timeline"].get("auto_keys", {}).get("settle_from_s")  # TikTok-k2 (#266)
    if from_s is not None and not (_number(from_s) and from_s >= -SETTLE_FROM_MIN_S):
        raise ConfigError(f"hibás auto_keys.settle_from_s: {from_s!r} (szám, legalább "
                          f"−{SETTLE_FROM_MIN_S:g})")


def _check_prologue_count_share(tl: dict) -> None:
    """`timeline.prologue_count_share` (Székesfehérvár k2, #420/#423): a visszatekerés lépéseinek
    az elemek száma szerinti része (timeline.prologue_curve), 0 és 1 között; alapból
    timeline.PROLOGUE_COUNT_SHARE (0,8)."""
    if (share := tl.get("prologue_count_share")) is None:
        return
    if not (_number(share) and 0.0 <= share <= 1.0):
        raise ConfigError(f"timeline.prologue_count_share ({share!r}) 0 és 1 közötti szám legyen")


def _check_prologue_hook(tl: dict, lo: float, hi: float) -> None:
    """`timeline.prologue_hook` (TikTok-k6, #312): {"seconds": s, "year": év} – 0 < s <
    `prologue_seconds`, az év a film évei közt (a visszatekerés első s másodperce eddig ér)."""
    if (hook := tl.get("prologue_hook")) is None:
        return
    pro = tl.get("prologue_seconds", 0.0)
    start = tl.get("auto_keys", {}).get("start_year", lo)
    if not (isinstance(hook, dict) and _number(hook.get("seconds")) and _number(hook.get("year"))
            and 0.0 < hook["seconds"] < pro and min(lo, start) < hook["year"] < hi):
        raise ConfigError(f"hibás timeline.prologue_hook: {hook!r} (seconds: 0 < s < "
                          f"prologue_seconds ({pro:g}), year: a film évei közt)")


def _check_plan_check_limits(cfg: dict) -> None:
    """A `plan_check` objektum (vagy null), a határai a PLAN_CHECK_LIMITS tartományában: szám,
    nem logikai (TikTok-k1 review #2, re-review #3; review F3/F5: táblavezérelt)."""
    pc = cfg.get("plan_check")
    if pc is None:
        return
    if not isinstance(pc, dict):
        raise ConfigError(f"hibás plan_check: {pc!r} (objektum: known, rest_min_s …)")
    for key, lim in PLAN_CHECK_LIMITS.items():
        if key not in pc:
            continue
        v = pc[key]
        ok = _number(v) and (lim.lo < v if lim.lo_open else lim.lo <= v) \
            and (v < lim.hi if lim.hi_open else v <= lim.hi)
        if not ok:
            raise ConfigError(f"hibás plan_check.{key}: {v!r} (szám, {lim.lo:g} "
                              f"{'<' if lim.lo_open else '≤'} érték "
                              f"{'<' if lim.hi_open else '≤'} {lim.hi:g})")
    if "focus_min_count" in pc and pc["focus_min_count"] != int(pc["focus_min_count"]):
        raise ConfigError(f"hibás plan_check.focus_min_count: {pc['focus_min_count']!r} (egész)")
    _check_church_growth_outside(pc.get("church_growth_outside", []))
    _check_church_close_years(pc.get("church_close_years"))
    _check_church_growth_outside(pc.get("church_close_outside", []), "church_close_outside")
    _check_church_close_off_centre(pc.get("church_close_off_centre", []))
    if both := ({e["id"] for e in pc.get("church_close_outside", [])}
                & {e["id"] for e in pc.get("church_close_off_centre", [])}):
        raise ConfigError(f"plan_check.church_close_off_centre: a(z) {sorted(both)} a "
                          "church_close_outside kivétele is (egy templom egy kivétel)")
    _check_caption_places(pc.get("caption_places", []))
    _check_growth_view(pc.get("growth_view") or [])
    _check_meadow_accepted(pc.get("meadow_accepted"),
                           [c["year"] for c in cfg.get("timeline", {}).get("captions", [])])
    _check_shot_specs(pc.get("shots") or [],
                      [c["year"] for c in cfg.get("timeline", {}).get("captions", [])])
    check_shot_goals(pc.get("shot_goals") or [],
                     [c["year"] for c in cfg.get("timeline", {}).get("captions", [])])
    check_collisions_accepted(pc.get("collisions_accepted"))
    check_limits_accepted(pc.get("limits_accepted"))
    _check_critic_windows(pc.get("critic_windows") or [])
    _check_motion_floor(pc.get("motion_floor") or [])


def _check_motion_floor(items: object) -> None:
    """`plan_check.motion_floor` (Szfv k12, #524, #525; plan_check „a kép nem áll”): filmszakaszok,
    ahol a kép nem állhat – `from_s` < `to_s` (filmmásodperc), `min_est` (a képmozgás-becslés
    alsó határa, YAVG, > 0), `max_still_s` (ennyi egymás utáni másodpercben lehet a becslés a
    határ alatt, ≥ 0) és `source` (miért kell, pl. a kritika)."""
    if not isinstance(items, list):
        raise ConfigError(f"hibás plan_check.motion_floor: {items!r} (lista)")
    for w in items:
        own = _own_fields(w) if isinstance(w, dict) else None
        if (own is None or set(own) - {"from_s", "to_s", "min_est", "max_still_s", "source"}
                or not (_number(own.get("from_s")) and _number(own.get("to_s"))
                        and 0 <= own["from_s"] < own["to_s"])
                or not (_number(own.get("min_est")) and own["min_est"] > 0)
                or not (_number(own.get("max_still_s")) and own["max_still_s"] >= 0)
                or not (isinstance(own.get("source"), str) and own["source"])):
            raise ConfigError(f"hibás plan_check.motion_floor elem: {w!r} (0 ≤ from_s < to_s, "
                              "min_est > 0, max_still_s ≥ 0, source)")


def motion_floor(cfg: dict | None) -> list[dict]:
    """A `plan_check.motion_floor` szakaszai (a `_` kulcsok nélkül)."""
    return [_own_fields(w) for w in pc_entries(cfg, "motion_floor")]


def _check_critic_windows(items: object) -> None:
    """`plan_check.critic_windows` (k8, tools/cloud_critic_frames.py pick): a kritikus-render sűrű
    ablakai, amik a jelenetből nem vezethetők le – `from_s` < `to_s` (filmmásodperc), `name`,
    `step` (pozitív egész kocka, alapból 1) és `source` (miért kell, pl. a kritika)."""
    if not isinstance(items, list):
        raise ConfigError(f"hibás plan_check.critic_windows: {items!r} (lista)")
    for w in items:
        own = _own_fields(w) if isinstance(w, dict) else None
        if (own is None or set(own) - {"from_s", "to_s", "name", "step", "source"}
                or not (_number(own.get("from_s")) and _number(own.get("to_s"))
                        and own["from_s"] < own["to_s"])
                or not (isinstance(own.get("name"), str) and own["name"])
                or not (isinstance(own.get("source"), str) and own["source"])
                or not (isinstance(own.get("step", 1), int) and own.get("step", 1) >= 1)):
            raise ConfigError(f"hibás plan_check.critic_windows elem: {w!r} (from_s < to_s, "
                              "name, source, step: pozitív egész)")


def _check_shot_specs(items: object, chapter_years: list[float]) -> None:
    """`plan_check.shots` (Sydney k3, citylapse.shot_checks): fejezetenként `year` (szám, a
    `chapter_years` egyike – a k3 review P2-6-ig a nem fejezetév mérése csendben kimaradt; a
    lebegőpontos évet, pl. 1962.45, shot_checks.SHOT_YEAR_TOL-ig egyezteti), `theme` és `whole`
    (lista: épület-id – egész vagy szöveg – vagy {"shape": a structures.SHAPES egyike, "year":
    opcionális szám, "material": opcionális szöveg}); más, nem `_`-os kulcs elírás."""
    from .shot_checks import is_chapter_year
    from .structures import SHAPES

    def item_ok(it: object) -> bool:
        if isinstance(it, bool):
            return False
        if isinstance(it, (int, str)):
            return True
        return (isinstance(it, dict) and it.get("shape") in SHAPES
                and set(it) <= {"shape", "year", "material"} and _number(it.get("year", 0))
                and isinstance(it.get("material", ""), str))
    if not isinstance(items, list):
        raise ConfigError(f"hibás plan_check.shots: {items!r} (lista)")
    for spec in items:
        keys = {k for k in (spec if isinstance(spec, dict) else {}) if not str(k).startswith("_")}
        if not (isinstance(spec, dict) and _number(spec.get("year"))
                and keys <= {"year", "theme", "whole"}
                and all(isinstance(spec.get(k, []), list) and all(map(item_ok, spec.get(k, [])))
                        for k in ("theme", "whole"))):
            raise ConfigError(f"hibás plan_check.shots elem: {spec!r} (year; theme, whole: "
                              "épület-id vagy {shape, year})")
        if not is_chapter_year(spec["year"], chapter_years):
            raise ConfigError(f"hibás plan_check.shots elem: a {spec['year']!r} év nem fejezetév "
                              "(a mérés kimaradna; a timeline.captions egyik `year`-e legyen)")


def check_shot_goals(items: object, chapter_years: list[float]) -> None:
    """`plan_check.shot_goals` (#448, citylapse.shot_search): fejezetenként képcél – `year` (a
    `chapter_years` egyike, egy évnek egy cél), `subject` (pontosan egy: `event` – army/fire/flood,
    opcionális `year` –, `landmark` – épület-id – vagy `lat` + `lon`, opcionális `radius` ≥ 0),
    opcionális `meadow_max` (0 < x ≤ 1), `labels` ([{text, box: [x0, y0, x1, y1]}]),
    `search` (a shot_search.DEFAULT_SEARCH kulcsai: tartomány [tól, ig], lépés > 0, darabszám ≥ 1,
    a `borderline` ≥ 0)
    és `checks` (plan_check-névrészek); más, nem `_`-os kulcs elírás."""
    from .shot_checks import is_chapter_year
    from .shot_search import EVENT_KINDS, SEARCH_KEYS

    def bad(e: object, why: str) -> ConfigError:
        return ConfigError(f"hibás plan_check.shot_goals elem: {e!r} ({why})")

    def box_ok(b: object) -> bool:
        return (isinstance(b, list) and len(b) == 4 and all(_number(v) for v in b)
                and 0 <= b[0] < b[2] <= 1 and 0 <= b[1] < b[3] <= 1)
    if not isinstance(items, list):
        raise ConfigError(f"hibás plan_check.shot_goals: {items!r} (lista)")
    seen: list[float] = []
    for e in items:
        keys = {k for k in (e if isinstance(e, dict) else {}) if not str(k).startswith("_")}
        if not (isinstance(e, dict) and _number(e.get("year")) and "subject" in keys
                and keys <= {"year", "subject", "meadow_max", "marsh_min", "labels", "search",
                             "checks"}):
            raise bad(e, "year, subject; opcionálisan meadow_max, marsh_min, labels, search, "
                         "checks")
        if not is_chapter_year(e["year"], chapter_years):
            raise bad(e, f"a {e['year']!r} év nem fejezetév")
        if is_chapter_year(e["year"], seen):
            raise ConfigError(f"plan_check.shot_goals: a {e['year']!r} évnek két képcélja van")
        seen.append(e["year"])
        sub = e["subject"]
        skeys = {k for k in (sub if isinstance(sub, dict) else {}) if not str(k).startswith("_")}
        if not isinstance(sub, dict) or len(skeys & {"event", "landmark", "lat"}) != 1:
            raise bad(e, "subject: pontosan egy – event, landmark vagy lat/lon")
        if "event" in skeys and not (sub["event"] in EVENT_KINDS and skeys <= {"event", "year"}
                                     and _number(sub.get("year", 0))):
            raise bad(e, f"subject.event: {'/'.join(EVENT_KINDS)}, opcionális year")
        if "landmark" in skeys and not (skeys == {"landmark"} and not isinstance(
                sub["landmark"], bool) and isinstance(sub["landmark"], int | str)):
            raise bad(e, "subject.landmark: épület-id")
        if "lat" in skeys and not (skeys <= {"lat", "lon", "radius"} and _number(sub.get("lat"))
                                   and _number(sub.get("lon"))
                                   and _number(sub.get("radius", 0)) and sub.get("radius", 0) >= 0):
            raise bad(e, "subject: lat, lon, opcionális radius ≥ 0")
        if "meadow_max" in keys and not (_number(e["meadow_max"]) and 0 < e["meadow_max"] <= 1):
            raise bad(e, "meadow_max: 0 < x ≤ 1")
        if "marsh_min" in keys and not (_number(e["marsh_min"]) and 0 < e["marsh_min"] < 1):
            raise bad(e, "marsh_min: 0 < x < 1")  # k4 (#459): a mocsár része a képen
        labels = e.get("labels", [])
        if not (isinstance(labels, list) and all(
                isinstance(lb, dict) and isinstance(lb.get("text"), str) and lb["text"]
                and set(lb) <= {"text", "box"} and ("box" not in lb or box_ok(lb["box"]))
                for lb in labels)):
            raise bad(e, "labels: [{text, box: [x0, y0, x1, y1]}]")
        search = e.get("search", {})
        if not (isinstance(search, dict) and set(search) <= SEARCH_KEYS):
            raise bad(e, f"search kulcsai: {', '.join(sorted(SEARCH_KEYS))}")
        for k, v in search.items():
            ok = (isinstance(v, list) and len(v) == 2 and all(_number(x) for x in v)
                  and v[0] <= v[1]) if k in ("distance", "pitch", "heading") else (
                isinstance(v, int) and not isinstance(v, bool)
                and v >= (0 if k == "borderline" else 1)) if k in (
                "finalists", "refine", "borderline") else (_number(v) and v >= 0 and (
                    v > 0 or k in ("offset_m", "max_occluded", "meadow_slack", "margin")))
            if not ok:
                raise bad(e, f"search.{k}: {v!r}")
        if search.get("offset_m", 1) > 0 and search.get("offset_step_m", 1) <= 0:
            raise bad(e, "search.offset_step_m > 0")
        checks = e.get("checks", [])
        if not (isinstance(checks, list) and all(isinstance(c, str) and c for c in checks)):
            raise bad(e, "checks: plan_check-névrészek listája")


def check_collisions_accepted(items: object) -> None:
    """`plan_check.collisions_accepted` (#448, Codex P2-2; a `meadow_accepted` mintájára): a
    szándékos házütközés kivétele – `loser` és `winner` (az esemény azonosítója, ahogy a
    tools/event_collisions.py és a plan_check `házütközés` üzenete írja: „army@1543”,
    „fire@1327”, „lost_buildings”, „emigration”), `max` (egész ≥ 1: legfeljebb ennyi ház) és
    `reason` (nem üres szöveg: ki döntött és miért); más, nem `_`-os kulcs elírás, egy
    eseménypárnak egy kivétele lehet."""
    if items is None:
        return
    if not isinstance(items, list):
        raise ConfigError(f"hibás plan_check.collisions_accepted: {items!r} (lista)")
    seen: set[tuple[str, str]] = set()
    for e in items:
        keys = {k for k in (e if isinstance(e, dict) else {}) if not str(k).startswith("_")}
        if not (isinstance(e, dict) and keys == {"loser", "winner", "max", "reason"}
                and all(isinstance(e[k], str) and e[k].strip() for k in ("loser", "winner",
                                                                       "reason"))
                and isinstance(e["max"], int) and not isinstance(e["max"], bool)
                and e["max"] >= 1 and e["loser"] != e["winner"]):
            raise ConfigError(f"hibás plan_check.collisions_accepted elem: {e!r} (loser, winner: "
                              "eseményazonosító, pl. army@1543; max: egész ≥ 1; reason: nem "
                              "üres szöveg)")
        if (e["loser"], e["winner"]) in seen:
            raise ConfigError(f"plan_check.collisions_accepted: a(z) {e['loser']} ← "
                              f"{e['winner']} párnak két kivétele van")
        seen.add((e["loser"], e["winner"]))


# a plan_check.accepted.ACCEPTED_CHECKS kulcsai (itt, hogy a konfig ne importálja a plan_check-et;
# tests/test_szekesfehervar_k16_contracts.py őrzi az egyezést)
LIMITS_ACCEPTED_CHECKS = ("apparent_jerk", "opening_fill", "pacing", "rewind_cut", "split_turn",
                          "tour_subject")


def check_limits_accepted(items: object) -> None:
    """`plan_check.limits_accepted` (Szfv k16, rendező 2026-11-21: „Igen, mind”): egy ellenőrzés
    lazított határa egy szűk évszakaszon – `check` (LIMITS_ACCEPTED_CHECKS egyike), `from_year`
    ≤ `to_year`, `limit` (szám > 0) és `reason` (nem üres szöveg: ki döntött és miért); más, nem
    `_`-os kulcs elírás, egy ellenőrzés szakaszai nem fedhetik egymást."""
    if items is None:
        return
    if not isinstance(items, list):
        raise ConfigError(f"hibás plan_check.limits_accepted: {items!r} (lista)")
    seen: dict[str, list[tuple[float, float]]] = {}
    for e in items:
        keys = {k for k in (e if isinstance(e, dict) else {}) if not str(k).startswith("_")}
        if not (isinstance(e, dict) and keys == {"check", "from_year", "to_year", "limit",
                                                 "reason"}
                and e["check"] in LIMITS_ACCEPTED_CHECKS
                and _number(e["from_year"]) and _number(e["to_year"])
                and e["from_year"] <= e["to_year"] and _number(e["limit"]) and e["limit"] > 0
                and isinstance(e["reason"], str) and e["reason"].strip()):
            raise ConfigError(f"hibás plan_check.limits_accepted elem: {e!r} (check: "
                              f"{', '.join(LIMITS_ACCEPTED_CHECKS)}; from_year ≤ to_year; "
                              "limit: szám > 0; reason: nem üres szöveg, ki döntött és miért)")
        spans = seen.setdefault(e["check"], [])
        if any(a <= e["to_year"] and e["from_year"] <= b for a, b in spans):
            raise ConfigError(f"plan_check.limits_accepted: a(z) {e['check']} két kivétele "
                              f"átfed ({e['from_year']:g}–{e['to_year']:g})")
        spans.append((e["from_year"], e["to_year"]))


def _check_meadow_accepted(items: object, chapter_years: list[float]) -> None:
    """`plan_check.meadow_accepted` (Székesfehérvár k3, #437, rendező 2026-11-18): fejezetenként
    elfogadott, a MAX_MEADOW-nál nagyobb üresrét-arány – `year` (a `chapter_years`
    egyike), `max` (MAX_MEADOW < max ≤ 1) és `reason` (nem üres szöveg: ki döntött és miért);
    más, nem `_`-os kulcs elírás, egy fejezetnek egy kivétele lehet."""
    from .shot_checks import is_chapter_year

    if items is None:
        return
    if not isinstance(items, list):
        raise ConfigError(f"hibás plan_check.meadow_accepted: {items!r} (lista)")
    seen: list[float] = []
    for e in items:
        keys = {k for k in (e if isinstance(e, dict) else {}) if not str(k).startswith("_")}
        if not (isinstance(e, dict) and keys == {"year", "max", "reason"} and _number(e["year"])
                and _number(e["max"]) and MAX_MEADOW < e["max"] <= 1
                and isinstance(e["reason"], str) and e["reason"].strip()):
            raise ConfigError(f"hibás plan_check.meadow_accepted elem: {e!r} (year; max: "
                              f"{MAX_MEADOW:g} < max ≤ 1; reason: nem üres szöveg)")
        if not is_chapter_year(e["year"], chapter_years):
            raise ConfigError(f"hibás plan_check.meadow_accepted elem: a {e['year']!r} év nem "
                              "fejezetév (a timeline.captions egyik `year`-e legyen)")
        if is_chapter_year(e["year"], seen):
            raise ConfigError(f"plan_check.meadow_accepted: a {e['year']!r} évnek két kivétele van")
        seen.append(e["year"])


def _check_growth_view(items: object) -> None:
    """`plan_check.growth_view` (k26, #325, #326): a kinövő házak képen tartásának szakaszai –
    `from_year` < `to_year`, `min_inside` (0–1], opcionálisan `centre` (logikai: a súlypont a kép
    középső harmadában), `centre_band` ([tól, ig], 0 ≤ tól < ig ≤ 1: a súlypont mindkét tengelyen
    ebben a sávban; TikTok-k7/k26 3. review, FR3-2) és `min_rate` (≥ 0 ház/s: csak az ennél
    gyorsabb növekedésű ablakok). A `centre_accepted` ([{years, centre_box, reason}], csak
    `centre_band` mellett; rendező döntése 2026-11-05, „Mindkettő marad”) egy-egy pillanat
    elfogadott kivétele a sáv alól: az ablak közepének éve a `years`-ben ([tól, ig]), a súlypontja
    a mért érték körüli `centre_box`-ban ([[x, y], [x, y]], 4. review, GR4-2, FR4-meg.).
    A null (a lista, a centre és a min_rate helyén) a hiányzóval egyenértékű, mint a
    plan_check-ben; más, nem `_`-os kulcs elírás, tehát hiba (review Fowler P3-6, Google P3-6)."""
    keys = {"from_year", "to_year", "min_inside", "centre", "min_rate", "centre_band",
            "centre_accepted"}

    def pair(p: object) -> bool:
        return isinstance(p, list) and len(p) == 2 and all(_number(x) for x in p)

    def box(b: object) -> bool:
        return (isinstance(b, list) and len(b) == 2 and all(pair(c) for c in b)
                and all(0 <= b[0][i] < b[1][i] <= 1 for i in range(2)))

    def accepted(a: object) -> bool:  # rendező döntése (2026-11-05): egy-egy pillanat kivétele
        return a is None or (isinstance(a, list) and all(
            isinstance(x, dict) and pair(x.get("years")) and x["years"][0] < x["years"][1]
            and box(x.get("centre_box"))
            and isinstance(x.get("reason"), str) and x["reason"]
            and all(k in ("years", "centre_box", "reason") or k.startswith("_") for k in x)
            for x in a))

    def band(b: object) -> bool:
        return b is None or (isinstance(b, list) and len(b) == 2 and all(_number(x) for x in b)
                             and 0 <= b[0] < b[1] <= 1)

    def ok(e: object) -> bool:
        return (isinstance(e, dict) and _number(e.get("from_year")) and _number(e.get("to_year"))
                and e["from_year"] < e["to_year"]
                and _number(e.get("min_inside")) and 0 < e["min_inside"] <= 1
                and isinstance(e.get("centre") or False, bool)
                and _number(e.get("min_rate") or 0) and (e.get("min_rate") or 0) >= 0
                and band(e.get("centre_band"))
                and accepted(e.get("centre_accepted"))
                and (not e.get("centre_accepted") or e.get("centre_band"))
                and all(k in keys or k.startswith("_") for k in e))
    if not (isinstance(items, list) and all(ok(e) for e in items)):
        raise ConfigError(f"hibás plan_check.growth_view: {items!r} (objektumok: from_year, "
                          "to_year, min_inside (0–1], centre?, centre_band? [tól, ig], min_rate?, "
                          "centre_accepted? [{years, centre_box [[x, y], [x, y]], reason}] (csak "
                          "centre_band mellett); "
                          "más kulcs csak _-sal)")


def _check_caption_places(items: object) -> None:
    """`plan_check.caption_places` (TikTok-k5, #307): a fejezetcímben vagy -alcímben
    megnevezhető helyek – `name` (a szövegben keresett szótő, kisbetűvel is: „Püspökmajor” a
    „PÜSPÖKMAJORI”-ban), `lat`, `lon` (a hely közepe)."""
    def ok(e: object) -> bool:
        return (isinstance(e, dict) and isinstance(e.get("name"), str) and e["name"].strip()
                and _number(e.get("lat")) and _number(e.get("lon")))
    if not (isinstance(items, list) and all(ok(e) for e in items)):
        raise ConfigError(f"hibás plan_check.caption_places: {items!r} (objektumok: name, lat, "
                          "lon)")


def _check_church_growth_outside(items: object, key: str = "church_growth_outside") -> None:
    """`plan_check.church_growth_outside` (TikTok-k4, ⚑ #300/#301; review Google 1, Codex 4,
    Fowler 11): objektumok listája – `id` (a templom stabil, OSM-azonosítója), `name` (olvasható
    név), `years` ([tól, ig]: a kinövés éve ebbe esik) és `reason` (a döntés forrása)."""
    def ok(e: object) -> bool:
        return (isinstance(e, dict) and isinstance(e.get("id"), int)
                and not isinstance(e.get("id"), bool)
                and isinstance(e.get("name"), str) and e["name"]
                and isinstance(e.get("reason"), str) and e["reason"]
                and isinstance(e.get("years"), list) and len(e["years"]) == 2
                and all(_number(y) for y in e["years"]) and e["years"][0] < e["years"][1])
    if not (isinstance(items, list) and all(ok(e) for e in items)):
        raise ConfigError(f"hibás plan_check.{key}: {items!r} (objektumok: id, "
                          "name, years [tól, ig], reason)")


CENTRE_MAX_LIMIT = 0.5  # a kép közepétől ennél messzebb már nem „középen”, hanem a kép szélén


def _check_church_close_off_centre(items: object) -> None:
    """`plan_check.church_close_off_centre` (TikTok-k7/k26 3. review, GR3-2; rendező döntése
    2026-11-05, „Mindkettő marad”): elfogadott kivétel templomonként – a church_close_outside
    mezői (`id`, `name`, `years`, `reason`) és a templom saját `centre_max`-a (0 < érték ≤
    CENTRE_MAX_LIMIT): a kinövése alatt legközelebb ennyire áll a kép közepétől (a 0,2-es
    CHURCH_CENTRE_MAX helyett), közelről."""
    _check_church_growth_outside(items, "church_close_off_centre")
    for e in items:  # type: ignore[union-attr]
        v = e.get("centre_max")
        if not (_number(v) and 0 < v <= CENTRE_MAX_LIMIT):
            raise ConfigError(f"hibás plan_check.church_close_off_centre: {e!r} (centre_max: "
                              f"szám, 0 < érték ≤ {CENTRE_MAX_LIMIT:g})")


def _check_church_close_years(years: object) -> None:
    """`plan_check.church_close_years` (#321, rendező 2026-11-05): null, vagy [tól, ig] – a
    templomszakasz évei; az ebbe eső kész évű, elért templomok középen, közelről nőnek ki
    (plan_check.check_focus_close)."""
    if years is not None and not (isinstance(years, list) and len(years) == 2
                                  and all(_number(y) for y in years) and years[0] < years[1]):
        raise ConfigError(f"hibás plan_check.church_close_years: {years!r} ([tól, ig], tól < ig)")


def church_growth_outside(cfg: dict | None) -> list[dict]:
    """A `plan_check.church_growth_outside` kivételei: a változatban szándékosan a képen kívül
    nőnek ki (TikTok-k4, #300/#301 ⚑: a templomfejezet közelítése a belvárosra; a hosszú filmben
    ugyanezt a tulajdonos 2026-11-01-i döntése mondja ki, ott `plan_check.known`)."""
    return pc_entries(cfg, "church_growth_outside")


def _check_intro(cfg: dict) -> None:
    """output.intro.tagline (TikTok-k2, #266): rövid szöveg, egy sorban elfér."""
    tagline = ((cfg.get("output") or {}).get("intro") or {}).get("tagline")
    if tagline is not None and not (isinstance(tagline, str) and 0 < len(tagline) <= TAGLINE_MAX):
        raise ConfigError(f"hibás output.intro.tagline: {tagline!r} (szöveg, legfeljebb "
                          f"{TAGLINE_MAX} karakter)")
    sub = ((cfg.get("output") or {}).get("intro") or {}).get("card_subtitle")
    if sub is not None and not (isinstance(sub, str) and sub.strip()
                                and not re.search(r"\d{3,4}", sub)):
        # Szfv k16 (#550): a kártya második sora évszámsor nélkül (nincs évszámláló)
        raise ConfigError(f"hibás output.intro.card_subtitle: {sub!r} (nem üres szöveg, "
                          "három-négyjegyű szám nélkül)")
    if tagline is not None and layout(cfg.get("format")).prologue_tagline is None:
        # review F6: a vízszintes elrendezésben a horogsor csendben hatástalan volna
        raise ConfigError(f"output.intro.tagline: a(z) {cfg.get('format', 'horizontal')} "
                          "elrendezésben nincs helye (Layout.prologue_tagline)")


def film_subtitles(cfg: dict) -> bool:
    """Van-e alcím a filmen (review Fowler P3-4: egy forrás). Az alapértéket az elrendezés adja
    (Layout.subtitles: a vízszintes képen van, a függőlegesen nincs hely), a konfig
    `timeline.subtitles` false-a csak kikapcsolhatja (a 9. kör „csak 1 sornyi title”-ja)."""
    return (layout(cfg.get("format")).subtitles
            and cfg["timeline"].get("subtitles", True) is not False)


def _check_subtitles(cfg: dict) -> None:
    """`timeline.subtitles`: logikai; true csak alcímes elrendezésben (Layout.subtitles) – a
    függőleges kép címsávjában nincs alcímnek hely, a true ott csendben hatástalan volna."""
    v = cfg["timeline"].get("subtitles")
    if v is not None and not isinstance(v, bool):
        raise ConfigError(f"hibás timeline.subtitles: {v!r} (logikai)")
    if v and not layout(cfg.get("format")).subtitles:
        raise ConfigError(f"timeline.subtitles: a(z) {cfg.get('format', 'horizontal')} "
                          "elrendezésben nincs alcím (Layout.subtitles), csak false lehet")


def _check_variant_timeline(tl: dict) -> None:
    """A változatok idővonal-kapcsolói (TikTok-k2): closing_title_s 0–5 s (#271), population_from
    egész év (#278), caption_band_slide_s 0–1 s (k28, #331)."""
    if "closing_title_s" in tl and not (
            _number(tl["closing_title_s"]) and 0 <= tl["closing_title_s"] <= 5):
        raise ConfigError(f"hibás timeline.closing_title_s: {tl['closing_title_s']!r} "
                          "(szám, 0 ≤ érték ≤ 5)")
    if "caption_band_slide_s" in tl and not (  # k28 (#331)
            _number(tl["caption_band_slide_s"]) and 0 < tl["caption_band_slide_s"] <= 1):
        raise ConfigError(f"hibás timeline.caption_band_slide_s: {tl['caption_band_slide_s']!r} "
                          "(szám, 0 < érték ≤ 1 s)")
    if "caption_band_slide_s" in tl and not _number(tl.get("caption_seconds")):  # review P3-6
        raise ConfigError("a timeline.caption_band_slide_s csak timeline.caption_seconds mellett "
                          "hat (időzített fejezetcím)")
    if "prologue_hold_s" in tl and not (  # Szfv k13 (#532/4)
            _number(tl["prologue_hold_s"]) and 0 <= tl["prologue_hold_s"] <= 3):
        raise ConfigError(f"hibás timeline.prologue_hold_s: {tl['prologue_hold_s']!r} "
                          "(szám, 0 ≤ érték ≤ 3 s)")
    if not isinstance(tl.get("fire_stops_time", False), bool):  # Szfv k16 (#543)
        raise ConfigError(f"hibás timeline.fire_stops_time: {tl['fire_stops_time']!r} "
                          "(true vagy false)")
    if tl.get("fire_stops_time"):
        dwelt = {c["year"] for c in tl.get("captions", []) if c.get("dwell_seconds")}
        from .timeline import stop_year
        for e in tl.get("effects", []):
            year = stop_year(e.get("kind"), e.get("year"), e.get("params"))
            if year is not None and year not in dwelt:
                raise ConfigError(f"timeline.fire_stops_time: a {year}-es {e['kind']} "
                                  "effekthez nincs megálló fejezet (dwell_seconds) – a tűz a "
                                  "megállásban ég ki, adj ugyanarra az évre fejezetet")
    _check_labels_focus_only(tl)
    if not isinstance(tl.get("label_edge_fade", False), bool):  # Szfv k16 (#559)
        raise ConfigError(f"hibás timeline.label_edge_fade: {tl['label_edge_fade']!r} "
                          "(true vagy false)")
    if tl.get("year_stop_mark", "dim") not in ("dim", "underline"):  # Szfv k12 (#526a)
        raise ConfigError(f"hibás timeline.year_stop_mark: {tl['year_stop_mark']!r} "
                          "(dim vagy underline)")
    if "population_from" in tl and not (
            isinstance(tl["population_from"], int) and not isinstance(tl["population_from"], bool)):
        raise ConfigError(f"hibás timeline.population_from: {tl['population_from']!r} (egész év)")


def _check_start_year(cfg: dict) -> None:
    """auto_keys.start_year: egész év a year_range eleje előtt (az idővonal korábbi kezdete)."""
    start = cfg["timeline"].get("auto_keys", {}).get("start_year")
    if start is not None and not (isinstance(start, int) and 0 < start < cfg["year_range"][0]):
        raise ConfigError(f"hibás auto_keys.start_year: {start!r} (pozitív egész, a "
                          f"year_range eleje ({cfg['year_range'][0]}) előtt)")


def _check_epilogue(spec) -> None:
    """output.epilogue.rebuild_eras: [év, az újraépülés idejének addig eltelt része] párok, az év
    és az arány is szigorúan nő, 0 < arány < 1 (Fowler k20 review-3 #6: az elgépelt korszak a
    görbében csendben visszafelé futott volna)."""
    eras = (spec or {}).get("rebuild_eras") if isinstance(spec, dict) else None
    if eras is None:
        return
    ok = (isinstance(eras, list) and eras
          and all(isinstance(e, list) and len(e) == 2 and _number(e[0]) and _number(e[1])
                  and 0 < e[1] < 1 for e in eras)
          and all(a[0] < b[0] and a[1] < b[1] for a, b in zip(eras, eras[1:], strict=False)))
    if not ok:
        raise ConfigError(f"hibás output.epilogue.rebuild_eras: {eras!r} ([[év, arány], …], az év "
                          "és az arány szigorúan nő, 0 < arány < 1)")


_SAFE_FILE = re.compile(r"^[A-Za-z0-9_.-]+$")


def _metres(a: dict, b: dict) -> float:
    """Két lat/lon pont távolsága méterben (síkközelítés; zónák átfedéséhez elég)."""
    k = 111_320.0
    dx = (b["lon"] - a["lon"]) * k * math.cos(math.radians((a["lat"] + b["lat"]) / 2))
    return math.hypot(dx, (b["lat"] - a["lat"]) * k)


FLOW_MAX = 3.0  # a `motion_limits` `flow` szorzójának határa (Fowler k29 P3-10: felső határ
# nélkül egy nagy érték kikapcsolta a check_screen_flow-t)


def _path_ranges(cfg: dict) -> list[tuple[float, float]]:
    """A `shot.path`-os felvételek (első, utolsó csomópont éve) – a `path: true` mozgásszakasz
    ezek közé eshet (k29)."""
    out = []
    for cap in (cfg.get("timeline") or {}).get("captions", []):
        knots = ((cap or {}).get("shot") or {}).get("path", {}).get("knots") or []
        if knots and all(isinstance(k, dict) and _number(k.get("year")) for k in knots):
            out.append((knots[0]["year"], knots[-1]["year"]))
    return out


FAST_FLOW_MAX = 3.0  # a gyors utak képtérbeli szorzójának felső határa
MEASURED_SCALE_MAX = 2.0  # a mért valódi/becsült arány felső határa (elírás ellen)


def _check_fast_motion(camera: dict) -> None:
    """`camera.fast_motion` (Sydney k2, #350): {target ≤ limit < final}, a `final` legfeljebb a
    változat plafonja (`camera.final_motion_ceil`, alapból FINAL_MOTION_CEIL), a `limit` a
    render előtti határ (MAX_MOTION_EST) fölött – különben nincs értelme."""
    from .camera_plan import MAX_MOTION_EST, final_motion_ceil

    dive = camera.get("dive_ratio")
    if dive is not None and not (_number(dive) and dive > 1):
        raise ConfigError(f"hibás camera.dive_ratio: {dive!r} (szám, 1 fölött)")
    spec = camera.get("fast_motion")
    if spec is None:
        return
    ok = isinstance(spec, dict) and all(_number(spec.get(k)) for k in ("target", "limit", "final"))
    if not (ok and 0 < spec["target"] <= spec["limit"] < spec["final"]
            <= final_motion_ceil(camera) and spec["limit"] > MAX_MOTION_EST):
        raise ConfigError(f"hibás camera.fast_motion: {spec!r} (0 < target ≤ limit < final ≤ "
                          f"{final_motion_ceil(camera):g}, limit > {MAX_MOTION_EST:g})")
    flow = spec.get("flow", 1.0)
    if not (_number(flow) and 1.0 <= flow <= FAST_FLOW_MAX):
        raise ConfigError(f"hibás camera.fast_motion.flow: {flow!r} (1 és {FAST_FLOW_MAX:g} közt)")
    measured = spec.get("measured", {})
    if not (isinstance(measured, dict) and all(
            isinstance(k, str) and _number(v) and 0 < v <= MEASURED_SCALE_MAX
            for k, v in measured.items() if not k.startswith("_"))):
        raise ConfigError(f"hibás camera.fast_motion.measured: {measured!r} (fejezetév → "
                          f"arány, 0 < arány ≤ {MEASURED_SCALE_MAX:g})")


def _check_motion_limits(specs: list, camera: dict | None = None,
                         paths: list[tuple[float, float]] = ()) -> None:
    """`camera.motion_limits` (k20, #164): {from_year ≤ to_year, 0 < limit < a kész fájl
    határa}, a szakaszok nem fedhetik át egymást (Fowler k20 #13: átfedésnél csendben az
    első nyert). k23 (#232): a kész fájl határa a szakasz `final`-ja (alapból
    FINAL_MOTION_MAX, legfeljebb a változat plafonja: `camera.final_motion_ceil`, alapból
    FINAL_MOTION_CEIL, legfeljebb FINAL_MOTION_CEIL_MAX; TikTok-k7 review, Fowler P2-7). k29: a
    `path: true` szakasz `final`-ja legfeljebb PATH_FINAL_MOTION_MAX, ha egy `shot.path`
    (`paths`: első és utolsó csomópont éve) lefedi."""
    from .camera_plan import (
        FINAL_MOTION_CEIL,
        FINAL_MOTION_CEIL_MAX,
        FINAL_MOTION_MAX,
        PATH_FINAL_MOTION_MAX,
        final_motion_ceil,
    )

    raw = (camera or {}).get("final_motion_ceil", FINAL_MOTION_CEIL)
    if not (_number(raw) and FINAL_MOTION_MAX <= raw <= FINAL_MOTION_CEIL_MAX):
        raise ConfigError(f"hibás camera.final_motion_ceil: {raw!r} (szám, {FINAL_MOTION_MAX:g} "
                          f"és {FINAL_MOTION_CEIL_MAX:g} között; a tulajdonos döntése)")
    for spec in specs:
        final = spec.get("final", FINAL_MOTION_MAX) if isinstance(spec, dict) else None
        ceil = final_motion_ceil(camera)
        if isinstance(spec, dict) and spec.get("path") is not None:
            covered = _number(spec.get("from_year")) and _number(spec.get("to_year")) and any(
                a <= spec["from_year"] and spec["to_year"] <= b for a, b in paths)
            if spec["path"] is not True or not covered:
                raise ConfigError(f"hibás camera.motion_limits: {spec!r} (path: true csak egy "
                                  f"shot.path csomópontjai között; pályák: {paths})")
            ceil = PATH_FINAL_MOTION_MAX
        if not (isinstance(spec, dict) and all(_number(spec.get(k))
                                               for k in ("from_year", "to_year", "limit"))
                and _number(final) and final <= ceil
                and spec["from_year"] <= spec["to_year"]
                and 0 < spec["limit"] < final
                and _number(spec.get("target", 1.0))
                and 0 < spec.get("target", spec["limit"]) <= spec["limit"]
                and _number(spec.get("flow", 1.0)) and 1 <= spec.get("flow", 1.0) <= FLOW_MAX):
            raise ConfigError(f"hibás camera.motion_limits: {spec!r} (from_year ≤ to_year, "
                              f"0 < limit < final: a kész fájl határa, alapból "
                              f"{FINAL_MOTION_MAX:g}, legfeljebb {ceil:g} – "
                              "camera.final_motion_ceil, a pályás szakaszon "
                              f"{PATH_FINAL_MOTION_MAX:g}; 0 < target ≤ limit; flow ≥ 1: a "
                              f"képtérbeli mozgás határának szorzója, legfeljebb {FLOW_MAX:g}, "
                              "k29)")
    spans = sorted((s["from_year"], s["to_year"]) for s in specs)
    if any(b0 <= a1 for (_a0, a1), (b0, _b1) in zip(spans, spans[1:], strict=False)):
        raise ConfigError("camera.motion_limits: két szakasz átfed")


MAX_DEPICTED_SHIFT = 2.0  # az ábrázolt év legfeljebb ennyivel tér el a forrásolttól …
# … kivéve, ha a bejegyzés saját `max_shift`-et ad `_note…` indoklással, legfeljebb
# MAX_DEPICTED_SHIFT_HARD-ig (k18, #131: a Belgrád-székesegyház 1756–1764 között épült, az OSM
# 1766-ot ír; Fowler k18 2. kör #2: a korlát ne engedélyezhesse önmagát)
MAX_DEPICTED_SHIFT_HARD = 8.0
DEPICTED_FIELDS = ("shift", "grow_years", "max_shift")


def check_depicted_spec(spec: dict) -> dict:
    """Egy `depicted_years` bejegyzés (scene.apply_depicted_years): ismert mezők, a `shift`
    legfeljebb MAX_DEPICTED_SHIFT, vagy a saját `max_shift`-ig (`_note…` indoklással, legfeljebb
    MAX_DEPICTED_SHIFT_HARD). #342 (k28 review P3-10): a betöltés is ellenőrzi, nem csak a
    prepare – a változat `depicted_overrides`-ával együtt. A `max_shift` 0 és a kemény határ
    közötti, a `grow_years` véges pozitív (Fowler k29 2. kör P3-4). Visszaadja a mezőket (az
    azonosító és a `_` kezdetű jegyzetek nélkül)."""
    osm = spec.get("osm_id")
    fields = {k: v for k, v in spec.items() if not k.startswith("_") and k != "osm_id"}
    if bad := set(fields) - set(DEPICTED_FIELDS):
        raise ConfigError(f"depicted_years {osm}: ismeretlen mező {sorted(bad)}")
    limit = fields.get("max_shift", MAX_DEPICTED_SHIFT)
    if "max_shift" in fields and (not _number(limit) or not 0 <= limit <= MAX_DEPICTED_SHIFT_HARD
                                  or not any(k.startswith("_note") for k in spec)):
        raise ConfigError(f"depicted_years {osm}: a max_shift legfeljebb "
                          f"{MAX_DEPICTED_SHIFT_HARD:g}, és _note… indoklás kell mellé")
    if not _number(shift := fields.get("shift", 0.0)) or abs(shift) > limit:
        raise ConfigError(f"depicted_years {osm}: a shift legfeljebb ±{limit:g} év")
    if "grow_years" in fields and not _positive_finite(fields["grow_years"]):
        raise ConfigError(f"depicted_years {osm}: hibás grow_years: {fields['grow_years']!r} "
                          "(véges pozitív szám)")
    return fields


def _positive_finite(value: object) -> bool:
    """Véges pozitív szám (a `grow_years` közös szabálya)."""
    return _number(value) and math.isfinite(value) and value > 0


def _check_audio(audio) -> None:
    """A hangsáv szakasza: fájlnevek, URL-ek, évek, időtartamok (docs/hang-zene.md)."""
    def bad(why):
        raise ConfigError(f"hibás audio: {why}")
    if not isinstance(audio, dict):
        bad("objektum kell")
    if not _number(audio.get("crossfade_s", 3.0)) or audio.get("crossfade_s", 3.0) < 0:
        bad("crossfade_s ≥ 0 legyen")
    if not isinstance(audio.get("loop", False), bool):  # TikTok-k2 (#268): körbefutó sáv
        bad(f"loop: {audio['loop']!r} (true vagy false)")
    items = [*audio.get("music", []), *audio.get("sfx", []),
             *([audio["ambience"]] if audio.get("ambience") else [])]
    for it in items:
        if not (isinstance(it, dict) and isinstance(it.get("file"), str)
                and _SAFE_FILE.match(it["file"]) and isinstance(it.get("url"), str)):
            bad(f"{it!r}: file (csak betű, szám, ._-) és url kell")
    music = audio.get("music", [])
    for m in music:
        if "fade_out_s" in m and not (_number(m["fade_out_s"]) and m["fade_out_s"] >= 0):
            bad(f"{m.get('file')}: fade_out_s ≥ 0 szám legyen")
        if "fit_end_s" in m and not (_number(m["fit_end_s"])
                                     and m["fit_end_s"] > m.get("skip_s", 0.0)):
            bad(f"{m.get('file')}: fit_end_s (a darab vége a fájlban) a skip_s utáni szám legyen")
    bounds = [m.get("until_year") for m in music[:-1]]
    if not all(_number(b) for b in bounds) or bounds != sorted(bounds):
        bad("a zenesávok until_year-je (az utolsó kivételével) növekvő évszám legyen")
    # k24 (#257, kritika-k23 P3-8): halkítani is lehet (a crescendo a vége felé erősít)
    if not _number(audio.get("epilogue_gain_db", 0.0)) or not -6 <= audio.get(
            "epilogue_gain_db", 0.0) <= 6:
        bad("epilogue_gain_db −6 és 6 dB közötti szám legyen")
    for s in audio.get("sfx", []):  # TikTok-k3 (#287): a zene lehalkítása effektenként
        if "duck_lead_s" in s and not (_number(s["duck_lead_s"]) and 0 <= s["duck_lead_s"] <= 5):
            bad(f"{s.get('file')}: duck_lead_s 0 és 5 s közötti szám legyen")
        if "lead_s" in s and not (_number(s["lead_s"]) and 0 <= s["lead_s"] <= 3):  # k29
            bad(f"{s.get('file')}: lead_s 0 és 3 s közötti szám legyen")
        if "duck_db" in s and not (_number(s["duck_db"]) and -24 <= s["duck_db"] <= 0):
            bad(f"{s.get('file')}: duck_db −24 és 0 dB közötti szám legyen")
    for s in audio.get("sfx", []):
        if s.get("at", "year") not in ("year", "grow_end", "arrival"):
            bad(f"{s.get('file')}: at csak \"year\", \"grow_end\" vagy \"arrival\" lehet")
        for key in ("fade_in_s", "fade_out_s"):  # Codex k5: negatív/hibás érték az ffmpegig jutna
            if key in s and not (_number(s[key]) and s[key] >= 0):
                bad(f"{s.get('file')}: {key} ≥ 0 szám legyen")
        if not _number(s.get("year")) or ("duration_s" in s and not (
                _number(s["duration_s"]) and s["duration_s"] > 0)):
            bad(f"{s.get('file')}: year és pozitív duration_s kell")


def _check_proxy_extras(py: dict) -> None:
    """A proxy_years opcionális mezői (arXiv-alapú finomítások, docs/arxiv-kutatas.md)."""
    rules = {"cluster_m": lambda v: v > 0, "cluster_weight": lambda v: 0 <= v <= 1,
             "road_pull": lambda v: 0 <= v < 1, "road_reach_m": lambda v: v > 0,
             "settle_noise_m": lambda v: 0 <= v <= 1000}  # k28, #337
    for key, ok in rules.items():
        if key in py and not (_number(py[key]) and ok(py[key])):
            raise ConfigError(f"hibás proxy_years.{key}: {py[key]!r}")
    for z in [*py.get("not_before", []), *py.get("not_after", [])]:
        if not (isinstance(z, dict) and all(_number(z.get(k)) for k in ("lat", "lon", "radius_m",
                                                                         "year"))
                and z["radius_m"] > 0):
            raise ConfigError(f"hibás proxy_years zóna: {z!r} (lat, lon, radius_m > 0, year)")
        if ("most_from" in z and not _number(z["most_from"])) or \
                ("share" in z and not (_number(z["share"]) and 0 < z["share"] <= 1)) or \
                ("share" in z and "most_from" not in z) or \
                ("spread" in z and not (_number(z["spread"]) and z["spread"] >= 0)):
            raise ConfigError(f"hibás proxy_years zóna: {z!r} "
                              "(most_from: év, 0 < share ≤ 1, spread ≥ 0)")
    for z in py.get("not_after", []):
        if "most_from" in z or "share" in z:
            raise ConfigError(f"hibás proxy_years.not_after zóna: {z!r} (most_from, share csak a "
                              "not_before zónában)")
    for z in py.get("estates", []):  # k19: lakótelepek forrásolt ütemei (scene.apply_estates)
        phases = z.get("phases") if isinstance(z, dict) else None
        if not (isinstance(z, dict) and all(_number(z.get(k)) for k in ("lat", "lon", "radius_m"))
                and z["radius_m"] > 0 and isinstance(phases, list) and phases
                and all(isinstance(ph, list) and len(ph) == 3 and all(map(_number, ph))
                        and ph[0] <= ph[1] and ph[2] > 0 for ph in phases)):
            raise ConfigError(f"hibás proxy_years.estates zóna: {z!r} (lat, lon, radius_m > 0, "
                              "phases: [[tól, ig, részarány > 0], …])")
    estates = py.get("estates", [])
    for i, a in enumerate(estates):  # Fowler k19 #13: átfedésnél az első zóna nyerne
        for b in estates[i + 1:]:
            if _metres(a, b) < a["radius_m"] + b["radius_m"]:
                raise ConfigError(f"a proxy_years.estates zónái átfednek: {a.get('name', a)!r} "
                                  f"és {b.get('name', b)!r}")
    if "metro" in py:
        _check_metro(py["metro"])
    if "decline_hold" in py and not isinstance(py["decline_hold"], bool):  # #410
        raise ConfigError(f"hibás proxy_years.decline_hold: {py['decline_hold']!r} (logikai)")
    if "pace" in py and not (isinstance(py["pace"], dict) and _number(py["pace"].get("beta", 1.0))
                             and py["pace"].get("beta", 1.0) > 0):
        raise ConfigError(f"hibás proxy_years.pace: {py['pace']!r} (beta > 0)")


def _check_far(fb: object) -> None:
    """A kétszintű LOD távoli szintje (`far_buildings`, citylapse/far.py; Sydney k2 #347)."""
    if not (isinstance(fb, dict) and isinstance(fb.get("file"), str)
            and isinstance(fb.get("near", []), list)):
        raise ConfigError(f"hibás far_buildings: {fb!r} (file: útvonal, near: lista)")
    for z in fb.get("near", []):
        if not (isinstance(z, dict) and all(_number(z.get(k)) for k in ("lat", "lon", "radius_m"))
                and z["radius_m"] > 0):
            raise ConfigError(f"hibás far_buildings.near zóna: {z!r} (lat, lon, radius_m > 0)")
    if "near_file" in fb and not isinstance(fb["near_file"], str):
        raise ConfigError(f"hibás far_buildings.near_file: {fb['near_file']!r} (útvonal)")
    for z in fb.get("near", []):
        if z.get("source", "osm") not in ("osm", "overture"):
            raise ConfigError(f"hibás far_buildings.near source: {z!r} (osm | overture)")
    if "osm_bbox" in fb and not (isinstance(fb["osm_bbox"], dict) and all(
            _number(fb["osm_bbox"].get(k)) for k in ("south", "west", "north", "east"))):
        raise ConfigError(f"hibás far_buildings.osm_bbox: {fb['osm_bbox']!r}")
    # #410 (Székesfehérvár): a dobozok csak pótolják az OSM-et, közeli zóna nélkül
    if not isinstance(fb.get("supplement", False), bool):
        raise ConfigError(f"hibás far_buildings.supplement: {fb['supplement']!r} (logikai)")
    if fb.get("supplement") and fb.get("near"):
        raise ConfigError("a far_buildings.supplement mellett nincs near zóna (a részletes OSM-ház "
                          "mindenütt marad, a doboz a zónában sem maradna ki)")
    # Sydney k3: a távoli dobozok udvara (beépült cellák) és a tetőpalettájuk
    if not isinstance(fb.get("yards", False), bool):
        raise ConfigError(f"hibás far_buildings.yards: {fb['yards']!r} (logikai)")
    if "yard_cell_m" in fb and not (_number(fb["yard_cell_m"]) and 5 <= fb["yard_cell_m"] <= 100):
        raise ConfigError(f"hibás far_buildings.yard_cell_m: {fb['yard_cell_m']!r} (5–100 m)")
    if "roof_palette" in fb:
        _check_roof_palette(fb["roof_palette"])


# a városhatár (`city_boundary`, citylapse/boundary.py; Sydney k4, Szfv k16 #553) számkulcsai:
# (alsó, felső)
CITY_BOUNDARY_RANGES = {
    "cell_m": (25.0, 1000.0), "min_cells": (1, 25), "min_area_km2": (0.0, 100.0),
    "reveal_m_per_year": (1.0, 100000.0), "reach_m": (0.0, 5000.0),
    "grow_m_per_year": (1.0, 100000.0), "smooth": (0, 10), "pocket_fade_years": (0.0, 50.0),
    "never_year": (1800.0, 2099.0), "width_ratio": (0.0001, 0.05), "from_year": (-1000.0, 2100.0),
    "fade_years": (0.0, 100.0), "emission": (0.0, 10.0),
    "close_m": (0.0, 5000.0),  # Sydney k4, 2026-11-17: morfológiai zárás (boundary.close_years)
    # Szfv k16 (#553): a városon kívüli táj tompítása (0: nincs), a sötétítés szorzója, a szürke
    # aránya és az átmenet szélessége (m)
    "dim": (0.0, 1.0), "dim_darken": (0.0, 1.0), "dim_grey": (0.0, 1.0),
    "dim_soft_m": (1.0, 5000.0),
}


def _check_city_boundary(cb: object) -> None:
    """A városhatár (`city_boundary`): a `_` kezdetű kulcs megjegyzés; a számok a
    CITY_BOUNDARY_RANGES-ben, `color` sRGB-hármas (0–1), `near_m`, `dim_near_m` és `coast_m`
    [alsó, felső] méter, `enabled`, `main_only` és `line` logikai. Ismeretlen kulcs hiba (elírás ne
    kapcsolja ki csendben). Legalább a vonal (`line`) vagy a tompítás (`dim` > 0) kell."""
    if not isinstance(cb, dict):
        raise ConfigError(f"hibás city_boundary: {cb!r} (objektum)")
    known = {*CITY_BOUNDARY_RANGES, "color", "near_m", "dim_near_m", "coast_m", "enabled",
             "main_only", "line"}
    if unknown := [k for k in cb if not str(k).startswith("_") and k not in known]:
        raise ConfigError(f"ismeretlen city_boundary kulcs: {', '.join(map(str, unknown))}")
    for k, (lo, hi) in CITY_BOUNDARY_RANGES.items():
        if k in cb and not (_number(cb[k]) and lo <= cb[k] <= hi):
            raise ConfigError(f"hibás city_boundary.{k}: {cb[k]!r} ({lo}–{hi})")
    for k in ("min_cells", "smooth"):
        if k in cb and not isinstance(cb[k], int):
            raise ConfigError(f"hibás city_boundary.{k}: {cb[k]!r} (egész)")
    c = cb.get("color", [0, 0, 0])
    if not (isinstance(c, list) and len(c) == 3 and all(_number(v) and 0 <= v <= 1 for v in c)):
        raise ConfigError(f"hibás city_boundary.color: {c!r} ([r, g, b], sRGB 0–1)")
    for k in ("near_m", "dim_near_m", "coast_m"):
        v = cb.get(k, [0, 1])
        if not (isinstance(v, list) and len(v) == 2 and all(_number(x) and x >= 0 for x in v)
                and v[0] < v[1]):
            raise ConfigError(f"hibás city_boundary.{k}: {v!r} ([alsó, felső] m, alsó < felső)")
    for k in ("enabled", "main_only", "line"):
        if not isinstance(cb.get(k, True), bool):
            raise ConfigError(f"hibás city_boundary.{k}: {cb[k]!r} (logikai)")
    if cb.get("line", True) is False and not cb.get("dim", 0):
        raise ConfigError("hibás city_boundary: se vonal (line), se tompítás (dim > 0) – "
                          "kapcsold ki az `enabled: false`-szal")


def _check_roof_palette(pal: object) -> None:
    """`far_buildings.roof_palette` (Sydney k3): {old, new} közül legalább egy, mindegyik nem üres
    lista sRGB hármasokból (0–1); a `_` kezdetű kulcs megjegyzés."""
    keys = [k for k in pal if not str(k).startswith("_")] if isinstance(pal, dict) else None
    if not keys or set(keys) - {"old", "new"} or not all(
            isinstance(pal[k], list) and pal[k] and all(
                isinstance(c, list) and len(c) == 3 and all(_number(v) and 0 <= v <= 1 for v in c)
                for c in pal[k]) for k in keys):
        raise ConfigError(f"hibás far_buildings.roof_palette: {pal!r} "
                          "({old: [[r, g, b], …], new: …}, sRGB 0–1)")


def _check_ground_colors(colors: object) -> None:
    """`ground_colors` (Sydney k3): a landuse.GROUND_COLOR_KEYS kulcsai → [r, g, b] (0–255
    egészek); a `_` kezdetű kulcs megjegyzés."""
    from .landuse import GROUND_COLOR_KEYS

    shape = f"{{{' | '.join(GROUND_COLOR_KEYS)}: [r, g, b] 0–255}}"
    if not isinstance(colors, dict):
        raise ConfigError(f"hibás ground_colors: {colors!r} ({shape})")
    for k, v in colors.items():
        if str(k).startswith("_"):
            continue
        if k not in GROUND_COLOR_KEYS or not (
                isinstance(v, list) and len(v) == 3
                and all(isinstance(c, int) and not isinstance(c, bool) and 0 <= c <= 255
                        for c in v)):
            raise ConfigError(f"hibás ground_colors.{k}: {v!r} ({shape})")


HALL_ROOF_FIELDS = ("roof", "from", "to", "min_m2", "source")


def _check_hall_roofs(rules: object) -> None:
    """`hall_roofs` (k8 #502, Codex k7 P2): a nagy csarnokok tetőfajtájának szabályai
    (roofs.hall_roof_of) – `roof` (roofs.HALL_ROOF_KINDS), a korszak (`from` <= év < `to`, egyik
    sem kötelező), `min_m2` és kötelező, nem üres `source` (forrás vagy „[becslés] …” az
    indokkal); a `_` kezdetű mező megjegyzés."""
    from .roofs import HALL_ROOF_KINDS

    shape = (f'[{{"roof": {" | ".join(HALL_ROOF_KINDS)}, "from": év, "to": év, "min_m2": m², '
             '"source": "…"}]')
    if not isinstance(rules, list):
        raise ConfigError(f"hibás hall_roofs: {rules!r} ({shape})")
    for i, r in enumerate(rules):
        where = f"hall_roofs[{i}]"
        if not isinstance(r, dict):
            raise ConfigError(f"{where}: objektum legyen ({shape})")
        own = _own_fields(r)
        if bad := set(own) - set(HALL_ROOF_FIELDS):
            raise ConfigError(f"{where}: ismeretlen mező(k): {', '.join(sorted(bad))}")
        if own.get("roof") not in HALL_ROOF_KINDS:
            raise ConfigError(f"{where}: a roof {' vagy '.join(HALL_ROOF_KINDS)} legyen")
        if not (isinstance(own.get("source"), str) and own["source"].strip()):
            raise ConfigError(f"{where}: a tetőfajtához forrás kell (source: forrás vagy "
                              "„[becslés] …” az indokkal)")
        for k in ("from", "to", "min_m2"):
            if k in own and not _number(own[k]):
                raise ConfigError(f"{where}: a(z) {k} szám legyen")
        if "from" in own and "to" in own and own["from"] >= own["to"]:
            raise ConfigError(f"{where}: a from a to előtt legyen")


def _check_roof_forms(spec: object) -> None:
    """`roof_forms` (#545): a tetőforma szabálya (roofs.roof_form) bekapcsolva – `gable_before`
    és `hip_before` évek (gable_before < hip_before, egyik sem kötelező) és kötelező, nem üres
    `source`; a `_` kezdetű mező megjegyzés."""
    from .roofs import ROOF_FORM_FIELDS

    shape = '{"gable_before": év, "hip_before": év, "source": "…"}'
    if not isinstance(spec, dict):
        raise ConfigError(f"hibás roof_forms: {spec!r} ({shape})")
    own = _own_fields(spec)
    if bad := set(own) - set(ROOF_FORM_FIELDS):
        raise ConfigError(f"roof_forms: ismeretlen mező(k): {', '.join(sorted(bad))} ({shape})")
    if not (isinstance(own.get("source"), str) and own["source"].strip()):
        raise ConfigError("roof_forms: a szabályhoz forrás kell (source: forrás vagy "
                          "„[becslés] …” az indokkal)")
    for k in ("gable_before", "hip_before"):
        if k in own and not _number(own[k]):
            raise ConfigError(f"roof_forms: a(z) {k} szám legyen")
    if own.get("gable_before", -math.inf) >= own.get("hip_before", math.inf):
        raise ConfigError("roof_forms: a gable_before a hip_before előtt legyen")


LOST_COLUMNS = ("id", "lat", "lon", "along_deg", "width_m", "depth_m", "height_m", "year",
                "gone_from")


def _check_lost_buildings(spec: object) -> None:
    """#415: a lebontott házak (`lost_buildings`, scene.lost_buildings) CSV-je megvan, benne a
    LOST_COLUMNS oszlopok, soronként számmal (az `id` egész; review P3)."""
    import csv

    if not isinstance(spec, dict) or not isinstance(spec.get("file"), str):
        raise ConfigError(f"hibás lost_buildings: {spec!r} ({{\"file\": \"….csv\"}} kell)")
    if not Path(spec["file"]).is_file():
        raise ConfigError(f"lost_buildings.file: nincs ilyen fájl: {spec['file']}")
    with Path(spec["file"]).open(newline="") as f:
        reader = csv.DictReader(f)
        if missing := [c for c in LOST_COLUMNS if c not in (reader.fieldnames or [])]:
            raise ConfigError(f"lost_buildings.file ({spec['file']}): hiányzó oszlop: "
                              f"{', '.join(missing)}")
        for n, row in enumerate(reader, start=2):
            try:
                int(row["id"])
                for c in LOST_COLUMNS[1:]:
                    float(row[c])
            except (TypeError, ValueError):
                values = {c: row.get(c) for c in LOST_COLUMNS}
                raise ConfigError(f"lost_buildings.file ({spec['file']}) {n}. sora: nem szám "
                                  f"({values})") from None


def _check_rail_lines(lines: object, lo: float, hi: float) -> None:
    """Sydney k3 (#353): a vasútvonalak (`rail_lines`, landuse.RailLines): vonalanként `year` (a
    year_range-en belül) és legalább két `via` pont (lat, lon)."""
    if not isinstance(lines, list):
        raise ConfigError(f"hibás rail_lines: {lines!r} (lista kell)")
    for line in lines:
        if not (isinstance(line, dict) and _number(line.get("year"))
                and lo <= line["year"] <= hi and isinstance(line.get("via"), list)
                and len(line["via"]) >= 2
                and all(isinstance(p, dict) and _number(p.get("lat")) and _number(p.get("lon"))
                        for p in line["via"])):
            raise ConfigError(f"hibás rail_lines elem: {line!r} (year a {lo}–{hi} közt, via: "
                              "legalább két {lat, lon} pont)")


METRO_NUMBERS = ("core_m", "spread_m_per_year", "jitter", "cluster_m", "field_m")


def _check_metro(m: object) -> None:
    """A nagyvárosi évmodell (`proxy_years.metro`, citylapse/metro.py; Sydney k2 #348)."""
    if not (isinstance(m, dict) and isinstance(m.get("settlements"), str)):
        raise ConfigError(f"hibás proxy_years.metro: {m!r} (settlements: CSV-útvonal kell)")
    for key in ("built_by", "ghsl"):
        if key in m and not isinstance(m[key], str):
            raise ConfigError(f"hibás proxy_years.metro.{key}: {m[key]!r} (útvonal)")
    for key in METRO_NUMBERS:
        if key in m and not (_number(m[key]) and m[key] > 0):
            raise ConfigError(f"hibás proxy_years.metro.{key}: {m[key]!r} (> 0)")
    if "early_share" in m and not (_number(m["early_share"]) and 0 <= m["early_share"] <= 1):
        raise ConfigError(f"hibás proxy_years.metro.early_share: {m['early_share']!r}")
    for key in ("postwar_from", "year_max", "year_min"):
        if key in m and not _number(m[key]):
            raise ConfigError(f"hibás proxy_years.metro.{key}: {m[key]!r} (év)")
    if "overflow_years" in m and not (_number(m["overflow_years"]) and m["overflow_years"] >= 0):
        raise ConfigError(f"hibás proxy_years.metro.overflow_years: {m['overflow_years']!r} (≥ 0)")


def _merge(base: dict, over: dict) -> dict:
    """Mély összefésülés: a szótárak kulcsonként, minden más (lista is) felülíródik."""
    out = dict(base)
    for k, v in over.items():
        out[k] = _merge(base[k], v) if isinstance(v, dict) and isinstance(base.get(k), dict) else v
    return out


def _variant(path: Path) -> dict:
    """Változat-config (pl. TikTok): `extends` – az alap config (a változathoz képest
    relatív útvonal), ezt fésüli felül; `keep_captions` – csak ezek az évek maradnak (az
    effektek közül is csak azok, amelyeknek az éve köztük van: fejezet nélkül nincs magyarázatuk);
    `caption_titles` / `caption_subtitles` – év → rövidebb cím, alcím (keskeny képre);
    `caption_overrides` – év → további felülírt mezők (pl. `dwell_seconds`);
    `sfx_overrides` – év → a hangeffekt felülírt mezői (pl. `duration_s`; a `year` a hangot egy
    másik, megtartott fejezethez köti – TikTok-k3, #285: a harang az 1742-es templomcímhez);
    `landmark_overrides` – OSM-azonosító → a műemlék felülírt mezői a megtartás után (TikTok-k6,
    #319: a fő film fejezetéhez kötött templom a változat fejezetével nő ki);
    `depicted_overrides` – OSM-azonosító → a `depicted_years` bejegyzés felülírt mezői (k28,
    #332: a TikTok rejtett megállójánál a templom más eltolással nő ki). A `keep_captions`
    a `shot_adjust.by_year`, a `camera.slow` és a `camera.max_wait_s` évkulcsait is a megtartott
    fejezetekre szűri (TikTok-k7 review, Fowler P2-2)."""
    raw = json.loads(Path(path).read_text())
    if "extends" not in raw:
        return raw
    base = _variant(Path(path).parent / raw["extends"])
    cfg = _merge(base, {k: v for k, v in raw.items()
                        if k not in ("extends", "keep_captions", "caption_titles",
                                     "caption_subtitles", "caption_overrides",
                                     "sfx_overrides", "landmark_overrides",
                                     "depicted_overrides")})
    tl, own_cam = cfg["timeline"], raw.get("camera", {})
    # év → a hangeffekt felülírt mezői (pl. rövidebb harang a rövid változatban); a megtartás
    # előtt, hogy egy áthelyezett (`year`) hang a megtartott fejezettel maradjon (#285)
    if (sfx_more := raw.get("sfx_overrides")) and "audio" in cfg:
        cfg["audio"]["sfx"] = [{**sp, **sfx_more.get(str(sp.get("year")), {})}
                               for sp in cfg["audio"].get("sfx", [])]
    if "extra_captions" in raw:  # 3. review (FR3-5, GR3-6): az elvetett #321-kísérlet mezője
        raise ConfigError("az extra_captions megszűnt (TikTok-k7/k26 3. review): a rejtett "
                          "megálló az alap konfig fejezete legyen (show: false)")
    if (keep := raw.get("keep_captions")) and sfx_more:
        # k29: az áthelyezett hang (`year`) megtartott fejezethez kerüljön – különben a megtartás
        # csendben kiszűri (a harang 1741-re tolva eltűnt, a hanglyuk-ellenőrzés zöld lett)
        lost = {k: v["year"] for k, v in sfx_more.items()
                if isinstance(v, dict) and "year" in v and v["year"] not in keep}
        if lost:
            raise ConfigError(f"sfx_overrides: a hang éve nem megtartott fejezet: {lost}")
    if keep:
        tl["captions"] = [c for c in tl["captions"] if c["year"] in keep]
        tl["effects"] = [e for e in tl.get("effects", []) if e.get("year") in keep]
        if "audio" in cfg:  # a kihagyott fejezetek hangjai (pl. a templomok harangja) sem
            cfg["audio"] = {**cfg["audio"], "sfx": [s for s in cfg["audio"].get("sfx", [])
                                                     if s.get("year") in keep]}
        # 7. kör (tools/plan_check.py hivatkozás-ellenőrzés): a kihagyott fejezetekhez kötött
        # címkék, évenkénti kameraigazítások és műemlék-fejezetek sem kellenek – úgysem
        # jelennének meg, és árva hivatkozásnak látszanának
        tl["labels"] = [lb if not lb.get("chapters") else
                        {**lb, "chapters": [y for y in lb["chapters"] if y in keep]}
                        for lb in tl.get("labels", [])
                        if not lb.get("chapters") or set(lb["chapters"]) & set(keep)]
        by = cfg.get("shot_adjust", {}).get("by_year")
        if by:
            cfg["shot_adjust"]["by_year"] = {y: v for y, v in by.items()
                                             if y.startswith("_") or int(y) in keep}
        # TikTok-k7 review (Fowler P2-2): a fejezetévhez kötött kameraértékek (az út lassítása,
        # a várakozás) is csak a megtartott fejezetekre – a kihagyottaké halott kulcs volt
        # (a változat saját kulcsai maradnak; a fejezet nélküli kulcsot – a rejtett fejezet is
        # fejezet – a plan_check „nincs árva hivatkozás”-a jelzi, 2. review, Fowler FR2-4)
        cam = cfg.get("camera", {})
        for key in ("slow", "max_wait_s"):
            if isinstance(cam.get(key), dict):
                own = own_cam.get(key) if isinstance(own_cam.get(key), dict) else {}
                cam[key] = {y: v for y, v in cam[key].items()
                            if str(y).startswith("_") or y in own or _year_in(y, keep)}
        cfg["landmarks"] = [{k: v for k, v in lm.items()
                             if k != "chapter" or v in keep} for lm in cfg.get("landmarks", [])]
    # 2. review (Fowler FR2-9): a kész fájl képmozgás-plafonja a szakaszhatárokhoz tartozik,
    # amelyeket megenged (a fő filmé a #326 templomszakaszáé). Ha a változat saját
    # `motion_limits`-et ad, a fő film plafonja nem öröklődik csendben: a változat a sajátját
    # mondja ki, vagy az alap (camera_plan.FINAL_MOTION_CEIL) érvényes. Az örökölt határokkal
    # együtt a plafonjuk is öröklődik.
    if "motion_limits" in own_cam and "final_motion_ceil" not in own_cam:
        cfg.get("camera", {}).pop("final_motion_ceil", None)
    if (lm_more := raw.get("landmark_overrides")) is not None:
        _apply_osm_overrides(cfg, "landmarks", "landmark_overrides", lm_more)
    if (dep_more := raw.get("depicted_overrides")) is not None:  # k28 (#332)
        _apply_osm_overrides(cfg, "depicted_years", "depicted_overrides", dep_more)
    titles, subs = raw.get("caption_titles", {}), raw.get("caption_subtitles", {})
    more = raw.get("caption_overrides", {})  # év → további mezők (pl. rövidebb dwell)
    tl["captions"] = [{**c, "title": titles.get(str(c["year"]), c["title"]),
                       "subtitle": subs.get(str(c["year"]), c.get("subtitle", "")),
                       **more.get(str(c["year"]), {})}
                      for c in tl["captions"]]
    return cfg


def _year_in(key: object, years) -> bool:
    """A szám alakú évkulcs (pl. "1750", "1750.0") a `years` között van-e."""
    return _year_key(key) and float(key) in {float(y) for y in years}


# a `*_overrides` hibaüzenetének entitása és példája (#342, k28 review P3-10)
OVERRIDE_SHAPES = {
    "landmark_overrides": ("műemlék", '{"75922434": {"chapter": 1750}}'),
    "depicted_overrides": ("depicted_years-bejegyzés", '{"323038309": {"shift": -4}}'),
}


def _apply_osm_overrides(cfg: dict, list_key: str, name: str, overrides: object) -> None:
    """osm_id → felülírt mezők a fő konfig `list_key` listájának bejegyzéseire (a
    `landmark_overrides` – TikTok-k6, #319 – és a `depicted_overrides` – k28, #332 – közös
    szabálya): csak meglévő bejegyzésre, mezőkkel (dict), az azonosító nem írható felül, a
    `grow_years` véges pozitív; új szótárakban, így az alap konfig nem változik (review Codex P2,
    Fowler P3-2, P3-3)."""
    entity, example = OVERRIDE_SHAPES.get(name, ("bejegyzés", '{"<osm_id>": {…}}'))
    shape = f"(osm_id → mezők, pl. {example})"
    if not isinstance(overrides, dict):
        raise ConfigError(f"hibás {name}: {overrides!r} {shape}")
    known = {str(lm.get("osm_id")) for lm in cfg.get(list_key, [])}
    wanted = {k: v for k, v in overrides.items() if not k.startswith("_")}
    unknown = set(wanted) - known
    if unknown:
        raise ConfigError(f"hibás {name}: ismeretlen {entity} {sorted(unknown)} {shape}")
    for key, fields in wanted.items():
        if not isinstance(fields, dict):
            raise ConfigError(f"hibás {name}[{key}]: {fields!r} {shape}")
        if "osm_id" in fields:
            raise ConfigError(f"hibás {name}[{key}]: az osm_id nem írható felül")
        if "grow_years" in fields and not _positive_finite(fields["grow_years"]):
            raise ConfigError(f"hibás {name}[{key}].grow_years: "
                              f"{fields['grow_years']!r} (véges pozitív szám)")
        if "grow_from" in fields and not (_number(fields["grow_from"])
                                          and "grow_years" in fields):
            # k29 (scene.attach_landmarks): a fejezet nélküli kinövés kezdőéve, a hosszával
            raise ConfigError(f"hibás {name}[{key}].grow_from: {fields['grow_from']!r} "
                              "(évszám, grow_years-szel együtt)")
    cfg[list_key] = [
        {**lm, **{k: v for k, v in wanted.get(str(lm.get("osm_id")), {}).items()
                  if not k.startswith("_")}}
        for lm in cfg.get(list_key, [])]


def load_config(path: Path) -> dict:
    cfg = validate_config(_variant(path))
    return cfg
