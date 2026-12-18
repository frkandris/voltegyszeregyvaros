"""A HÉV-szerelvény útja és menetrendje (tiszta Python): a pálya vonala a végállomásig, a
szerelvény indulása és beérkezése, és a mozdony helye képkockánként. A Blender
(blender/scenekit/effects.py) ebből kulcsolja a szerelvényt, a render előtti ellenőrzés
(citylapse.plan_check) ebből nézi, hogy a kamera látja-e."""

import math

from .camera_plan import ARRIVE_LEAD_S
from .geo import point_along, route_to
from .timeline import TRAIN_ARRIVE, Timeline

# k22 (Fowler k21 #5): a kamera megérkezésével közös, nem kézi másolat
TRAIN_LEAD_S = ARRIVE_LEAD_S  # a kamera megérkezésekor indul, félidőben beér
# (TRAIN_ARRIVE); k21 (kritika-k21 P2-5): 0 → 1,75 s – a cím alatt már a kép belsejében fut, a
# befutást a kép alsó széléről nem a HUD mellett, a fejezetcím első másodperceiben látjuk
# (a kamera a fejezet CAMERA_HOLD_FRACTION részéig marad, a beérkezés is látszik; Codex #5)
# a szerelvény (9. kör, a tulajdonos: „a hévnek legyen több kocsija”; docs/kutatas-k9-hev.md:
# gőz-tramway kb. 5,5 m + 2, csúcsidőben 3 kéttengelyes kocsi, kb. 8 m) kb. kétszeres méretben
# (7. kör, a nézők: „akkora, mint egy ház”; a valódi HÉV-kocsi kb. 3 m széles, 3,5 m magas)
TRAIN_LOCO_M, TRAIN_COACH_M, TRAIN_COACHES, TRAIN_GAP_M = 11.0, 16.0, 3, 2.0
TRAIN_SIZE_M = (6.5, TRAIN_LOCO_M + TRAIN_COACHES * (TRAIN_COACH_M + TRAIN_GAP_M), 6.0)
# (szélesség, hossz a mozdonnyal és a kocsikkal, magasság)


def train_coaches(net: dict | None = None) -> int:
    """A hálózat szerelvényének kocsiszáma (Szfv k16, #544: a fővonali vonat a `coaches`-szal
    hosszabb; alapból a HÉV TRAIN_COACHES-e)."""
    return int((net or {}).get("coaches", TRAIN_COACHES))


def train_length(net: dict | None = None) -> float:
    """A szerelvény hossza a mozdonnyal és a kocsikkal (TRAIN_SIZE_M[1] az alapértékkel)."""
    return TRAIN_LOCO_M + train_coaches(net) * (TRAIN_COACH_M + TRAIN_GAP_M)


def train_vehicles(coaches: int = TRAIN_COACHES) -> list[tuple[float, float]]:
    """A járművek (hossz, a közepük távolsága a vonat elejétől) a mozdonytól hátrafelé."""
    out, front = [(TRAIN_LOCO_M, TRAIN_LOCO_M / 2)], TRAIN_LOCO_M
    for _ in range(coaches):
        front += TRAIN_GAP_M
        out.append((TRAIN_COACH_M, front + TRAIN_COACH_M / 2))
        front += TRAIN_COACH_M
    return out


TRAIN_RUN_M = 500.0  # a szerelvény útja a végállomásig (7. kör: csak az utolsó szakasz,
# a kép közepén, nyugodt tempóban; korábban a teljes vonalon száguldott át; 9. kör: 480 m-ről
# 390-re – rövidebben a képen belül „pattant” elő, hosszabban alul sokáig kilógott; k21, P2-5:
# 500 m menet közben, lassulva – a kép alsó széle alól a cím kezdetére a kép belső 60%-ába ér)


def train_ease(u: float) -> float:
    """A menet aránya (0..1) az idő arányában: menet közben fut be a képbe, és lassulva áll meg
    a végállomáson (k21, kritika-k21 P2-5: a lágy indulással a cím első másodperceit a kép
    szélén, a HUD mellett töltötte)."""
    u = min(max(u, 0.0), 1.0)
    return 1.0 - (1.0 - u) ** 3


def train_line(net: dict, shots: list[dict]) -> list[tuple[float, float]]:
    """A hálózat (`lines`) útvonala a végállomásig (`terminus`, vagy a fejezet célpontja)."""
    shot = next((sh for sh in shots if sh["year"] == net["year"]), None)
    goal = tuple(net["terminus"]) if "terminus" in net else \
        ((shot["x"], shot["y"]) if shot else (0.0, 0.0))
    line = route_to(net["lines"], goal)
    if "terminus" in net and math.dist(line[-1], goal) > 1.0:
        line = [*line, goal]  # a pálya a végállomásig fut (a kitérőket a vonal nem tartalmazza)
    return line


def line_length(line) -> float:
    return sum(math.dist(a, b) for a, b in zip(line, line[1:], strict=False))


TRAIN_TRACK_TOL_M = 1.0  # a szerelvény útja ennyire térhet el a vágányoktól (k25, #281)


def train_samples(line, step: float = 5.0, length: float = TRAIN_SIZE_M[1]
                  ) -> list[tuple[float, float]]:
    """A szerelvény útjának (az utolsó TRAIN_RUN_M és a szerelvény hossza) pontjai `step`
    méterenként, a végpont is (Fowler/Google k25 #3: a train_off_track és a tools/rail_offset.py
    közös mintavétele)."""
    total = line_length(line)
    d, out = max(total - TRAIN_RUN_M - length, 0.0), []
    while True:
        out.append(point_along(list(line), min(d, total))[0])
        if d >= total:
            return out
        d += step


def train_off_track(net: dict, shots: list[dict], step: float = 5.0) -> float:
    """A szerelvény útjának (train_samples) legnagyobb távolsága a festett vágányoktól (a
    scene.json `networks[].tracks`-e: az útréteg által rajzolt, nem mellék OSM-vágányok; nélküle
    végtelen). k25 (#281, a tulajdonos: „a hév nem a sínen érkezik”): a k24-es filmben a
    szerelvény 575 m-en a vágányok mellett 2–17 m-rel futott. Codex k25 C2: nem a `lines`-hoz
    mér, amiből maga a pálya is készül – egy párhuzamos eltolást az nem venne észre."""
    from .geo import SegmentIndex

    if not net.get("tracks"):
        return math.inf
    index = SegmentIndex([[tuple(p) for p in ln] for ln in net["tracks"]], cell=20.0)
    offs = [index.distance(p, 100.0)
            for p in train_samples(train_line(net, shots), step, train_length(net))]
    return max(math.inf if off is None else off for off in offs)


def train_frames(timeline: Timeline, year: float) -> range:
    """A szerelvény útja: TRAIN_LEAD_S-mal a fejezetcím előtt indul (a kamera ekkor áll meg),
    és a fejezet TRAIN_ARRIVE részénél fut be a végállomásra – a néző végigköveti (kritika-7)."""
    start = timeline.frame_at(year)
    cap = timeline.visible_caption(year)  # k22 (Google k21 #9): mint a check_train_in_frame
    window = (timeline.caption_window(cap)[1] - start) if cap else 4 * timeline.fps
    first = max(round(start - TRAIN_LEAD_S * timeline.fps), timeline.frame_start)
    return range(first, min(round(start + TRAIN_ARRIVE * window), timeline.frame_end) + 1)


def train_distance(line, frames: range, frame: int, length: float) -> float:
    """A szerelvény végének távolsága a vonal elejétől a képkockán: menet közben indul, és
    fékezve TRAIN_RUN_M utat tesz meg (train_ease), a mozdony orra a végállomásnál áll meg."""
    end = max(line_length(line) - length, 0.0)
    begin = max(end - TRAIN_RUN_M, 0.0)
    u = train_ease((frame - frames[0]) / max(len(frames) - 1, 1))
    return begin + (end - begin) * u


def train_head(line, frames: range, frame: int, length: float) -> tuple[float, float]:
    """A mozdony orrának helye a képkockán."""
    return point_along(list(line), train_distance(line, frames, frame, length) + length)[0]


# a végállomás-épület (a Blender effects.build_station és a címke is innen): nagyított, 400 m-ről
# is ház; a pálya mellett ennyivel oldalra – a menetirányból nézve jobbra (k24, #249, a tulajdonos:
# „a hévállomás a másik oldalán legyen a sínnek (a valóságban ott van)”; a k7 óta balra állt)
STATION_SIZE_M = (14.0, 40.0, 9.0)  # szélesség, hossz, magasság
STATION_OFFSET_M = 13.0
STATION_ROOF_SHARE = 0.45  # a nyeregtető gerince a fal fölött a magasság ennyiszerese


def station_pose(line) -> tuple[tuple[float, float], float]:
    """A végállomás-épület közepe és iránya (fok): a vonal végén, a pálya mellett."""
    length = STATION_SIZE_M[1]
    (x, y), heading = point_along(list(line), line_length(line) - length / 2)
    side = math.radians(heading + 90)
    return (x + STATION_OFFSET_M * math.sin(side), y + STATION_OFFSET_M * math.cos(side)), heading


def station_label_anchor(net: dict, shots: list[dict]) -> tuple[float, float, float]:
    """A végállomás címkéjének helye és talppontja (a tető gerince a talaj fölött; issue #23: a
    címke tűje a földbe állt, az állomásépületbe kell)."""
    (x, y), _heading = station_pose(train_line(net, shots))
    return x, y, STATION_SIZE_M[2] * (1.0 + STATION_ROOF_SHARE)


TRAIN_EXIT_MARGIN = 0.02  # a kép szélétől ennyire (képarányban) már „kint” van


def train_hide_frame(point, keys, after: int, *, lens_mm: float, aspect: float) -> int:
    """A szerelvény eltűnésének kockája (k18, #117, a tulajdonos: „a hév ne tűnjön el, majd
    amikor elforgott a kamera, akkor”): az `after` (a kiemelés vége) utáni első kameraállás, ahol a
    pont (a végállomásnál álló szerelvény) már nincs a képen; ha végig látszik, az utolsó utáni
    kocka (a renderelt tartományon belül sosem tűnik el – Codex k18 #5). A Blender
    (effects.build_train) használja."""
    from .screen_motion import project

    m = TRAIN_EXIT_MARGIN
    later = [k for k in sorted(keys, key=lambda k: k.frame) if k.frame >= after]
    for k in later:
        q = project(k, point, lens_mm=lens_mm, aspect=aspect)
        if q is None or not (-m <= q[0] <= 1 + m and -m <= q[1] <= 1 + m):
            return k.frame
    return later[-1].frame + 1 if later else after
