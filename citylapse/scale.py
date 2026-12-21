"""Modern léptékű tömbök legkorábbi hihető éve (k24, #247).

A tulajdonos a k23-as render 1713-as képéről (a Szent János-templom körül): „itt már nagy,
összefüggő épületek láthatóak (balra lent, jobbra fent), amik biztosan nem épültek a 20.
századig”. Az évszám-becslés (proxy) a magtól mért távolságból számol, ezért a városmag mai
iskolái, könyvtára, postája, rendelője 1690–1713-ban álltak. A régi (1700–1850) becsült
állomány alapterületének 99%-a 724 m² alatt van; a kiugrók (2592 m²-es iskola, 2228 m²-es
könyvtár) a mai intézmények és üzletek.

**Ez becslés, nem történeti adat:** a régi térképekből (katonai felmérések) épületenkénti adat
nincs a projektben. A szabály városfüggetlen: az OSM `building=*` fajtája és a lábnyom mérete
(alapterület és a konvex burok területe, ez utóbbi az udvaros U/L tömböt is megfogja) adja a
legkorábbi hihető évet. Kivétel minden nem becsült évű ház (forrásolt `year_overrides`, OSM
`start_date`, lakótelep-ütem), a templom (`style.is_church`) és a konfig műemléke
(`landmarks`): egy ismert régi nagy épületnek forrásolt évszámot kell adni, és akkor marad.
"""

from dataclasses import dataclass

from .hashing import unit_hash
from .osm import signed_area
from .style import is_church

# k25 (#283, a tulajdonos: „a nagy épületek ne 1900-tól jelenjenek meg, hanem 1950-től”): a
# becsült évű nagy tömb minden fajtánál legkorábban ekkor épül (a k24-ben fajtánként 1880–1950
# volt, a 19. század végi középület-hálózat szerint – a filmen 1900 körül nőttek ki)
MODERN_FROM = 1950.0
# fajtacsoportok: (fajták, legkisebb alapterület m²). A k24-ben csoportonként külön határév volt,
# a k25 óta mind MODERN_FROM (Fowler/Google k25 #12); a csoportok a legkisebb alapterület miatt
# maradnak: a kis intézmény vagy bolt (pl. patika egy barokk házban) régi léptékű, a kis garázs
# is modern.
KIND_GROUPS: tuple[tuple[frozenset[str], float], ...] = (
    (frozenset({"school", "kindergarten", "college", "university", "hospital", "clinic",
                "public", "civic", "government", "office", "townhall", "fire_station",
                "courthouse", "prison", "retail", "commercial", "industrial", "warehouse",
                "manufacture", "factory"}), 500.0),
    (frozenset({"garage", "garages", "carport", "parking", "supermarket", "sports_hall",
                "sports_centre", "stadium", "grandstand", "hangar"}), 0.0),
)
# bármely más fajta (yes, house, …): ennél nagyobb alapterület vagy konvex burok modern lépték
GENERIC_AREA_M2 = 900.0
GENERIC_HULL_M2 = 1500.0
# a határév után ennyi év alatt, házanként szórva (ne egy évben nőjön ki minden iskola)
SPREAD_YEARS = 20.0
# ezek a forrásokból jönnek, nem a becslésből: nem tolhatók
ESTIMATED_SOURCES = frozenset({"proxy"})


@dataclass(frozen=True)
class ScaleRules:
    """Városonkénti határévek (a konfig `proxy_years.scale_floors`, a scene.json
    `meta.scale_rules`). Az alapérték a szentendrei (k25): minden nagy tömb 1950-től. Egy
    nagyvárosban a nagy tömb régi is lehet (Sydney: 19. századi raktárak és középületek), a
    magas ház viszont nem: `tall` (legkisebb magasság m, határév, szórás év) párok, a
    legmagasabb illeszkedő nyer (Sydney: 1957-ig ~46 m-es magassági korlát)."""

    modern_from: float = MODERN_FROM
    spread: float = SPREAD_YEARS
    tall: tuple[tuple[float, float, float], ...] = ()

    @classmethod
    def from_dict(cls, d: dict | None) -> "ScaleRules":
        if not d:
            return cls()
        return cls(modern_from=float(d.get("modern_from", MODERN_FROM)),
                   spread=float(d.get("spread", SPREAD_YEARS)),
                   tall=tuple(sorted((tuple(map(float, t)) for t in d.get("tall", [])),
                                     reverse=True)))

    def to_dict(self) -> dict:
        return {"modern_from": self.modern_from, "spread": self.spread,
                "tall": [list(t) for t in self.tall]}


DEFAULT_RULES = ScaleRules()


def convex_hull_area(ring: list[tuple[float, float]]) -> float:
    """A sokszög konvex burkának területe (Andrew-féle monoton lánc)."""
    pts = sorted(set(ring))
    if len(pts) < 3:
        return 0.0

    def cross(o, a, b) -> float:
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower: list = []
    upper: list = []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return abs(signed_area(lower[:-1] + upper[:-1]))


def _floor_and_spread(kind: str, name: str | None, footprint, height: float | None,
                      rules: ScaleRules) -> tuple[float, float] | None:
    if is_church(kind or "", name):
        return None
    if height is not None:
        for min_h, year, spread in rules.tall:  # a legmagasabb küszöbtől lefelé
            if height >= min_h:
                return year, spread
    ring = [tuple(p) for p in footprint]
    area = abs(signed_area(ring))
    for kinds, min_area in KIND_GROUPS:
        if kind in kinds:
            if area >= min_area:
                return rules.modern_from, rules.spread
            break  # a kis intézmény (pl. patika egy barokk házban) a régi lépték
    if area >= GENERIC_AREA_M2 or convex_hull_area(ring) >= GENERIC_HULL_M2:
        return rules.modern_from, rules.spread
    return None


def scale_floor(kind: str, name: str | None, footprint, height: float | None = None,
                rules: ScaleRules = DEFAULT_RULES) -> float | None:
    """A lábnyom fajtája, mérete (és ha a szabály kéri, a magasság) szerinti legkorábbi hihető
    év, vagy None, ha a ház régi léptékű (vagy templom). A szórás nélküli határév; lásd
    `earliest_year`."""
    fs = _floor_and_spread(kind, name, footprint, height, rules)
    return None if fs is None else fs[0]


def landmark_ids(rows: list[dict]) -> frozenset:
    """A műemlék sorok (scene.attach_landmarks `landmark` mezője) azonosítói: a plan_check ezt
    adja `exempt`-ként – a prepare a konfig `landmarks` azonosítóit, mert ott a mező még nincs
    meg (Google k24 #12: eddig a kettő két külön szabály volt az earliest_year-ben)."""
    return frozenset(r["id"] for r in rows if "landmark" in r)


def earliest_year(row: dict, exempt: frozenset = frozenset(),
                  rules: ScaleRules = DEFAULT_RULES) -> tuple[float, float] | None:
    """A jelenet egy házsorának (scene.json `buildings[]`) legkorábbi hihető éve: (határév,
    házanként szórt év – `SPREAD_YEARS`, scene.unit_hash „scale” sóval), vagy None, ha nincs
    korlát: forrásolt év, műemlék (`exempt` azonosító), templom, régi lépték."""
    if row.get("year_source", "proxy") not in ESTIMATED_SOURCES or row["id"] in exempt:
        return None
    # a lejtős telek lábazata (terrain.seat_buildings `plinth`) nem a ház magassága: a prepare
    # és a plan_check ugyanazt a magasságot mérje
    height = None if row.get("height") is None else row["height"] - row.get("plinth", 0.0)
    fs = _floor_and_spread(row.get("kind", "yes"), row.get("name"), row["footprint"],
                           height, rules)
    if fs is None:
        return None
    floor, spread = fs
    return floor, floor + spread * unit_hash("scale", row["id"])


def apply_scale_floors(rows: list[dict], exempt: frozenset = frozenset(),
                       rules: ScaleRules = DEFAULT_RULES) -> int:
    """A modern léptékű, becsült évű ház legkorábban az `earliest_year` évében épül el; a
    korábbi évét erre emeli. Visszaadja az érintett házak számát. A `scene.build_document` a
    népesség szerinti újraosztás (`pace_years`) előtt és után is hívja, mint a városrész-zónákat:
    előtte, hogy a sorrendben hátrébb kerüljön (a helyét a régi állományban kisebb házak töltik
    ki), utána, hogy az újraosztás se hozza vissza."""
    moved = 0
    for r in rows:
        if (ey := earliest_year(r, exempt, rules)) is not None and r["year"] < ey[1]:
            r["year"] = round(ey[1], 2)
            moved += 1
    return moved


def visible_from(row: dict) -> float:
    """A ház kinövésének kezdete (a render a kész év előtt `grow_years`-szel kezdi növeszteni;
    Codex k25 C1: az 1954-ben elkészülő ház 5,78 éves kinövéssel 1948,22-től látszott)."""
    from .timeline import grow_years_of

    return row["year"] - grow_years_of(row)


def apply_visible_floors(rows: list[dict], exempt: frozenset, recap,
                         rules: ScaleRules = DEFAULT_RULES) -> int:
    """A modern léptékű ház kinövése is legkorábban a szórt határévében kezdődik (Codex k25 C1):
    a kész évét a kinövés idejével később teszi, és a `recap` (scene.cap_rise az idővonallal)
    újraszámolja a kinövés idejét – a film idejében korlátozott idő az évvel változik, ezért
    néhány körben, amíg minden ház kinövése a határ után indul. A cap_rise után fut. Visszaadja
    az érintett házak számát."""
    from .timeline import grow_years_of

    moved: set = set()
    for _ in range(5):
        late = [(r, ey) for r in rows if (ey := earliest_year(r, exempt, rules)) is not None
                and visible_from(r) < ey[1] - 1e-6]
        if not late:
            break
        for r, ey in late:
            r["year"] = round(ey[1] + grow_years_of(r) + 0.01, 2)
            moved.add(r["id"])
        recap([r for r, _ in late])
    return len(moved)


def modern_blocks_standing(rows: list[dict], exempt: frozenset = frozenset(),
                           *, tolerance: float = 0.5,
                           rules: ScaleRules = DEFAULT_RULES) -> list[tuple[dict, float]]:
    """A határévük (szórás nélkül) előtt látszó – kinövő vagy kész – modern léptékű, becsült
    évű házak (Codex k25 C1: a kinövés kezdete, `visible_from`): (sor, határév) párok; a
    plan_check ezt jelzi. Évtől független, a teljes jelenetre."""
    out = []
    for r in rows:
        ey = earliest_year(r, exempt, rules)
        if ey is not None and visible_from(r) < ey[0] - tolerance:
            out.append((r, ey[0]))
    return out
