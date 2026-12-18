"""Fejezet-kiemelés: amire a kamera a fejezetnél néz (a felvétel célpontja), az a fejezet
ideje alatt felizzik (és a talajon fénygyűrű fut szét) – így minden fejezetnél történik
valami a képen, nem csak a felirat változik (kritika-1)."""

import math

from .geo import centroid
from .style import is_church
from .timeline import Timeline

FOCUS_KIND_RADIUS_M = 300.0  # `focus_kind`: ennyi méteren belül izzik az adott típus
FOCUS_SLOTS = 5  # ennyi külön izzási ablak fér egy épületre (a Grow nodes ennyit olvas; k28
# review, Codex P2: 3 → 5 – a hosszú film szürkítő templomképein a Keresztelőnek 4 ablaka van)
NEVER_WINDOW = (-1.0e6, -1.0e6)  # üres hely: sosem izzik


def focus_centre(shot: dict) -> tuple[float, float]:
    """A felvétel kiemelt csoportjának közepe: a `focus` pont (9. kör: a két lakótelep közös
    képe), különben a célpont. A kinövés (scene.grow_in_chapter), az izzás és a render előtti
    ellenőrzés is ezt használja."""
    return shot.get("focus_x", shot["x"]), shot.get("focus_y", shot["y"])


def matches_focus_kind(row: dict, kind: str) -> bool:
    """A ház a `focus_kind` típusú kiemelés tagja-e: a „church” a templomféléket mind
    (style.is_church: székesegyház, kápolna is; TikTok-k7 3. review, GR3-1: a Belgrád
    székesegyház `cathedral`, nem izzott), más típus pontosan egyezik."""
    if kind == "church":
        return is_church(row.get("kind", "yes"), row.get("name"))
    return row.get("kind") == kind


def focus_window(shot: dict, cap, tl: Timeline) -> tuple[float, float]:
    """A fejezet kiemelésének (izzás, szürkítés) ablaka kockában: a címablak, a `focus_until`
    (év) mellett úgy nyújtva, hogy a kiúszás (GLOW_RAMP[1]) csak annak kockája után induljon –
    TikTok-k7 3. review (GR3-1, CR3-2, #321): a templomkép kiemelése a szakasz utolsó elért
    templomának kész évéig tart (a Belgrád a cím vége után nő ki, közben a szürkítés leúszott)."""
    a, b = tl.caption_window(cap)
    if (until := shot.get("focus_until")) is not None:
        b = max(b, tl.frame_at(until) + GLOW_RAMP[1])
    return a, b


def focus_windows(rows: list[dict], shots: list[dict], tl: Timeline
                  ) -> dict[int, list[tuple[float, float]]]:
    """Épület-azonosító → az izzási ablakai időrendben, mindegyik (első, utolsó utáni)
    képkocka: a név szerint megadott fejezet-célpont (`focus_id`, scene.resolve_shots) a
    fejezetcím idejére – csak maga az épület, a szomszédai nem (kritika-2); vagy a
    `focus_kind` típusú épületek a célpont `focus_radius` körzetében (lakótelep). Ha két fejezet
    ugyanazt a házat mutatja, kétszer izzik, köztük nem."""
    caps = {c.year: c for c in tl.captions}
    ids = {r["id"] for r in rows}
    out: dict[int, list[tuple[float, float]]] = {}
    for s in shots:
        if s["year"] not in caps:
            continue
        window = focus_window(s, caps[s["year"]], tl)
        targets = {s["focus_id"]} & ids if "focus_id" in s else set()
        if kind := s.get("focus_kind"):  # pl. a lakótelep panelházai (kritika-4)
            reach = s.get("focus_radius", FOCUS_KIND_RADIUS_M)
            targets |= {r["id"] for r in rows if matches_focus_kind(r, kind)
                        and math.dist(centroid([tuple(p) for p in r["footprint"]]),
                                      focus_centre(s)) <= reach}
        for rid in targets:
            out.setdefault(rid, []).append(window)
    for cap in tl.captions:  # „AMI MA IS ÁLL” zárókép (konkurencia-kritika 1.)
        if cap.heritage:
            start, end = tl.caption_window(cap)  # a film végén is teljes fénnyel álljon
            for rid in heritage_ids(rows):
                out.setdefault(rid, []).append((start, end + tl.fps))
    return {rid: sorted(ws) for rid, ws in out.items()}


HERITAGE_BEFORE = 1850  # ennél régebbi, ma is álló épületek izzanak a záróképen
HERITAGE_SOURCES = frozenset({"osm", "forrás"})  # = scene.SOURCED_YEARS: nem becsült évszám


def heritage_ids(rows: list[dict], before: int = HERITAGE_BEFORE) -> set[int]:
    """A ma is álló régi épületek: forrásolt évszámú vagy templom, `before` előtt épült, és
    nem pusztult el közben (az újraépített ház már nem az eredeti). A becsült évű lakóházak
    nem: a proxy-évszám nem bizonyítja, hogy a ház régi."""
    return {r["id"] for r in rows
            if r["year"] < before and "gone_from" not in r
            and (r.get("year_source") in HERITAGE_SOURCES
                 or is_church(r.get("kind", "yes"), r.get("name")))}


# arXiv-k5 A1 (Look here!, Deep Saliency Prior): a téma körül a többi ház fakul;
# kritika-k6 P2-11: 0,3-nál 1710-ben csak −3% volt
FOCUS_BG_FADE = 0.5
FOCUS_BG_RAMP = 12  # képkocka: be- és kiúszás


def background_fade_keys(windows: list[tuple[float, float]], *, fade: float = FOCUS_BG_FADE,
                         ramp: int = FOCUS_BG_RAMP) -> list[tuple[int, float]]:
    """A HeritageFade kulcsai a fókuszablakok uniójára: a kiemelt téma alatt a háttér
    `fade`-ig szürkül (a nem izzó házak), utána vissza. Az átfedő vagy egymáshoz `2·ramp`
    kockánál közelebbi ablakok összeolvadnak (ne villogjon)."""
    merged: list[list[float]] = []
    for a, b in sorted(windows):
        if merged and a <= merged[-1][1] + 2 * ramp:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    keys = []
    for a, b in merged:
        a, b = round(a), max(round(b), round(a) + 2 * ramp)
        keys += [(a, 0.0), (a + ramp, fade), (b - ramp, fade), (b, 0.0)]
    return keys


GLOW_RAMP = (12, 18)  # képkocka: a kiemelt házak izzásának be- és kiúszása (scenekit.buildings)
DESATURATE_REST_DEFAULT = 1.0  # `desaturate_rest: true`: teljesen szürkeárnyalatos a többi rész


def desaturate_strength(shot: dict) -> float:
    """A felvétel `desaturate_rest` mezője erősségként (0..1): true → DESATURATE_REST_DEFAULT,
    szám → önmaga, hiányzó vagy false → 0."""
    value = shot.get("desaturate_rest", False)
    if value is True:
        return DESATURATE_REST_DEFAULT
    return float(value) if value else 0.0


def structure_desaturation_keys(shots: list[dict], tl: Timeline, index: int
                                ) -> list[tuple[int, float]]:
    """Szfv k17 (#565): a SceneDesat kulcsai az `index`-edik effekt (szerkezet) saját anyagaira – a
    rá mutató felvétel (`focus_effect`) alatt színes marad, más kiemelés alatt szürkül, mint a kép
    többi része."""
    others = [s for s in shots if s.get("focus_effect") != index]
    return desaturation_keys(others, tl) or [(tl.frame_start, 0.0)]


def desaturation_keys(shots: list[dict], tl: Timeline, *, ramp: tuple[int, int] = GLOW_RAMP
                      ) -> list[tuple[int, float]]:
    """k24 (#251, a tulajdonos: „a művésztelep most nem annyira különül el, lehet a kép
    fennmaradó része szürkeárnyalatossá válhatna”): a SceneDesat kulcsai. A `desaturate_rest`
    felvételű fejezet kiemelésének ablakában (focus_window: a címablak, a `focus_until`-lal
    nyújtva; = a kiemelt házak izzási ablaka, focus_windows) a kép
    többi része – a nem izzó házak, a terep, az utak, a víz, a fák – az erősségig szürkül, az
    izzással együtt úszik be (`ramp[0]`) és ki (`ramp[1]`); máskor 0. Google k24 #13: az
    egymást átfedő vagy érintő ablakok (két szomszédos `desaturate_rest`-es fejezet) a
    trapézok felső burkolóját adják, kockánként rendezett, egyedi kulcsokkal (eddig ütköző,
    rendezetlen kulcsok jöttek)."""
    caps = {c.year: c for c in tl.captions}
    traps: list[tuple[int, int, float]] = []
    for s in sorted(shots, key=lambda s: s["year"]):
        if (strength := desaturate_strength(s)) <= 0 or s["year"] not in caps:
            continue
        a, b = focus_window(s, caps[s["year"]], tl)
        a = round(a)
        traps.append((a, max(round(b), a + sum(ramp)), strength))
    if not traps:
        return []

    def value(f: int) -> float:
        return max(min((f - a) / ramp[0], (b - f) / ramp[1], 1.0) * v if a <= f <= b else 0.0
                   for a, b, v in traps)

    lo, hi = min(t[0] for t in traps), max(t[1] for t in traps)
    pts = [(f, value(f)) for f in range(lo, hi + 1)]
    # a lineáris kulcsok közti, egy egyenesre eső kockák elhagyhatók
    keys = [pts[0]]
    for prev, cur, nxt in zip(pts, pts[1:], pts[2:], strict=False):
        if abs((cur[1] - prev[1]) - (nxt[1] - cur[1])) > 1e-9:
            keys.append(cur)
    keys.append(pts[-1])
    return [(f, round(v, 6)) for f, v in keys]


def focus_slots(windows: list[tuple[float, float]], n: int = FOCUS_SLOTS
                ) -> list[tuple[float, float]]:
    """Pontosan n ablak a Grow nodes attribútumaihoz: az első n, a hiány NEVER_WINDOW."""
    return (list(windows) + [NEVER_WINDOW] * n)[:n]


def ring_keys(n: int, step: int = 2) -> list[int]:
    """A fénygyűrű kulcskockái a kezdethez képest: egy rejtett kulcs előtte (-1), aztán
    minden step-edik kocka, és mindig az utolsó (n), ahol az átlátszóság pontosan 0 –
    különben páratlan hossznál halványan ott maradna."""
    return [-1, *range(0, n, step), n]
