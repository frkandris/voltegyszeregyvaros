"""Render előtti hangellenőrzés (9. kör, a tulajdonos: „hangot tudsz render nélkül is tesztelni
itt a tervtesztek során”): a kész videó hangsávját videó nélkül keveri le, és ugyanazokkal a
mérésekkel vizsgálja, mint a render utáni tools/check_render.py.

Mit csinál: a data/<név>/scene.json, post.json és audio.json alapján a scripts/compose.py-val
azonos elrendezésben (nyitás, film, epilógus) és azonos ffmpeg-gráffal (compose.audio_graph)
WAV-ba keveri a teljes hangsávot (kb. fél perc), majd megméri: integrált hangosság (−14 ± 1 LUFS),
valódi csúcs (≤ −1 dBTP), hirtelen elhalkulás, hirtelen felhangosodás, hosszú mélypont, csend, az
effektek néma eleje, hirtelen belépése (#186) és kilépése (k21), a film végének hangossága
(k21), és (k14, #65) ha a hangsáv kéri, a film végének crescendója.
Az időpontokat a kész videó idejében és a film (fejezetek) idejében is kiírja.
Bemenet: a konfiguráció (a hangfájlok a data/raw/<név>/audio alatt, ahogy a prepare_scene letölti).
Futtatás (Blender nélkül):
    uv run python tools/audio_check.py cities/budapest/film.json [--keep out/hang.wav]
Kilépési kód: 0, ha rendben; 1, ha hiba van; 2, ha nem futott le (pl. hiányzó hangfájl). A
tools/plan_check.py alapból ezt is futtatja.
"""

import argparse
import importlib.util
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from citylapse.audio import film_length, max_step  # noqa: E402
from citylapse.config import load_config, pc_limit  # noqa: E402


def _module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


compose = _module(ROOT / "scripts" / "compose.py", "compose")
check_render = _module(ROOT / "tools" / "check_render.py", "check_render")
render_counts = _module(ROOT / "scripts" / "render_counts.py", "render_counts")


def mix(data: Path, out: Path, cards: Path | None) -> dict:
    """A teljes hangsáv WAV-ba keverve; visszaadja az elrendezést (intro, tail, swell) – a
    compose_video-val azonos `audio_layout` (a render.sh alapértelmezett visszatekerésével)."""
    scene = json.loads((data / "scene.json").read_text())
    fps, total, _expected, _pro = render_counts.render_counts(scene)
    audio, post = data / "audio.json", data / "post.json"
    lay = compose.audio_layout(fps, total, post if post.exists() else None, cards, audio)
    built = compose.audio_graph(audio, start=0.0, length=total / fps, tail=lay["tail"],
                                intro=lay["intro"], swell=lay["swell"],
                                end_fade_s=lay["end_fade"])
    if built is None:
        raise SystemExit("nincs hangsáv (audio.json üres)")
    inputs, graph = built
    args = [*compose.FFMPEG]
    for f in inputs:
        args += ["-i", f]
    subprocess.run([*args, "-filter_complex", graph, "-map", "[aout]", "-ar", "48000",
                    str(out)], check=True)
    return {**lay, "fps": fps, "total": total}


def short_cues(data: Path, lay: dict) -> list[str]:
    """A nem ismétlődő cue-k közül, amelyiknek a fájlja rövidebb, mint ameddig szólnia kell (a
    nyitás és a film utáni rész is beszámít): ott a zene elfogy, csak az alapzaj marad (9. kör:
    a 83 s-os kórusfelvétel 114 s-ig tartott volna – a kritika-k9 13 s-os mélypontja)."""
    spec = json.loads((data / "audio.json").read_text())
    cues = [compose.Cue(**c) for c in spec["cues"]]
    cues = compose.extend_tail(cues, lay["total"] / lay["fps"], lay["tail"])
    cues = [compose.shift_for_intro(c, lay["intro"]) for c in cues]
    out = []
    for c in cues:
        if c.loop or c.kind != "music":  # az effekt rövidebb fájlja csak hamarabb ér véget
            continue
        need = (c.full if c.full is not None else c.end - c.start)
        have = film_length(c, cr_duration(Path(spec["audio_dir"]) / c.file))
        if need > have + 0.5:
            out.append(f"{c.file}: {need:.1f} s-ig kellene szólnia, de csak {have:.1f} s van "
                       f"belőle (a zene {c.start + have:.1f} s-nál elfogy)")
    return out


# #186 (kritika-k20 P3-9: 4:24-nél +8,7 LU 0,3 s alatt; a tüzérségi felvétel első 2,7 s-a néma volt,
# a lehalkított zenére egyszerre jött az első sortűz): a lehalkítás görbéje (plan_check duck_slope)
# lágy volt, a hiba a felvétel tartalmában ült – ezt csak a hang méréséből lehet látni
SFX_ONSET_MAX_S = 0.5  # az effekt (a skip után) legkésőbb ennyi idő múlva hallható
SFX_RISE_LU, SFX_RISE_S = 6.0, 0.5  # az effekt belépésekor a pillanatnyi hangosság emelkedése
SFX_ENTRY_S = 4.0  # … a cue kezdete után ennyi ideig (a néma eleje utáni ütés is ide esik)


def quiet_heads(data: Path) -> list[str]:
    """Az effektek, amelyek a cue kezdetén (a `skip` után) még nem hallhatók: a felvétel eleje
    néma, a zene addig már lehalkult (audio.sound_onset)."""
    from citylapse import audio

    spec = json.loads((data / "audio.json").read_text())
    out = []
    for c in (compose.Cue(**c) for c in spec["cues"]):
        if c.kind != "sfx":
            continue
        if (m := audio.ebur128(Path(spec["audio_dir"]) / c.file, skip=c.skip)) is None:
            continue  # a hiányzó fájlt a keverés jelzi
        if (onset := audio.sound_onset(m.momentary, m.integrated)) > SFX_ONSET_MAX_S:
            out.append(f"effekt {c.file} {c.start:.1f} s-nál: a felvétel első {onset:.1f} s-a néma "
                       f"(a lehalkított zenére később, egyszerre szól; prepare: sound_onset)")
    return out


Levels = list[tuple[float, float]]  # (idő s, pillanatnyi hangosság M LUFS): a main egyszer méri


def level_step(levels: Levels, a: float, b: float, direction: int) -> tuple[float, float]:
    """(idő, LU): a legnagyobb SFX_RISE_S alatti emelkedés (1) vagy esés (−1) az [a, b]-ben, a
    kritika mérése (M(t + 0,5 s) − M(t)), hallható (check_render.AUDIBLE_LUFS) szintről/re."""
    return max_step(levels, a, b, SFX_RISE_S, direction, check_render.AUDIBLE_LUFS)


def effect_entries(levels: Levels, data: Path, intro: float) -> list[str]:
    """Az effektek belépése (a cue kezdete körül, SFX_ENTRY_S-ig) ne ugorjon: SFX_RISE_S alatt
    legfeljebb SFX_RISE_LU (#186)."""
    spec = json.loads((data / "audio.json").read_text())
    out = []
    for c in (compose.Cue(**c) for c in spec["cues"]):
        if c.kind != "sfx":
            continue
        start = compose.shift_for_intro(c, intro).start
        at, rise = level_step(levels, start - SFX_RISE_S, start + SFX_ENTRY_S, 1)
        if rise > SFX_RISE_LU:
            out.append(f"effekt {c.file}: a belépése {at:.1f} s-nál {rise:.1f} LU {SFX_RISE_S:g} s "
                       f"alatt (legfeljebb {SFX_RISE_LU:g})")
    return out


# k21 (kritika-k21 P3-6: a front végén 4:28,2–4:28,7 M −13,2 → −19,3, utána 2 s-ig lyuk): az
# effekt kilépésekor a felvétel elhalkul, a lehalkított zene még nem jött vissza – a kilépés
# ugyanúgy nem eshet 6 LU-nál többet 0,5 s alatt, mint ahogy a belépés nem ugorhat
SFX_EXIT_LU = 6.0
SFX_EXIT_AFTER_S = 3.0  # … a cue vége után ennyi ideig (a zene visszaállása is ide esik)


def effect_exits(levels: Levels, data: Path, intro: float) -> list[str]:
    """Az effektek kilépése (a kiúszás elejétől a cue vége után SFX_EXIT_AFTER_S-ig) ne essen:
    SFX_RISE_S alatt legfeljebb SFX_EXIT_LU (kritika-k21 P3-6)."""
    spec = json.loads((data / "audio.json").read_text())
    out = []
    for c in (compose.Cue(**c) for c in spec["cues"]):
        if c.kind != "sfx":
            continue
        c = compose.shift_for_intro(c, intro)
        at, drop = level_step(levels, c.end - c.fade_out - SFX_RISE_S, c.end + SFX_EXIT_AFTER_S,
                              -1)
        if drop > SFX_EXIT_LU:
            out.append(f"effekt {c.file}: a kilépése {at:.1f} s-nál {drop:.1f} LU esés "
                       f"{SFX_RISE_S:g} s alatt (legfeljebb {SFX_EXIT_LU:g})")
    return out


# TikTok-k3 (#287, kritika-tiktok-k2 P2-2: a harang és a víz előtt a zene 1,25–1,5 s-ra kb. 9 dB-lel
# elhalkult, épp a fejezetcímek alatt – a „levegővétel” lyuknak hallatszott): az effekt belépése
# körül (a lehalkítás elejétől a belépés után DUCK_HOLE_AFTER_S-ig) a DUCK_HOLE_WIN_S-os RMS
# legfeljebb `plan_check.duck_hole_max_db`-lel (TikTok: 6) a lehalkítás előtti DUCK_HOLE_REF_S
# mediánja alatt
DUCK_HOLE_WIN_S, DUCK_HOLE_REF_S, DUCK_HOLE_AFTER_S = 0.25, 2.0, 2.0


def duck_hole(wav: Path, start: float, lead: float) -> tuple[float, float, float]:
    """(idő, a legmélyebb DUCK_HOLE_WIN_S-os RMS, a referencia mediánja) dBFS-ben: a `start`-kor
    belépő effekt előtti `lead` (a zene lehalkításának ideje) és utána DUCK_HOLE_AFTER_S."""
    import statistics

    w = DUCK_HOLE_WIN_S
    a = start - lead
    ref = [rms_db(wav, t, w) for t in _steps(a - DUCK_HOLE_REF_S, a, w)]
    probe = [(t, rms_db(wav, t, w)) for t in _steps(a, start + DUCK_HOLE_AFTER_S, w)]
    at, low = min(probe, key=lambda p: p[1])
    return at, low, statistics.median(ref)


def _steps(a: float, b: float, w: float) -> list[float]:
    return [a + k * w for k in range(max(round((b - a) / w), 0)) if a + k * w >= 0.0]


def duck_holes(wav: Path, data: Path, intro: float, limit: float | None) -> list[str]:
    """A lehalkított (`duck`) effektek belépése körül nincs `limit` dB-nél mélyebb hanglyuk (#287;
    a konfig `plan_check.duck_hole_max_db`-je, None: nem mér)."""
    from citylapse.audio import duck_lead

    if limit is None:
        return []
    spec = json.loads((data / "audio.json").read_text())
    out = []
    for c in (compose.Cue(**c) for c in spec["cues"]):
        if c.kind != "sfx" or not c.duck:
            continue
        c = compose.shift_for_intro(c, intro)
        at, low, ref = duck_hole(wav, c.start, duck_lead(c))
        print(f"effekt {c.file}: a belépése körül a legmélyebb {DUCK_HOLE_WIN_S:g} s-os RMS "
              f"{low:.1f} dBFS {at:.2f} s-nál, előtte {ref:.1f}")
        if not low >= ref - limit:
            out.append(f"effekt {c.file}: hanglyuk a belépése előtt/alatt {at:.1f} s-nál "
                       f"({low:.1f} dBFS, előtte {ref:.1f}; legfeljebb {limit:g} dB-lel "
                       f"halkabb; a zene lehalkítása: audio.sfx duck_lead_s, duck_db)")
    return out


# TikTok-k4 (#298, kritika-tiktok-k3 P3-3: a harang alatt (20–28 s) a 2 s-os RMS 3–3,5 dB-lel a film
# mediánja alatt): a lehalkított effekt alatt a SFX_LEVEL_WIN_S-os RMS-ek mediánja legfeljebb
# `plan_check.sfx_level_drop_max_db`-lel (TikTok: 3) a film SFX_LEVEL_WIN_S-os RMS-mediánja alatt
SFX_LEVEL_WIN_S = 2.0


def sfx_level_drops(wav: Path, data: Path, intro: float, total: float,
                    limit: float | None) -> list[str]:
    """A lehalkított (`duck`) effektek alatt a hang nem esik `limit` dB-nél többel a film
    mediánja alá (#298; a konfig `plan_check.sfx_level_drop_max_db`-je, None: nem mér)."""
    import statistics

    if limit is None:
        return []
    w = SFX_LEVEL_WIN_S
    film = statistics.median(rms_db(wav, t, w) for t in _steps(0.0, total - w, w / 2))
    spec = json.loads((data / "audio.json").read_text())
    out = []
    for c in (compose.Cue(**c) for c in spec["cues"]):
        if c.kind != "sfx" or not c.duck:
            continue
        c = compose.shift_for_intro(c, intro)
        under = statistics.median(rms_db(wav, t, w) for t in _steps(c.start, c.end - w, w / 2)
                                  or [c.start])
        print(f"effekt {c.file}: alatta a {w:g} s-os RMS mediánja {under:.1f} dBFS, a filmé "
              f"{film:.1f}")
        if not under >= film - limit:
            out.append(f"effekt {c.file}: alatta a hang {film - under:.1f} dB-lel a film mediánja "
                       f"alatt ({under:.1f} / {film:.1f} dBFS; legfeljebb {limit:g}; a zene "
                       f"lehalkítása: audio.sfx duck_db, az effekt gain_db-je)")
    return out


# k21 (kritika-k21 P3-9: 6:00–6:28 M-medián −9,6 LUFS, a film −13,0): a film vége a csúcs, de ne
# harsogjon – a záró ENDING_S pillanatnyi (M) mediánja legfeljebb ENDING_OVER_LU-val az integrált
# fölött (a kritika S-t ír, de M-et mért; az S 3 s-os átlaga a csúcsokat elsimítja, a mostani
# keveréken 0,5 LU-val enyhébb); a záró kiúszás (END_FADE_S) nem számít bele. k24 (#257, kritika-k23
# P3-8): a határ 3 → 2 LU
ENDING_S, ENDING_OVER_LU = 30.0, 2.0


def ending_median(levels: Levels, end: float) -> float | None:
    """Az `end` előtti ENDING_S hallható (AUDIBLE_LUFS fölötti) pillanatnyi értékeinek mediánja."""
    import statistics

    vals = [lu for t, lu in levels
            if end - ENDING_S <= t < end and lu > check_render.AUDIBLE_LUFS]
    return statistics.median(vals) if vals else None


def ending_problems(levels: Levels, total: float, lufs: float, end_fade: float) -> list[str]:
    """A záró ENDING_S M-mediánja ≤ I + ENDING_OVER_LU (`total`: a kevert sáv hossza, s)."""
    if (med := ending_median(levels, total - end_fade)) is None:
        return []
    print(f"a záró {ENDING_S:.0f} s M-mediánja {med:.1f} LUFS ({med - lufs:+.1f} LU az I-hez)")
    return [] if med <= lufs + ENDING_OVER_LU else [
        f"a vége hangos: a záró {ENDING_S:.0f} s M-mediánja {med:.1f} LUFS, az integrált "
        f"{lufs:.1f} + {ENDING_OVER_LU:g} LU fölött"]


# TikTok-k2 (#268, kritika-tiktok-k1 P2-1: a körbefutó videó vége 7–10 LU-val hangosabb volt az
# elejénél, a vágás két oldala −22,6 / −43,6 dB): körbefutó hangsávnál (`audio.loop`) a záró és a
# kezdő SEAM_S M-mediánja legfeljebb SEAM_LU-val, a vágás két oldalának SEAM_RMS_S-os RMS-e
# legfeljebb SEAM_RMS_DB-lel tér el
SEAM_S, SEAM_LU = 2.0, 3.0
# TikTok-k6 (#316, kritika-tiktok-k5 P3-5: a vágás két oldala −13,6 / −18,4 dB, az utolsó minta
# −0,062, az első 0 – körbefutáskor halk kattanás): a 0,1 s-os RMS-ek 6 → 3 dB-en belül, és a
# vágás két mintája (az utolsó és az első, csatornánként) legfeljebb SEAM_STEP_MAX-ot ugrik
SEAM_RMS_S, SEAM_RMS_DB = 0.1, 3.0
SEAM_STEP_MAX = 0.01
# review C2: a két oldal egyformán néma (−inf, a különbség NaN) vagy nagyon halk volta is vágás – a
# vágás két oldalának RMS-e legalább ennyi (a kritika-tiktok-k1 elején −43,6 dB volt)
SEAM_MIN_DBFS = -35.0


def rms_db(wav: Path, start: float, length: float) -> float:
    """A WAV (16 bites PCM) [start, start + length) szakaszának RMS-e dBFS-ben (minden csatorna)."""
    import array
    import math
    import wave

    with wave.open(str(wav)) as w:
        rate, width = w.getframerate(), w.getsampwidth()
        if width != 2:
            raise ValueError(f"{wav}: {8 * width} bites minta (16 kell)")
        w.setpos(max(round(start * rate), 0))  # a readframes kockát olvas (minden csatornát)
        data = array.array("h", w.readframes(round(length * rate)))
    if not data:
        return -math.inf
    mean = sum(x * x for x in data) / len(data)
    return 10 * math.log10(mean / 32768 ** 2) if mean > 0 else -math.inf


def seam_step(wav: Path) -> float:
    """A körbefutás vágásának mintaugrása: az utolsó és az első minta legnagyobb különbsége a
    csatornák közül (16 bites PCM, −1..1-re skálázva; TikTok-k6 #316)."""
    import array
    import wave

    with wave.open(str(wav)) as w:
        ch, n = w.getnchannels(), w.getnframes()
        if w.getsampwidth() != 2:
            raise ValueError(f"{wav}: {8 * w.getsampwidth()} bites minta (16 kell)")
        first = array.array("h", w.readframes(1))
        w.setpos(max(n - 1, 0))
        last = array.array("h", w.readframes(1))
    if len(first) < ch or len(last) < ch:
        return 0.0
    return max(abs(last[k] - first[k]) for k in range(ch)) / 32768


def median_level(levels: Levels, a: float, b: float) -> float | None:
    vals = sorted(lu for t, lu in levels if a <= t < b and lu > check_render.AUDIBLE_LUFS)
    return vals[len(vals) // 2] if vals else None


# TikTok-k3 (#290, kritika-tiktok-k2 P3-3: a két 0,15 s-os úsztatás a vágásnál 0,1 s-ra −27 / −31
# dB-re vitte a −15 dB körüli zenét, a 0,1 s-os RMS ezt átlagolta): a vágás ±SEAM_DIP_SPAN_S-ában
# a SEAM_DIP_S-os RMS legfeljebb SEAM_DIP_DB-lel a környezet (a vágás két oldalán SEAM_ENV_S-nyi
# szakasz SEAM_DIP_S-os RMS-einek mediánja) alatt
SEAM_DIP_S, SEAM_DIP_SPAN_S, SEAM_ENV_S, SEAM_DIP_DB = 0.05, 0.1, 1.0, 6.0


def seam_windows(wav: Path, total: float) -> tuple[list[float], list[float]]:
    """(a vágás körüli, a környezet) SEAM_DIP_S-os RMS-ei dBFS-ben: a sáv vége és eleje
    egymás után, mintha körbefutna (a vágás a vége → eleje)."""
    n = round(SEAM_DIP_SPAN_S / SEAM_DIP_S)
    near = ([rms_db(wav, total - (k + 1) * SEAM_DIP_S, SEAM_DIP_S) for k in range(n)]
            + [rms_db(wav, k * SEAM_DIP_S, SEAM_DIP_S) for k in range(n)])
    m = round(SEAM_ENV_S / SEAM_DIP_S)
    env = ([rms_db(wav, total - (k + 1) * SEAM_DIP_S, SEAM_DIP_S) for k in range(n, n + m)]
           + [rms_db(wav, k * SEAM_DIP_S, SEAM_DIP_S) for k in range(n, n + m)])
    return near, env


def seam_dip(wav: Path, total: float) -> tuple[float, float]:
    """(a vágás körüli legmélyebb SEAM_DIP_S-os RMS, a környezet mediánja), dBFS."""
    import statistics

    near, env = seam_windows(wav, total)
    return min(near), statistics.median(env)


def seam_problems(levels: Levels, wav: Path, total: float) -> list[str]:
    """A körbefutás vágása (a sáv vége → eleje) ne hallatsszon: a szintek a két oldalon egyeznek."""
    out = []
    head, tail = median_level(levels, 0.0, SEAM_S), median_level(levels, total - SEAM_S, total)
    if head is None or tail is None:
        return [f"körbefutás: a sáv első vagy utolsó {SEAM_S:g} s-a néma"]
    print(f"körbefutás: a kezdő {SEAM_S:g} s M-mediánja {head:.1f}, a záróé {tail:.1f} LUFS")
    if abs(tail - head) > SEAM_LU:
        out.append(f"körbefutás: a záró és a kezdő {SEAM_S:g} s M-mediánja {tail - head:+.1f} LU "
                   f"(legfeljebb ±{SEAM_LU:g})")
    a, b = rms_db(wav, total - SEAM_RMS_S, SEAM_RMS_S), rms_db(wav, 0.0, SEAM_RMS_S)
    print(f"körbefutás: a vágás előtt {a:.1f}, utána {b:.1f} dBFS ({SEAM_RMS_S:g} s RMS)")
    if not (a >= SEAM_MIN_DBFS and b >= SEAM_MIN_DBFS):  # a −inf és a NaN is ide esik
        out.append(f"körbefutás: a vágás egyik oldala néma vagy nagyon halk ({a:.1f} / {b:.1f} "
                   f"dBFS, legalább {SEAM_MIN_DBFS:g})")
    elif abs(a - b) > SEAM_RMS_DB:
        out.append(f"körbefutás: a vágás két oldala {a:.1f} / {b:.1f} dBFS (legfeljebb "
                   f"{SEAM_RMS_DB:g} dB eltérés)")
    step = seam_step(wav)
    print(f"körbefutás: a vágás mintaugrása {step:.4f}")
    if step > SEAM_STEP_MAX:
        out.append(f"körbefutás: mintaugrás a vágásban ({step:.3f}, legfeljebb {SEAM_STEP_MAX:g}; "
                   f"kattanás – a sáv két vége fusson nullára)")
    low, env = seam_dip(wav, total)
    print(f"körbefutás: a vágás ±{SEAM_DIP_SPAN_S:g} s-ában a legmélyebb {SEAM_DIP_S:g} s-os RMS "
          f"{low:.1f}, a környezet {env:.1f} dBFS")
    if not low >= env - SEAM_DIP_DB:  # a −inf (csend) is ide esik
        out.append(f"körbefutás: mélypont a vágásban ({low:.1f} dBFS {SEAM_DIP_S:g} s-ig, a "
                   f"környezet {env:.1f}; legfeljebb {SEAM_DIP_DB:g} dB-lel alatta)")
    return out


def cr_duration(path: Path) -> float:
    return check_render.duration(path)


def problems(wav: Path, levels: Levels, total: float, intro: float
             ) -> tuple[list[str], float, float]:
    """A check_render hangmérései a kevert sávon; az időpont a videó és a film idejében."""
    cr = check_render
    lufs, peak = cr.loudness(wav)
    out = []
    if abs(lufs - cr.LUFS_TARGET) > cr.LUFS_TOL:
        out.append(f"hangosság {lufs:.1f} LUFS (cél {cr.LUFS_TARGET} ± {cr.LUFS_TOL})")
    if peak > cr.MAX_TRUE_PEAK:
        out.append(f"valódi csúcs {peak:.1f} dBTP (legfeljebb {cr.MAX_TRUE_PEAK})")

    def when(t: float) -> str:
        film = t - intro
        if film < 0:
            return f"{t:.1f} s (a nyitásban)"
        return f"{t:.1f} s (a filmben {int(film // 60)}:{film % 60:04.1f})"
    inside = lambda t: cr.EDGE_S < t < total - cr.EDGE_S  # noqa: E731
    out += [f"hirtelen elhalkulás {when(t)} ({lu:.1f} LU {cr.DROP_S} s alatt)"
            for t, lu in cr.drops(levels) if inside(t)]
    # a nyitásban is (kritika-k9 P2-8: a kórus 0:02-kor 12 LU-t ugrott): a csendből induló
    # felúszás első másodperce kivétel (az mindig „ugrás” a csendhez képest)
    seen = []
    for window in (cr.JUMP_S, cr.SHORT_JUMP_S):  # issue #15: a gyors (0,6 s-os) belépés is
        for t, lu in cr.jumps(levels, window=window):
            if cr.JUMP_S < t < total - cr.EDGE_S and all(abs(t - s) > 2.0 for s in seen):
                seen.append(t)
                out.append(f"hirtelen felhangosodás {when(t)} ({lu:.1f} LU, {window:g} s-os "
                           f"átlagok)")
    out += [f"hosszú mélypont {when(a)}–{b - a:.1f} s (az átlag alatt {cr.DIP_LU:g} LU-val)"
            for a, b in cr.dips(levels, lufs) if cr.EDGE_S < a and b < total - cr.EDGE_S]
    out += [f"csend {when(a)}–{b:.1f} s" for a, b in cr.spans(cr._ffmpeg(
        ["-i", str(wav), "-af", f"silencedetect=n={cr.SILENCE_DB}dB:d={cr.SILENCE_S}"]),
        "silence_start", "silence_end", total) if cr.EDGE_S < a and b < total - cr.EDGE_S]
    return out, lufs, peak


CRESCENDO_MIN_LU = 1.0  # a jelen felé erősödő hang (k14, #65): a film vége legalább ennyivel
CRESCENDO_LATE_S = 90.0  # … az utolsó ennyi másodperc a crescendo előtti részhez mérve


def crescendo_gain(levels: Levels, early: tuple[float, float],
                   late: tuple[float, float]) -> float:
    """A `late` szakasz energiaátlaga (LU) mennyivel hangosabb az `early`-énél."""
    import math

    def mean(a: float, b: float) -> float:
        vals = [10 ** (lu / 10) for t, lu in levels
                if a <= t < b and lu > check_render.AUDIBLE_LUFS]
        return 10 * math.log10(sum(vals) / len(vals)) if vals else check_render.AUDIBLE_LUFS
    return mean(*late) - mean(*early)


def crescendo_problems(levels: Levels, data: Path, intro: float) -> list[str]:
    """Ha a hangsáv crescendót kér (audio.json `crescendo`), a film vége hangosabb legyen."""
    c = json.loads((data / "audio.json").read_text()).get("crescendo")
    if not c:
        return []
    # a végablak nem nyúlik a crescendo elé (Codex k14: rövid filmnél átfedte a referenciát)
    late = (intro + max(c[0], c[1] - CRESCENDO_LATE_S), intro + c[1])
    gain = crescendo_gain(levels, (intro, intro + c[0]), late)
    print(f"crescendo: a film utolsó {CRESCENDO_LATE_S:.0f} s-a {gain:+.1f} LU")
    return [] if gain >= CRESCENDO_MIN_LU else [
        f"crescendo: a film vége csak {gain:+.1f} LU (legalább {CRESCENDO_MIN_LU})"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("config", type=Path)
    ap.add_argument("--keep", type=Path, help="a kevert WAV ide is mentve (meghallgatáshoz)")
    args = ap.parse_args()
    cfg = load_config(args.config)
    data = ROOT / "data" / cfg["name"]
    cards = ROOT / "out" / cfg["name"] / "cards"  # a render.sh ide rendereli a kártyákat
    try:
        with tempfile.TemporaryDirectory() as tmp:
            wav = args.keep or Path(tmp) / "mix.wav"
            lay = mix(data, wav, cards)
            # k22 (Fowler #14): a pillanatnyi hangosság egyszer mérve, minden ellenőrzés ezt kapja
            levels = check_render.momentary(wav, Path(tmp) / "m.txt")
            total = check_render.duration(wav)
            found, lufs, peak = problems(wav, levels, total, lay["intro"])
            found = (short_cues(data, lay) + quiet_heads(data) + found
                     + effect_entries(levels, data, lay["intro"])
                     + effect_exits(levels, data, lay["intro"])
                     + duck_holes(wav, data, lay["intro"], pc_limit(cfg, "duck_hole_max_db"))
                     + sfx_level_drops(wav, data, lay["intro"], total,
                                       pc_limit(cfg, "sfx_level_drop_max_db"))
                     + ending_problems(levels, total, lufs, lay["end_fade"])
                     + crescendo_problems(levels, data, lay["intro"])
                     + (seam_problems(levels, wav, total) if cfg["audio"].get("loop") else []))
    except (OSError, subprocess.CalledProcessError, KeyError, ValueError) as exc:
        print(f"a hangellenőrzés nem futott le: {exc}", file=sys.stderr)
        return 2
    print(f"hangsáv: {lufs:.1f} LUFS, csúcs {peak:.1f} dBTP (nyitás {lay['intro']:.1f} s)")
    for p in found:
        print(f"  HIBA: {p}")
    print("rendben" if not found else f"{len(found)} hiba")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
