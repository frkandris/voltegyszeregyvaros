"""A tempóőrök (Szfv k17, #572, #570; docs/kutatas-szekesfehervar-k17-tempo.md): lassú
odafordulás, új kép nélküli szakasz, a tűzesetek száma és a nagytotál gyakorisága. Városonként a
`plan_check` kulcsaival kapcsolhatók be (config.PLAN_CHECK_LIMITS), alapból egyik sem mér.

A mérés a tools/camera_tempo.py-jal közös (citylapse.tempo), a film kockáin: a nyitó ereszkedés és
a záró visszatekerés nem számít."""

from ..config import pc_limit
from ..tempo import NEW_DEG, NEW_RATIO, NEW_SHIFT, Pose, Turn, new_images, pose, turns
from .core import Plan, _clock, segment_plans

SLOW_TURN_MIN_DEG = 15.0  # ennél kisebb elfordulás nem odafordulás
WIDE_TURN_DEG, WIDE_TURN_DEG_S = 30.0, 10.0  # a nagyobb fordulás átlaga legalább ennyi °/s


def slow_turns(poses: list[Pose], fps: float, max_s: float) -> list[Turn]:
    """A lassú odafordulások: legalább SLOW_TURN_MIN_DEG egy irányba `max_s`-nál hosszabban, vagy
    WIDE_TURN_DEG-nál több WIDE_TURN_DEG_S átlag alatt."""
    return [t for t in turns(poses, fps)
            if (t.degrees >= SLOW_TURN_MIN_DEG and t.seconds(fps) > max_s)
            or (t.degrees > WIDE_TURN_DEG and t.degrees / t.seconds(fps) < WIDE_TURN_DEG_S)]


def _gaps(stops: list[int], fps: float, max_s: float) -> list[tuple[int, int]]:
    return [(a, b) for a, b in zip(stops, stops[1:], strict=False) if (b - a) / fps > max_s]


def new_image_gaps(poses: list[Pose], fps: float, max_s: float) -> list[tuple[int, int]]:
    """A `max_s`-nál hosszabb szakaszok (első, utolsó kocka) két új kép közt; a film eleje és vége
    is határ."""
    return _gaps([0, *new_images(poses), len(poses) - 1], fps, max_s)


def wide_gaps(poses: list[Pose], fps: float, max_s: float, min_m: float
              ) -> list[tuple[int, int]]:
    """A `max_s`-nál hosszabb szakaszok két nagytotál (legalább `min_m` m-es kameratávolság)
    közt; a film eleje és vége is nagytotálnak számít."""
    wide = [i for i, p in enumerate(poses) if p[2] >= min_m]
    return _gaps([0, *wide, len(poses) - 1], fps, max_s)


def fire_chapters(timeline) -> list[int]:
    """A tűzesetek évei: a `fire` effektek és a házakat gyújtó seregek. A 20. századi front
    (war.has_tanks) tüze a nyílhoz tartozik, a menetoszlop nem gyújt."""
    from ..war import burning_fronts, has_tanks

    lo, hi = timeline.keys[0][1], timeline.keys[-1][1]
    return sorted({e.year for e in timeline.effects if e.kind == "fire" and lo <= e.year <= hi}
                  | {e.year for _i, e in burning_fronts(timeline) if not has_tanks(e)})


def _film(plan: Plan) -> tuple[list[int], list[Pose]]:
    """A film kockái a pályán (a nyitás és a saját záró visszatekerés nélkül) és a pózaik."""
    tl, track = plan.timeline, plan.track
    frames = [f for f in range(tl.frame_start, tl.frame_end + 1) if f in track]
    return frames, [pose(track[f]) for f in frames]


def check_slow_turns(plan: Plan, cfg: dict | None = None) -> list[str]:
    """#572 (rendező: „van több ilyen »lassan odaforgunk«”): `plan_check.slow_turn_max_s`."""
    if (max_s := pc_limit(cfg, "slow_turn_max_s")) is None:
        return []
    out = []
    for sub in segment_plans(plan):  # a vágáson át nem fordulás
        frames, poses = _film(sub)
        for t in slow_turns(poses, plan.timeline.fps, max_s) if poses else []:
            s = t.seconds(plan.timeline.fps)
            out.append(f"{_clock(plan, frames[t.start])}–{_clock(plan, frames[t.end])}: lassú "
                       f"odafordulás, {t.degrees:.0f}° {s:.1f} s alatt ({t.degrees / s:.1f} °/s; "
                       f"≥{SLOW_TURN_MIN_DEG:g}° legfeljebb {max_s:g} s, "
                       f">{WIDE_TURN_DEG:g}° legalább {WIDE_TURN_DEG_S:g} °/s; a két felvétel "
                       "heading-je vagy a köztük lévő idő)")
    return out


def check_new_images(plan: Plan, cfg: dict | None = None) -> list[str]:
    """#572: `plan_check.new_image_max_gap_s`."""
    if (max_s := pc_limit(cfg, "new_image_max_gap_s")) is None:
        return []
    (frames, poses), fps = _film(plan), plan.timeline.fps
    new = (f"{NEW_DEG:g}° fordulás, {NEW_RATIO:g}× távolság vagy {NEW_SHIFT:g} távolságnyi út"
           ).replace(".", ",")
    return [f"{_clock(plan, frames[a])}–{_clock(plan, frames[b])}: {(b - a) / fps:.1f} s új kép "
            f"nélkül (legfeljebb {max_s:g}; új kép: {new}; rövidebb "
            "dwell_seconds vagy közbenső felvétel)"
            for a, b in new_image_gaps(poses, fps, max_s)]


def check_fire_chapters(plan: Plan, cfg: dict | None = None) -> list[str]:
    """#570 (egyetlen tűz a filmben): `plan_check.fire_chapters_max`."""
    if (most := pc_limit(cfg, "fire_chapters_max")) is None:
        return []
    years = fire_chapters(plan.timeline)
    if len(years) <= most:
        return []
    return [f"{len(years)} tűzeset ({', '.join(f'{y:.0f}' for y in years)}; legfeljebb {most:g}): "
            "vedd ki a fire effektet, vagy adj a seregnek `column`-t (az nem gyújt)"]


def check_wide_gaps(plan: Plan, cfg: dict | None = None) -> list[str]:
    """#572 (a nagytotál gyakorisága): `plan_check.wide_gap_max_s`, `wide_min_m`."""
    if (max_s := pc_limit(cfg, "wide_gap_max_s")) is None:
        return []
    (frames, poses), fps = _film(plan), plan.timeline.fps
    min_m = pc_limit(cfg, "wide_min_m")
    return [f"{_clock(plan, frames[a])}–{_clock(plan, frames[b])}: {(b - a) / fps:.0f} s "
            f"nagytotál nélkül (legfeljebb {max_s:g}; nagytotál ≥{min_m:g} m-ről)"
            for a, b in wide_gaps(poses, fps, max_s, min_m)]
