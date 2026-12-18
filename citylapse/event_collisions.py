"""Házütközés-előellenőrzés prepare nélkül (#448): két pusztító esemény ugyanazt a házat vinné el.

A modellben egy háznak egy pusztulása van (a sor egy `gone_from`-ja; ruins.ruin_schedule,
scene.apply_ruins, scene.apply_front_ruins). Ha két esemény ugyanazt a házat pusztítaná el, az
egyik csendben elveszíti: a Székesfehérvár k3-ban az 1843-as tűzkör első változata (47,1903,
18,4050, r 420 m) elvitte az 1543-as front romjait, és ez csak a teljes prepare utáni plan_check-en
derült ki („a front romjai”). Ez a modul a konfig eseményeiből és a kész scene.json házaiból
(geometria, évek; terepre ültetés és kamerapálya nélkül, pár tized másodperc) eseményenként
független igénylistát számol, és a metszeteket jelenti.

Az események és a ház igénylése (mindegyik a többitől függetlenül, a prepare szabályaival):
- tűz (`fire`): a kör sugarán belüli, az évében már álló, nem védett ház (ruins.fire_reach; védett
  a forrásolt évű és a templom, mint a scene.schedule_ruins-ban);
- árvíz (`flood`): a megemelt vízszint alatti talpú, akkor álló, nem védett ház;
- front (`army` + `from`): a front tüzeinél lerombolt házak (war.war_fires + war.ruin_choice, a
  scene.json idővonalával);
- bontás (`lost_buildings`): a lebontott házak (`year_source: bontott`) – a saját eltűnésükkel;
- rom (`timeline.emigration`): az elvándorlásban elnéptelenedő házak (a scene.json soraiból).

Ki veszít (a prepare sorrendje): a tűz és az árvíz közül az effektlistában korábbi nyer
(ruin_schedule); a front minden más pusztulásnak enged (front_ruins, apply_front_ruins), két
front közül a későbbi írja felül a korábbit; a tűz felülírja az elvándorlást. A tűzvész és a
bontás ütközése csak akkor hiba, ha a lebontott ház nem tud kettéválni (scene.split_burnt_lost:
a tűz előtt állt, és a bontása előtt újra felépülne) – különben a prepare feloldja. A felmentés
csak a tűz–bontás párra szól: a tűz igénylistája teljes marad, két tűz ugyanazon a lebontott
házon ütközik (Codex #448 P2-3).

Minden ütközés hiba (a plan_check `házütközés`), a prepare után is (Codex #448 P2-2): a vesztes
esemény házait a többi ellenőrzés nem minden esetben veszi észre. A szándékos, elfogadott ütközés
a `plan_check.collisions_accepted` kivétele (`loser`, `winner` – az események azonosítója –,
`max` házszám, `reason`), a `meadow_accepted` mintájára: a nem használt kivétel elavult, az is hiba.

Új és előkészített ütközés (csak tájékoztatás, a CLI `[ÚJ ]`/`[kész]` jele): az ütközés kész, ha a
scene.json effektjeiből ugyanígy számolva (ugyanaz a nyertes, a vesztes és a házak halmaza) is
előáll – a tényleges házigények összevetése, így a vízszint (`rise`), a sugár, a hely és az
effektek sorrendje is számít (Codex #448 P2-1).

Korlát: a scene.json idővonalát (kulcsok, fejezetablakok) használja, a front időzítése így az
utolsó prepare-é; az elvándorlás sorai is a scene.json-ból jönnek (egy már leégett elnéptelenedő
ház ott nem látszik). A végső szám a prepare utáni plan_check-é („a front romjai”).
"""

import dataclasses
import re
from dataclasses import dataclass, field
from pathlib import Path

from .geo import LocalProjection
from .ruins import RUIN_FIRE, RUIN_FLOOD, RUIN_WAR, ruin_schedule
from .style import is_church
from .timeline import Effect, Timeline

KIND_FIRE, KIND_FLOOD, KIND_FRONT, KIND_LOST, KIND_ABANDON = (
    "tűz", "árvíz", "front", "bontás", "rom")
_PREPARED = (RUIN_FIRE, RUIN_FLOOD, RUIN_WAR)  # a prepare írta: újraszámolás előtt törlődik
_RUIN_KEYS = ("burn_from", "gone_from", "rebuild", "ruin_cause", "regrow_years")


@dataclass(frozen=True)
class Event:
    """Egy pusztító esemény és az általa (a többitől függetlenül) elpusztított házak."""

    id: str  # stabil azonosító: „fire@1843”, „army@1543”, „lost_buildings”, „emigration”
    kind: str  # KIND_*
    year: float | None
    path: str  # a konfig JSON-útvonala (timeline.effects[3])
    line: int | None  # a konfigfájl sora (1-től), ha ismert
    houses: frozenset[int] = field(default=frozenset(), compare=False)
    rank: int = 0  # a prepare sorrendje a tűz/árvíz között (az effekt sorszáma)
    # tűznél: a lebontott házai, amelyek kettéválnak (scene.split_burnt_lost) – csak a bontással
    # szemben felmentés, a házak a `houses`-ban maradnak (Codex #448 P2-3)
    splittable: frozenset[int] = field(default=frozenset(), compare=False)

    @property
    def label(self) -> str:
        return f"{self.year:g}-es {self.kind}" if self.year is not None else self.kind

    @property
    def where(self) -> str:
        return self.path + (f", {self.line}. sor" if self.line else "")


@dataclass(frozen=True)
class Collision:
    """Két esemény közös házai; `loser` az, amelyik a prepare-ben elveszíti őket."""

    winner: Event
    loser: Event
    houses: frozenset[int]
    # a scene.json effektjeivel nem áll elő (ugyanaz a nyertes, vesztes, házhalmaz): a prepare óta
    # keletkezett – csak tájékoztatás, a kész ütközés is hiba (a modul leírása)
    new: bool = True

    @property
    def key(self) -> tuple[str, str, frozenset[int]]:
        return (self.winner.id, self.loser.id, self.houses)

    def message(self) -> str:
        return (f"a(z) {self.loser.label} ({self.loser.where}) {len(self.houses)} házát a(z) "
                f"{self.winner.label} ({self.winner.where}) is elpusztítaná – egy háznak egy "
                f"pusztulása van, a(z) {self.loser.label} ezeket elveszíti "
                f"(házak: {', '.join(str(h) for h in sorted(self.houses)[:5])}"
                f"{' …' if len(self.houses) > 5 else ''})")

    def as_dict(self) -> dict:
        return {"loser": self.loser.id, "winner": self.winner.id, "houses": len(self.houses),
                "new": self.new,
                "loser_where": self.loser.where, "winner_where": self.winner.where,
                "ids": sorted(self.houses)}


# --- a konfig sorai ---

_STRING = re.compile(r'"(?:[^"\\]|\\.)*"')


def array_item_lines(text: str, key: str) -> list[int]:
    """A JSON-szövegben az első `"key": [` tömb elemeinek kezdősora (1-től). Csak a tömb közvetlen
    elemeit számolja (a beágyazott tömbök és objektumok nem), a karakterláncokat átugorja."""
    m = re.search(r'"' + re.escape(key) + r'"\s*:\s*\[', text)
    if m is None:
        return []
    out, depth, i, expect = [], 1, m.end(), True
    while i < len(text) and depth:
        c = text[i]
        if c == '"':
            if depth == 1 and expect:
                out.append(text.count("\n", 0, i) + 1)
                expect = False
            i = _STRING.match(text, i).end()
            continue
        if c in "[{":
            if depth == 1 and expect:
                out.append(text.count("\n", 0, i) + 1)
                expect = False
            depth += 1
        elif c in "]}":
            depth -= 1
        elif c == "," and depth == 1:
            expect = True
        elif depth == 1 and expect and not c.isspace():
            out.append(text.count("\n", 0, i) + 1)
            expect = False
        i += 1
    return out


def key_line(text: str, key: str) -> int | None:
    """Az első `"key":` sora (1-től), ha van."""
    m = re.search(r'"' + re.escape(key) + r'"\s*:', text)
    return None if m is None else text.count("\n", 0, m.start()) + 1


# --- a házak a pusztulás ütemezése előtt ---

def base_rows(buildings: list[dict]) -> list[dict]:
    """A scene.json házai a prepare pusztulásai nélkül: a tűzvész kettéválasztása visszavonva
    (scene.restore_lost_split), a tűz, az árvíz és a front mezői törölve. A lebontott házak és az
    elvándorlás sorai a saját eltűnésükkel maradnak."""
    from .scene import restore_lost_split

    rows = [dict(r) for r in buildings]
    restore_lost_split(rows)
    for r in rows:
        if r.get("ruin_cause") in _PREPARED:
            for k in _RUIN_KEYS:
                r.pop(k, None)
    return rows


def _protected(row: dict) -> bool:
    from .scene import SOURCED_YEARS

    return row.get("year_source") in SOURCED_YEARS or is_church(row.get("kind", "yes"),
                                                                 row.get("name"))


def resolve(spec: dict, proj: LocalProjection) -> Effect | None:
    """A konfig effektje helyi méterben (scene.resolve_effects lat/lon-os ága; az épületnévvel
    megadott effekt itt kimarad)."""
    if not {"lat", "lon"} <= spec.keys():
        return None
    x, y = proj.to_xy(spec["lat"], spec["lon"])
    fx = fy = None
    if (frm := spec.get("from")) is not None:
        if not {"lat", "lon"} <= frm.keys():
            return None
        fx, fy = proj.to_xy(frm["lat"], frm["lon"])
        fx, fy = round(fx, 1), round(fy, 1)
    return Effect(kind=spec["kind"], year=spec["year"], years=spec["years"],
                  x=round(x, 1), y=round(y, 1), radius=spec.get("radius", 0.0),
                  rise=spec.get("rise", 0.0), from_x=fx, from_y=fy)


def _inert(e: Effect) -> Effect:
    return dataclasses.replace(e, kind="wall")  # a ruin_schedule kihagyja, a sorszám marad


def _claims(effects: list[Effect | None], rows: list[dict], tl: Timeline, water: float,
            where=lambda idx: (f"timeline.effects[{idx}]", None)) -> list[Event]:
    """A tűz, az árvíz és a front eseményei a független igénylistájukkal (a modul leírása); az
    `effects` a prepare sorrendjében (None: a konfigban épületnévvel megadott, itt kimarad, de a
    sorszáma – a terjedés sorsolása – megmarad)."""
    from .scene import LOST_SOURCE
    from .war import is_front, ruin_choice, war_fires

    by_id = {r["id"]: r for r in rows}
    candidates = [{**r, "protected": _protected(r)} for r in rows]
    out: list[Event] = []
    for idx, e in enumerate(effects):
        if e is None or e.kind not in ("fire", "flood", "army"):
            continue
        path, line = where(idx)
        if e.kind in ("fire", "flood"):
            # a többi effekt hatástalan, de a sorszám (a terjedés sorsolása) a prepare-é marad
            inert = [x if j == idx else _inert(x or e) for j, x in enumerate(effects)]
            sched = ruin_schedule(candidates, inert, water, window=tl.effect_window_years,
                                  detailed=True)
            split = frozenset(h for h in sched if e.kind == "fire"
                              and by_id[h].get("year_source") == LOST_SOURCE
                              and _splits(by_id[h], sched[h]))
            out.append(Event(f"{e.kind}@{e.year:g}", KIND_FIRE if e.kind == "fire" else KIND_FLOOD,
                             e.year, path, line, frozenset(sched), idx, split))
        elif is_front(tl, e):
            # a front_ruins választása, a más pusztulásnak engedés nélkül (az az ütközés)
            chosen = ruin_choice(war_fires(idx, e, tl, rows), by_id)
            out.append(Event(f"army@{e.year:g}", KIND_FRONT, e.year, path, line,
                             frozenset(chosen), idx))
    return out


def _standing(cfg: dict, rows: list[dict], config_text: str | None) -> list[Event]:
    """A bontás és az elvándorlás eseménye (a scene.json soraiból, a saját eltűnésükkel)."""
    from .scene import LOST_SOURCE

    out = []
    lost = frozenset(r["id"] for r in rows if r.get("year_source") == LOST_SOURCE)
    if lost:
        out.append(Event("lost_buildings", KIND_LOST, None, "lost_buildings",
                         key_line(config_text, "lost_buildings") if config_text else None, lost))
    abandon = frozenset(r["id"] for r in rows if r.get("abandoned") and r.get("gone_from")
                        is not None and r.get("year_source") != LOST_SOURCE)
    if abandon and (cfg.get("timeline") or {}).get("emigration") is not None:
        out.append(Event("emigration", KIND_ABANDON, None, "timeline.emigration",
                         key_line(config_text, "emigration") if config_text else None, abandon))
    return out


def events(cfg: dict, scene: dict, *, config_text: str | None = None) -> list[Event]:
    """A konfig pusztító eseményei a független igénylistájukkal (a modul leírása szerint)."""
    meta = scene["meta"]
    proj = LocalProjection(meta["center"]["lat"], meta["center"]["lon"])
    tl = Timeline.from_dict(scene["timeline"])
    rows = base_rows(scene["buildings"])
    specs = (cfg.get("timeline") or {}).get("effects", [])
    lines = array_item_lines(config_text, "effects") if config_text else []
    resolved = [resolve(s, proj) for s in specs]
    return [*_claims(resolved, rows, tl, meta.get("water_level", 0.0),
                     lambda idx: (f"timeline.effects[{idx}]",
                                  lines[idx] if idx < len(lines) else None)),
            *_standing(cfg, rows, config_text)]


def prepared_events(cfg: dict, scene: dict) -> list[Event]:
    """Ugyanez a scene.json (az utolsó prepare) effektjeivel – az összevetés alapja."""
    tl = Timeline.from_dict(scene["timeline"])
    rows = base_rows(scene["buildings"])
    return [*_claims(list(tl.effects), rows, tl, scene["meta"].get("water_level", 0.0)),
            *_standing(cfg, rows, None)]


def _splits(row: dict, r) -> bool:
    """A tűzvészben leégő lebontott ház kettéválik-e (scene.burnt_lost_predecessors feltétele)."""
    return r.burn_from is not None and row["year"] < r.burn_from < r.rebuild < row["gone_from"]


def _loser(a: Event, b: Event) -> tuple[Event, Event]:
    """(nyertes, vesztes) a prepare sorrendje szerint (a modul leírása)."""
    order = {KIND_LOST: 0, KIND_FIRE: 1, KIND_FLOOD: 1, KIND_ABANDON: 2, KIND_FRONT: 3}
    if a.kind == b.kind == KIND_FRONT:  # a későbbi front felülírja a korábbit
        return (a, b) if a.rank > b.rank else (b, a)
    if order[a.kind] == order[b.kind] == 1:  # tűz/árvíz: az effektlistában korábbi nyer
        return (a, b) if a.rank < b.rank else (b, a)
    return (a, b) if order[a.kind] < order[b.kind] else (b, a)


def collisions(evts: list[Event]) -> list[Collision]:
    """Az események páronkénti házmetszetei (nem üresek), a vesztes eseménnyel."""
    out = []
    for i, a in enumerate(evts):
        for b in evts[i + 1:]:
            common = a.houses & b.houses
            if {a.kind, b.kind} == {KIND_FIRE, KIND_LOST}:  # a kettéváló ház nem ütközik
                common -= (a if a.kind == KIND_FIRE else b).splittable
            if not common:
                continue
            win, lose = _loser(a, b)
            out.append(Collision(win, lose, frozenset(common)))
    return out


def check(cfg: dict, scene: dict, *, config_text: str | None = None) -> list[Collision]:
    """A konfig és a scene.json minden házütközése; `Collision.new`: a scene.json effektjeivel
    számolva nem áll elő (a prepare óta keletkezett)."""
    before = {c.key for c in collisions(prepared_events(cfg, scene))}
    return [dataclasses.replace(c, new=c.key not in before)
            for c in collisions(events(cfg, scene, config_text=config_text))]


def judge(found: list[Collision], accepted: list[dict]) -> tuple[list[Collision], list[dict]]:
    """(a kivétellel nem fedett ütközések, az elavult kivételek). Egy `plan_check.collisions_
    accepted` elem (`loser`, `winner`, `max`, `reason`) azt az ütközést fedi, amelynek a vesztese
    és a nyertese ez, és legfeljebb `max` házat érint; a semmit nem fedő kivétel elavult."""
    used: set[int] = set()
    open_ = []
    for c in found:
        k = next((k for k, e in enumerate(accepted) if e["loser"] == c.loser.id
                  and e["winner"] == c.winner.id and len(c.houses) <= e["max"]), None)
        if k is None:
            open_.append(c)
        else:
            used.add(k)
    return open_, [e for k, e in enumerate(accepted) if k not in used]


def check_file(config: Path, scene: dict, cfg: dict | None = None) -> list[Collision]:
    """Mint a `check`, a konfigfájl soraival (a validált konfig a `cfg`, alapból load_config)."""
    from .config import load_config

    return check(cfg if cfg is not None else load_config(config), scene,
                 config_text=Path(config).read_text())
