"""A hang ellenőrzései (#447): a hangterv (zene- és effektáttűnések, lehalkítás) és az
események időzítése a kamerához és a hanghoz.
"""

import math

from ..audio import plan_cues
from ..rail import train_frames
from .core import Plan, _clock, landmark_growth, segment_speeds

# 10 s; 9. kör: 12 s; a tulajdonos, #52: 15–18 s, hogy nyugisabb legyen)
# --- a hang ---
MIN_MUSIC_FADE_S = 3.0
MIN_OPENING_FADE_S = 2.0  # a film elején induló zene felúszása (kritika-k8 P3-10: 13 LU-s ugrás)
MIN_SFX_FADE_IN_S, MIN_SFX_FADE_OUT_S = 0.3, 0.8


# --- hang ---

# a zene lehalkításának meredeksége (dB/s): a lágy ív csúcsa ~5,4, a 6. körös lépcső végtelen volt
MAX_DUCK_DB_PER_S = 8.0


def duck_slope(ducks: "list", total: float,
               step: float = 0.05) -> tuple[float, float]:
    """(idő, legnagyobb meredekség dB/s) a zene lehalkítási görbéjén (audio.duck_gain)."""
    from ..audio import duck_gain

    code = compile(duck_gain(ducks), "duck_gain", "eval")  # egyszer (a kifejezés saját)
    env = {"__builtins__": {}, "clip": lambda x, a, b: min(max(x, a), b), "max": max,
           "min": min, "pow": pow}

    def db(t: float) -> float:
        return 20 * math.log10(max(eval(code, {**env, "t": t}), 1e-9))  # noqa: S307
    worst, at, prev = 0.0, 0.0, db(0.0)
    for k in range(1, int(total / step) + 1):
        cur = db(k * step)
        if abs(cur - prev) / step > worst:
            worst, at = abs(cur - prev) / step, k * step
        prev = cur
    return at, worst


def check_audio_plan(plan: Plan, audio: dict | None) -> list[str]:
    """Az áttűnések elég hosszúak (a tulajdonos: „túl darabosan halkulnak el dolgok”), a zene
    lehalkítása lágy ív (nem lépcső), és egy hang sem lóg túl a filmen."""
    if not audio:
        return []
    out = []
    from ..audio import duck_windows, photo_duck_windows
    cues_all = plan_cues(audio, plan.timeline)
    # a fotókártyák alatti lehalkítás is (#186: eddig csak az effekteké számított)
    at, slope = duck_slope(sorted(duck_windows(cues_all) + photo_duck_windows(plan.timeline)),
                           plan.timeline.duration_s)
    if slope > MAX_DUCK_DB_PER_S:
        out.append(f"a zene lehalkítása {at:.1f} s-nál {slope:.1f} dB/s meredek (legfeljebb "
                   f"{MAX_DUCK_DB_PER_S})")
    total = plan.timeline.duration_s
    for c in plan_cues(audio, plan.timeline):
        if c.kind == "music":
            fades = [x for x in (c.fade_in, c.fade_out) if x]
            if c.start > 0 and min(fades, default=0) < MIN_MUSIC_FADE_S:
                out.append(f"zene {c.file}: túl rövid áttűnés ({min(fades):.1f} s)")
            # kritika-k8 P3-10: 13 LU-s ugrás; a körbefutó sávnál (`audio.loop`, TikTok-k2 #268) a
            # nyitás a záró hang folytatása, ott a vágás két oldalát a tools/audio_check.py méri
            if c.start == 0 and c.fade_in < MIN_OPENING_FADE_S and not audio.get("loop"):
                out.append(f"zene {c.file}: a nyitó felúszás {c.fade_in:.1f} s (legalább "
                           f"{MIN_OPENING_FADE_S:g})")
        if c.kind == "sfx":
            if c.fade_in < MIN_SFX_FADE_IN_S or c.fade_out < MIN_SFX_FADE_OUT_S:
                out.append(f"effekt {c.file} {c.start:.1f} s-nál: hirtelen be- vagy kiúszás "
                           f"({c.fade_in:.1f} / {c.fade_out:.1f} s)")
            if c.end > total + 0.01:
                out.append(f"effekt {c.file}: a film vége ({total:.1f} s) után ér véget")
    return out


# --- időzítés a kamerához és a hanghoz ---

STILL_REL = 0.12  # „áll a kamera”: a látszó sebesség ez alatt (1/s)
MAX_SYNC_S = 0.35  # a hang és a látvány eltérése legfeljebb ennyi


def check_timing(plan: Plan, cfg: dict) -> list[str]:
    """A műemlék kinövése és az esemény csúcsa a kamera megállása alatt történik (nem
    utazás közben), és a hozzá tartozó hang a látvánnyal együtt szól."""
    tl, fps, out = plan.timeline, plan.timeline.fps, []
    speed = segment_speeds(plan)  # a vágás kockája nem mozgás
    growth = landmark_growth(plan)

    def moving(a: float, b: float) -> float:
        return max((speed.get(f, 0.0) for f in range(round(a), round(b) + 1)), default=0.0)
    for lm in cfg.get("landmarks", []):
        ch = lm.get("chapter")
        if ch is None or ch not in {cap.year for cap in tl.captions}:
            continue
        if (years := growth.get(lm["osm_id"])) is None:
            continue
        a, b = tl.frame_at(years[0]), tl.frame_at(years[1])  # a sor saját kinövése
        if (v := moving(a, b)) > STILL_REL:
            out.append(f"{_clock(plan, a)}: a(z) {lm.get('_name', lm['osm_id'])} kinövése alatt "
                       f"mozog a kamera ({v:.2f} 1/s)")
    for e in tl.effects:
        if not tl.keys[0][1] <= e.year <= tl.keys[-1][1]:
            continue
        if e.kind in ("structure", "marsh"):  # Sydney k2: évekig épül (az operaház 14 évig),
            continue  # a kamera közben máshol jár; a kész szerkezetet a check_events_in_frame
            # nézi; #425: a mocsár lecsapolása 69 évig tart, nincs csúcsa
        start, end = tl.effect_frames(e)
        peak = start + 0.5 * (min(end, start + (tl.caption_seconds or 4.0) * fps) - start)
        if (v := speed.get(round(peak), 0.0)) > STILL_REL:
            out.append(f"{_clock(plan, peak)}: a(z) {e.kind} ({e.year:.0f}) csúcsán mozog a "
                       f"kamera ({v:.2f} 1/s)")
    out += _sound_sync(plan, cfg)
    return out


def _sound_sync(plan: Plan, cfg: dict) -> list[str]:
    """A harang a műemlék elkészültekor, a gőzsíp a beérkezés előtt ARRIVAL_LEAD_S-sel, az
    effekt hangja az effekttel indul; két hangos effekt nem szól egymásra."""
    from ..audio import ARRIVAL_LEAD_S
    from ..timeline import LANDMARK_BUILD_AT

    tl, out = plan.timeline, []
    audio = cfg.get("audio")
    if not audio:
        return out
    cues = [c for c in plan_cues(audio, tl) if c.kind == "sfx"]
    specs = audio.get("sfx", [])
    for spec, cue in zip(specs, cues, strict=False):
        y = spec.get("year")
        if spec.get("at") == "grow_end":
            want = tl.film_seconds(y + LANDMARK_BUILD_AT)
        elif spec.get("at") == "arrival":
            net = next((n for n in plan.data.get("networks", []) if n["year"] == y), None)
            if net is None:
                continue
            want = tl.seconds_at(train_frames(tl, y)[-1]) - ARRIVAL_LEAD_S
        else:
            continue
        if abs(cue.start - want) > MAX_SYNC_S:
            out.append(f"hang {spec['file']} ({y}): {cue.start:.2f} s-nál szól, a látvány "
                       f"{want:.2f} s-nál")
    loud = sorted((c for c in cues if c.gain_db > -6.0), key=lambda c: c.start)
    for a, b in zip(loud, loud[1:], strict=False):
        if b.start < a.end - a.fade_out:
            out.append(f"hangos effektek egymásra szólnak: {a.file} ({a.start:.1f} s) és "
                       f"{b.file} ({b.start:.1f} s)")
    return out
