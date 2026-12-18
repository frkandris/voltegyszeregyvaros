"""Strukturált mérési eredmények az ellenőrzésekből (#448): a hibaszöveg mellé a mért szám.

A fejezetkép-optimalizáló (citylapse.shot_search) eddig a hibaüzenetekből regexszel fejtette vissza
a mért értéket (a „kép 67%-a üres rét” szövegből a 67-et), és csak a hibás esetben látta. Az
ellenőrzés ezért a mérés közben `record(azonosító, …)`-val a számot is kiadja; a gyűjtés csak a
`collect()` blokkon belül él (contextvars), azon kívül a `record` semmit sem tesz – a hibalista és a
plan_check kimenete bájtra a régi.

Stabil azonosítók (a mezők a hívásnál; új azonosító csak új mérésnél):
- `meadow`: fejezetenként a cím közepének rétaránya – `year`, `frame`, `share` (0..1);
- `front_arrow_head`: frontonként a nyílfej legnagyobb képaránya – `effect`, `area`, `limit`;
- `front_fire_in_frame`: front-tüzenként a gyulladás kockáján – `effect`, `focus`, `inside`;
- `backlight`: fejezetenként a kamera és a nap iránya közti szög – `year`, `angle`, `limit`;
- `subject_inner` (#462): eseményes fejezetenként a tárgy képi súlypontja a cím közepén –
  `year`, `effect`, `centroid` ((x, y) vagy None), `box` (a középső rész aránya), frontnál
  `head_inside` (a fej végig a belső részen) és `head_first_out` (az első kilógó kocka vagy None);
- `front_head_hud` (#467): frontonként a nyílfej legkisebb távolsága a HUD-tól (képszélesség) –
  `effect`, `gap`, `box` (a legközelebbi HUD-doboz neve), `limit`;
- `marsh_view` (#459): a `marsh_min`-es képcél fejezetén a látható terep mocsáraránya – `year`,
  `share`, `limit`;
- `marsh_houses` (k6, #484): mocsáronként a legrosszabb kocka – `effect`, `frame`, `year`, `share`
  (a látható álló házak mocsáron álló része), `wet`, `seen`, `limit`;
- `marsh_speckles` (k7, #491): mocsáronként a legrosszabb állapot – `effect`, `frame`, `year`,
  `share` (a pöttyök a mocsárhoz mérve), `count`, `wet`, `states`, `limit`;
- `flat_roofs` (k7, #492): a legnagyobb képarányú nagy, lapos, tagolatlan tető – `id`, `frame`,
  `share`, `buildings`, `limit`;
- `settlers_stay` (k7, #493): menetelő telepesenként – `effect`, `min_s` (a legrövidebb ottmaradás
  a megérkezés után), `gone` (a ház nélkül eltűnő tárgyak), `limit_s`; k9 (#506): `readable`,
  `sizes_px` (a telepesházak tetejének képterület-gyöke a teljes képen), `limit_px`;
- `subject_title_band` (k7, #494): fejezetenként – `year`, `effect`, `gap` (a tárgy teteje és az
  alcím alsó széle közti legkisebb távolság, képmagasság), `frame`, `limit`;
- `dated_water` (k9, #509): `first` (a mesterséges tavak legkorábbi kódjának értéke), `shown`
  (a `limit` év – k10 óta a konfig dated_water.year-je – előtti kockák, amelyeken a réteg
  látszik), `straight` (látszó egyenes partú tavak), `bare` (k10, #511: kód nélküli pixelek a
  vízfedés mellett), `limit`;
- `marsh_lake_screen` (k10, #511): mocsáronként – `effect`, `frame`, `light` (a visszapörgetés
  mocsár előtti szakaszán a képen látszó víz világos része a legrosszabb kockán), `frames`, `limit`;
- `yard_cut_steps` (k9, #505): `share` (az eltérő évű udvarok határán a szegély tengelyirányú
  része a ground_steps.png-vel), `flat` (ugyanez a lépcsők nélkül), `cells`, `footprints`, `limit`;
  k10 (#514): `source_mixed`, `mismatch` (a lépcsőkép a talajkép mosóablakához mérve);
- `marsh_edge_band` (k10, #515): mocsáronként – `effect`, `frame`, `drop` (a kép szélső sávjában
  a mély terep hatótávja ennyivel kisebb, mint beljebb), `frames`, `limit`;
- `street_steps` (k10, #513): útrétegenként – `layer`, `share` (a ferde utak szegélyének
  tengelyirányú része a lefedettségképen), `binary` (ugyanez a Closest alfán), `cells`, `limit`;
- `marsh_mirror` (k11, #517): mocsáronként – `effect`, `diffs` (a zárás utolsó másodpercében a
  nyitókockától eltérő mocsár-bemenetek száma), `limit`;
- `water_zfight` (k11, #516): `frame`, `share` (a látszó víz része, ahol a nyugalmi vízsík a
  mélységpuffer felbontásán belül van a meder alatt), `frames`, `limit`;
- `marsh_trees` (k9, #507): mocsáronként a legláthatóbb mocsárzóna-fa – `effect`, `frame`,
  `alpha`, `limit`;
- `closing_image` (Szfv k14, #536/3): `seconds` (a film végéig tartó szakasz, ahol a zárókép
  tartalma – a nyitókocka éve, a záró tábor – a képen van), `limit`;
- `settlers_frame` (Szfv k14, #534): telepes-effektenként – `effect`, `first`, `last` (a mért
  kockák), `worst` (a tárgyak és a füst vetített dobozának legkisebb távolsága a kép szélétől;
  Szfv k15, #541: dobozok minden kockán, a füst tetejénél a SMOKE_TOP_MARGIN-en túli rész),
  `limit`;
- `campfire` (Szfv k15, #538): tábortüzes telepes-effektenként – `effect`, `wet_frame` (az első
  kocka, ahol a tűz köre vízen van, vagy None), `near_m` (a legközelebbi tárgy távolsága),
  `limit_m`;
- `marsh_lake_blue` (Szfv k15, #540): mocsáronként – `effect`, `runs` (a képen látszó tó órájának
  kék sávon átmenő szakaszai), `frame`, `frames` (a legrövidebb szakasz eleje és hossza), `limit`;
- `split_turn` (Szfv k14, #535): tempóváltós (`drift_split`) megállásonként – `year`, `ratio`
  (az első és a második fél alsó mozgásbecslésének aránya), `turn` (a kamera mozgásirányának
  fordulása, fok), `limit_ratio`, `limit_turn`.
"""

import contextvars
from contextlib import contextmanager
from dataclasses import dataclass, field

METRIC_IDS = ("meadow", "front_arrow_head", "front_fire_in_frame", "backlight",
              "subject_inner", "front_head_hud", "marsh_view", "marsh_houses",
              "settlers_march", "settlers_label", "proxy_big_buildings", "marsh_speckles",
              "flat_roofs", "settlers_stay",
              "subject_title_band", "yard_edge_steps", "marsh_pattern", "marsh_lakes",
              "marsh_trees", "dated_water", "yard_cut_steps", "marsh_lake_screen",
              "street_steps", "marsh_edge_band", "marsh_mirror",
              "water_zfight", "closing_image", "settlers_frame", "split_turn", "campfire",
              "marsh_lake_blue", "marsh_lake_screen_override")


@dataclass
class Measurements:
    """Egy `collect()` blokk mérései: azonosító → mezőszótárak listája (a mérés sorrendjében)."""

    rows: dict[str, list[dict]] = field(default_factory=dict)

    def of(self, metric: str) -> list[dict]:
        return self.rows.get(metric, [])


_CURRENT: contextvars.ContextVar[Measurements | None] = contextvars.ContextVar(
    "plan_check_measurements", default=None)


def record(metric: str, **values) -> None:
    """Egy mérés (a `collect()` blokkon kívül hatástalan). Az azonosító a METRIC_IDS egyike."""
    if (got := _CURRENT.get()) is None:
        return
    if metric not in METRIC_IDS:
        raise ValueError(f"ismeretlen mérésazonosító: {metric}")
    got.rows.setdefault(metric, []).append(values)


@contextmanager
def collect():
    """A blokkban futó ellenőrzések méréseinek gyűjtése (egymásba ágyazva a belső gyűjt)."""
    got = Measurements()
    token = _CURRENT.set(got)
    try:
        yield got
    finally:
        _CURRENT.reset(token)
