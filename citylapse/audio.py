"""Hangsáv: zene korszakonként áttűnve, eseményekhez kötött hangeffektek, folyó-alapzaj,
a zene lehalkítása az effektek alatt, végül hangosságnormálás (YouTube: −14 LUFS).

A konfig `audio` szakaszából (docs/hang-zene.md) másodpercre pontos „cue”-k lesznek a
Timeline alapján; ebből az ffmpeg filter_complex gráfja. Tiszta Python, tesztelhető.
"""

import re
import subprocess
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from typing import NamedTuple

from .timeline import LANDMARK_BUILD_AT, TRAIN_ARRIVE, Timeline

# hangosság (YouTube: −14 LUFS), 48 kHz, csúcskorlát −4 dBFS (az AAC ~2 dB-t túllő)
# a limiter −2,5 dB-nél vág (kritika-2: a korábbi 0,63 = −4 dBFS fölöslegesen halkított;
# kritika-k7 P1-6: −1,5 dB-nél az AAC-kódolás után a tűznél +1,0 dBTP lett; k13-próba: −2,5 dB-nél
# −0,6 dBTP (a keverék −2,0 dBTP-jét az AAC a tűz zajánál +1,1 dB-lel túllőtte) – most −3 dB,
# négyszeres túlmintavételezéssel: a minták közötti (valódi) csúcsot is vágja)
MIX_RATE = 48000  # a keverés mintavétele (a cue-k aformat-ja is ez)
# a cél −14,8: a normálás után jövő felúszás, crescendo, epilógus-csúcs és limiter együtt kb.
# +0,5…+1,1 LU-val emel (#43: a TikTok −12,9, a YouTube −13,3 LUFS lett a −14 ± 1 helyett)
NORMALIZE_LUFS = -14.8
NORMALIZE = f"loudnorm=I={NORMALIZE_LUFS}:TP=-2.0:LRA=11,aresample=48000"
LIMIT = "aresample=192000,alimiter=limit=0.708:level=false,aresample=48000"
# a normálás után az időbélyeg újraszámolva: a loudnorm kimenetén az első bemenet vége után az
# időbélyeg ismeretlen lett, a `t`-től függő hangerő (felúszás, epilógus-csúcs) NaN-t adott, és a
# hang onnantól elnémult (9. kör, tools/audio_check.py: 81 s-tól csend)
RETIME = "asetpts=N/SR/TB,"
LOUDNESS = f"{NORMALIZE},{LIMIT}"
OPENING_FADE_S = 2.5  # a film elején induló zene felúszása
# k18 (#134, konkurencia-k17 4. ötlet: a CityEons zenéje 14 s alatt csendesedik el, nálunk a csúcs
# 2 s alatt vágódott le): az elsötétülő zárás alatt a teljes hangsáv ennyi alatt úszik ki.
# k19 (#143, kritika-k18 P2-3: a 4 s-os `qsin` kiúszás első fele alig halkított, hallhatóan 2 s
# volt): 6 s, decibelben egyenletesen END_FADE_DB-ig
END_FADE_S = 6.0
END_FADE_DB = -48.0
SWELL_RAMP_S = 1.0  # az epilógus-csúcs (arXiv-k5 S4) ennyi idő alatt ér fel
ARRIVAL_LEAD_S = 0.5  # a gőzsíp a beérkezés előtt kezd
# lassú kiegyenlítés, utána enyhe kompresszor: a Brahms-tétel így ±2 LU-n belül (kritika-3);
# 12. kör (kritika-k11 P3-6, issue #15): ratio 3 → 4, attack 200 → 80 ms – a kórus belépése
# 0,6 s alatt 10–12 LU-t ugrott (tools/audio_check.py, 0,6 s-os ablak)
LEVELLER = ("dynaudnorm=f=1000:g=15:p=0.9:m=6,"
            "acompressor=threshold=-24dB:ratio=4:attack=80:release=1500:makeup=3")
DUCK_DB = -9.0  # ennyivel halkul a zene az effektek alatt
DUCK_LEAD_S = 2.5  # ennyivel az effekt hangja előtt kezd halkulni (ennyi alatt ér le)
DUCK_RELEASE_S = 3.0  # az effekt után ennyi alatt hangosodik vissza
# k21 (kritika-k21 P3-6: a front végén 4:28,2–4:28,7 M −13,2 → −19,3, 2 s-os lyuk): a felvétel a
# kiúszás elején már elhalkul, a smoothstep eleje lapos – a zene ennyivel a kiúszás előtt indul
DUCK_EXIT_LEAD_S = 0.5
# 7. kör (a tulajdonos: „túl darabosan halkulnak el dolgok”): a lehalkítás lágy ív (smoothstep,
# dB-ben), nem kapcsoló; az áttűnések szinuszos görbéjűek (az afade alapja a lineáris)
FADE_CURVE = "qsin"  # zene: azonos teljesítményű áttűnés
SFX_CURVE = "hsin"  # effekt: lágy S-ív
OPENING_FLOOR_DB = -30.0  # a film eleji felúszás decibelben egyenletes, innen 0 dB-ig (a qsin az
# elején, az exp a végén meredek: 1 s alatt 12–14 LU – tools/audio_check.py)
SFX_FADE_SHARE = 0.4  # az effekt be- és kiúszása legfeljebb a hang idejének ennyi része
# #186 (kritika-k20 P3-9): 0,8 s alatt a sortűz a lehalkított zenére 0,4 s alatt +6,8 LU-t ugrott
# (a hsin közepe meredek); 1,5 s alatt az effekt belépése 6 LU / 0,5 s alatt marad
SFX_FADE_IN_S = 1.5
REF_LUFS = -20.0  # minden forrás erre a hangosságra normálva; a konfig gain_db-je ehhez képest


def parse_integrated_lufs(ebur128_stderr: str) -> float | None:
    """Az ffmpeg ebur128 összegzéséből az integrált hangosság (LUFS)."""
    found = re.findall(r"^\s*I:\s*(-?[\d.]+) LUFS", ebur128_stderr, re.M)
    return float(found[-1]) if found else None


def parse_momentary(ebur128_stderr: str) -> list[tuple[float, float]]:
    """Az ffmpeg ebur128 kockánkénti soraiból (idő s, pillanatnyi hangosság M LUFS); az M a
    megelőző MOMENTARY_S ablaké."""
    return [(float(t), float(m)) for t, m in
            re.findall(r"t:\s*([\d.]+)\s+TARGET:.*?M:\s*(-?[\d.]+)", ebur128_stderr)]


def level_steps(levels: list[tuple[float, float]], span: float, a: float = float("-inf"),
                b: float = float("inf")):
    """(t, M(t), M(t + span)) a pillanatnyi hangosság sorában, az [a, b] közé eső t-kre (amíg
    a t + span még mért). A hangellenőrzés (tools/audio_check.py) és a kritika mérője
    (tools/m_jumps.py) közös lépésmérője (k22, Fowler #14)."""
    import bisect

    times = [t for t, _ in levels]
    for i in range(bisect.bisect_left(times, a), bisect.bisect_right(times, b)):
        j = bisect.bisect_left(times, levels[i][0] + span - 1e-6)
        if j >= len(levels):
            return
        yield levels[i][0], levels[i][1], levels[j][1]


def max_step(levels: list[tuple[float, float]], a: float, b: float, span: float,
             direction: int, floor: float) -> tuple[float, float]:
    """(idő, LU): a pillanatnyi hangosság legnagyobb `span` alatti emelkedése (`direction` = 1:
    M(t + span) − M(t)) vagy esése (−1: M(t) − M(t + span)) az [a, b] szakaszban, a `floor`
    alatti értékek a `floor`-ra emelve; a hangos vég (emelkedésnél a cél, esésnél a kezdet)
    hallható (a `floor` fölött) kell legyen."""
    best = (a, 0.0)
    for t, m0, m1 in level_steps(levels, span, a, b):
        if (m1 if direction > 0 else m0) <= floor:
            continue
        if (step := direction * (max(m1, floor) - max(m0, floor))) > best[1]:
            best = (t, step)
    return best


class Loudness(NamedTuple):
    """Egy hangfájl ebur128-mérése: integrált hangosság (LUFS) és a pillanatnyi értékek."""
    integrated: float | None
    momentary: list[tuple[float, float]]


def audio_sources(audio: dict) -> list[dict]:
    """A hangsáv forrásai (zene, effektek, háttérzaj) egy listában (Fowler k21-1 #13: a prepare
    kétszer rakta össze)."""
    return [*audio.get("music", []), *audio.get("sfx", []),
            *([audio["ambience"]] if audio.get("ambience") else [])]


def ebur128(path: Path, *, skip: float = 0.0, level: bool = False) -> Loudness | None:
    """Egy hangfájl hangossága (ffmpeg ebur128) a `skip`-edik másodperctől; kiegyenlített
    (`level`) zenénél a kiegyenlítés (LEVELLER) után, ahogy a keverékbe kerül. Hiányzó fájlnál
    None; a meglévő, de olvashatatlan (sérült) fájl hiba (subprocess.CalledProcessError), nem
    csendes kihagyás – a prepare ezen megáll (Fowler k21-1 #13). Fowler k20 review-3 #14: a
    prepare (hangosság, hallható eleje) és a hangellenőrzés (az effektek néma eleje) közös
    mérése – eddig háromszor volt megírva."""
    if not Path(path).exists():
        return None
    run = subprocess.run(["ffmpeg", "-nostats", "-hide_banner",
                          *(["-ss", str(skip)] if skip else []), "-i", str(path),
                          "-af", f"{LEVELLER},ebur128" if level else "ebur128",
                          "-f", "null", "-"], capture_output=True, text=True, check=True)
    return Loudness(parse_integrated_lufs(run.stderr), parse_momentary(run.stderr))


# #186 (kritika-k20 P3-9: „a front alatt a zene 0,3 s alatt ugrik vissza”, 4:24,0 −22,3 → 4:24,3
# −13,6 LU): nem a zene ugrott – a tüzérségi felvétel első 2,7 s-a szinte néma (−60…−41 LUFS), a
# zene addig már 5 s-a halk volt (DUCK_LEAD_S + a néma eleje), és az első sortűz a lehalkított
# zenére egyszerre, a cue 0,8 s-os beúszása után érkezett. Az effekt ezért a hallható elejétől
# szól (prepare méri: sound_onset → a cue `skip`-je), a beúszás így a hangon fut le
MOMENTARY_S = 0.4  # az ebur128 pillanatnyi ablaka
ONSET_LU = 10.0  # hallható: a pillanatnyi hangosság legfeljebb ennyivel az integrált alatt
ONSET_PREROLL_S = 0.1  # az első hallható hang előtt ennyit meghagy (a tranziens ne vágódjon le)


def sound_onset(levels: list[tuple[float, float]], integrated: float | None) -> float:
    """A felvétel hallható eleje (s): az első pillanatnyi ablak eleje, amelyben a hangosság eléri
    az integrált − ONSET_LU szintet, ONSET_PREROLL_S-sel korábban; mérés nélkül 0."""
    if integrated is None:
        return 0.0
    hit = next((t for t, m in levels if m >= integrated - ONSET_LU), None)
    if hit is None:
        return 0.0
    return round(max(hit - MOMENTARY_S - ONSET_PREROLL_S, 0.0), 2)


@dataclass(frozen=True)
class Cue:
    file: str  # a hangfájl neve az audio-mappában
    kind: str  # music | sfx | ambience
    start: float  # a videóban (s)
    end: float
    gain_db: float = 0.0
    fade_in: float = 0.0
    fade_out: float = 0.0
    skip: float = 0.0  # ennyi másodpercnél indul a fájlon belül
    duck: bool = False  # alatta a zene lehalkul
    loop: bool = False  # a forrás ismétlődik, ha rövidebb a cue-nál (alapzaj)
    clip: float = 0.0  # próbánál: ennyi másodpercnél kezdődik a kivágás a teljes cue-ban
    full: float | None = None  # a teljes cue hossza (az áttűnések ehhez mérve); None: end−start
    level: bool = False  # lassú hangosság-kiegyenlítés (nagy dinamikájú zenei felvételhez)
    fit_end: float | None = None  # a darab vége a fájlban (s): a tempó a cue-hoz illeszkedik
    tempo: float | None = None  # rögzített atempo-szorzó (előnézet: a kész videóé, fit_to_video)
    # TikTok-k3 (#287): a zene lehalkítása effektenként (`audio.sfx[].duck_lead_s`, `duck_db`);
    # None: DUCK_LEAD_S, DUCK_DB. Az audio.json-ba csak megadva kerül (cue_dict)
    duck_lead: float | None = field(default=None, metadata={"optional": True})
    duck_db: float | None = field(default=None, metadata={"optional": True})


# review (Fowler 14): a választható mezők a mezőleírásból (metadata „optional”), nem kézi listából
OPTIONAL_CUE_FIELDS = tuple(f.name for f in fields(Cue) if f.metadata.get("optional"))


def cue_dict(c: Cue) -> dict:
    """A cue az audio.json-ba, a hiányzó (None) választható mezők nélkül (a régi adat marad)."""
    return {k: v for k, v in asdict(c).items() if k not in OPTIONAL_CUE_FIELDS or v is not None}


# k19 (a tulajdonos: „zenében az egész alatt inkább Pachelbel Canon in D menjen”): az egyetlen
# zenesáv tempója a film hosszához illeszkedik, a darab ennyivel a vége előtt ér véget (a záró
# akkord a végső, END_FADE_S-os kiúszás alá esik, a Canon-felvétel 0,5 s alatti elhalása a
# legvégére); a tempó legfeljebb ennyi résszel tér el az eredetitől
FIT_TAIL_S = 0.5
FIT_MAX_SHARE = 0.2  # a Canon felvételei 50–70 BPM között szórnak; a hangmagasság marad


def fit_tempo(c: Cue) -> float:
    """Az atempo-szorzó (>1: gyorsabb): a darab [skip, fit_end] része a teljes cue végéig, a vége
    előtt FIT_TAIL_S-mal ér véget; 1 ± FIT_MAX_SHARE közé szorítva (rövidebb változatnál, pl.
    TikTok, a darab a cue szokott kiúszásával ér véget). fit_end nélkül 1."""
    if c.tempo is not None:
        return c.tempo
    if c.fit_end is None:
        return 1.0
    full = c.full if c.full is not None else c.end - c.start
    tempo = (c.fit_end - c.skip) / max(full - FIT_TAIL_S, 1e-6)
    return min(max(tempo, 1 - FIT_MAX_SHARE), 1 + FIT_MAX_SHARE)


def _seconds(tl: Timeline, frame: float) -> float:
    return tl.seconds_at(frame)


# a CC BY licencek szerinti módosítási nyilatkozat, a videó nyelvén (kritika-k9 P3-10: a
# magyar leírásban angol mondat maradt)
MODIFICATION_NOTES = {
    "hu": "A felvételeket megvágtuk, áttűnésekkel kevertük, és a hangerejüket módosítottuk.",
    "en": "The recordings were trimmed and mixed with crossfades and volume changes.",
}
MODIFICATION_NOTE = MODIFICATION_NOTES["en"]


def modification_note(language: str) -> str:
    return MODIFICATION_NOTES.get(language, MODIFICATION_NOTE)


def plan_cues(audio: dict, tl: Timeline,
              loudness: dict[str, float] | None = None,
              onsets: dict[str, float] | None = None) -> list[Cue]:
    """A konfig `audio` szakaszából a cue-k listája. `loudness` (fájl → mért LUFS)
    esetén minden forrás REF_LUFS-ra normálódik, és a gain_db ehhez képest relatív
    (a felvételek hangossága 20 dB-nél is többet szór). `onsets` (fájl → a hallható eleje, s,
    sound_onset): az effekt onnan szól (#186); a konfig `skip_s`-e felülírja."""
    loudness, onsets = loudness or {}, onsets or {}

    def gain(item: dict) -> float:
        lufs = loudness.get(item["file"])
        return item.get("gain_db", 0.0) + (REF_LUFS - lufs if lufs is not None else 0.0)
    total, xf = tl.duration_s, audio.get("crossfade_s", 3.0)
    cues: list[Cue] = []
    music = audio.get("music", [])
    start = 0.0
    for i, m in enumerate(music):
        last = i == len(music) - 1
        boundary = total if last else _seconds(tl, tl.frame_at(m["until_year"]))
        cues.append(Cue(m["file"], "music", max(start - (xf / 2 if i else 0), 0.0),
                        total if last else boundary + xf / 2, gain(m),
                        # a nyitó zene is lágyan úszik be (kritika-k8 P3-10: 13 LU-s ugrás)
                        fade_in=xf if i else m.get("fade_in_s", OPENING_FADE_S),
                        fade_out=xf if not last else m.get("fade_out_s", 4.0),
                        skip=m.get("skip_s", 0.0), level=m.get("level", False),
                        fit_end=m.get("fit_end_s")))
        start = boundary
    effects = {(e.kind, e.year): e for e in tl.effects}
    for s in audio.get("sfx", []):
        if "effect" in s and (e := effects.get((s["effect"], s["year"]))) is not None:
            a, b = (_seconds(tl, f) for f in tl.effect_frames(e))
        else:  # `at: "grow_end"`: a fejezetben kinövő műemlék elkészültekor (arXiv-k5 S2);
            # `at: "arrival"`: a HÉV beérkezésekor (kritika-k6 P2-13: kép nélküli gőzsíp)
            year = s["year"] + (LANDMARK_BUILD_AT if s.get("at") == "grow_end" else 0.0)
            a = _seconds(tl, tl.frame_at(year))
            cap = next((c for c in tl.captions if c.year == s["year"]), None)
            if s.get("at") == "arrival" and cap is not None:
                a += TRAIN_ARRIVE * (_seconds(tl, tl.caption_window(cap)[1]) - a) - ARRIVAL_LEAD_S
            # k29: `lead_s` – ennyivel a fejezet ideje előtt (a TikTok harangja a zene halk pontja
            # elé; az év áthelyezése a változatból kiejtené)
            b = a + s.get("duration_s", 4.0)
        a, b = a - s.get("lead_s", 0.0), b - s.get("lead_s", 0.0)  # Codex k29-5: az effektnél is
        # `fade_in_s`/`fade_out_s`: hosszabb be- és kiúszás (a tulajdonos: az árvíz hangja
        # hirtelen jött és hirtelen ért véget); legfeljebb a hang idejének SFX_FADE_SHARE része
        share = (b - a) * SFX_FADE_SHARE
        cues.append(Cue(s["file"], "sfx", a, b, gain(s),
                        fade_in=min(s.get("fade_in_s", SFX_FADE_IN_S), share),
                        fade_out=min(s.get("fade_out_s", 2.5), share),
                        skip=s.get("skip_s", onsets.get(s["file"], 0.0)),
                        duck=s.get("duck", True), duck_lead=s.get("duck_lead_s"),
                        duck_db=s.get("duck_db")))
    if amb := audio.get("ambience"):
        cues.append(Cue(amb["file"], "ambience", 0.0, total, gain(amb),
                        fade_in=2.0, fade_out=3.0, loop=True))
    return cues


def crescendo_window(audio: dict, tl: Timeline) -> list[float] | None:
    """A jelen felé erősödő hang (k14, #65; konkurencia-k13 P3-6): [kezdet s, vég s, dB] a film
    elejétől – az `audio.crescendo.from_year` évétől a film végéig, a `lull_db`-vel
    [kezdet, vég, dB, lull_dB] (k16, #95); beállítás nélkül None."""
    if not (spec := audio.get("crescendo")):
        return None
    out = [round(_seconds(tl, tl.frame_at(spec["from_year"])), 3),
           round(_seconds(tl, tl.frame_end), 3), float(spec["db"])]
    return [*out, float(spec["lull_db"])] if spec.get("lull_db") else out


LULL_RAMP_S = 2.0  # a crescendo előtti elcsendesedés ennyi alatt halkul le (k16, #95)


def _crescendo_on(c) -> bool:
    """Van-e crescendo: nem üres az ablak, és van erősítés vagy elcsendesedés."""
    return bool(c) and c[1] > c[0] and bool(c[2] or (len(c) > 3 and c[3]))


def crescendo_factor(t: float, c) -> float:
    """A crescendo hangerőszorzója a `t` másodpercben: `c` = (kezdet, vég, dB[, lull_dB]); a
    kezdet előtt LULL_RAMP_S alatt a lull szintjére halkul (k16, #95, konkurencia-k15 P3-5: a
    front után elcsendesedés), onnan a végig lineárisan (amplitúdóban) a dB-ig erősödik. Az
    ffmpeg-kifejezés (_crescendo) ugyanezt számolja."""
    if not _crescendo_on(c):  # mint a _crescendo (Codex k16 #6: üres ablaknál nullával osztott)
        return 1.0
    a, b, db = c[:3]
    lull = c[3] if len(c) > 3 else 0.0
    k0, k1 = 10 ** (lull / 20), 10 ** (db / 20)
    if t < a:
        return 1 + (k0 - 1) * min(max((t - a + LULL_RAMP_S) / LULL_RAMP_S, 0.0), 1.0)
    return k0 + (k1 - k0) * min(max((t - a) / (b - a), 0.0), 1.0)


def _crescendo(c) -> str:
    """A normálás után, a limiter előtt: `c` = (kezdet, vég, dB[, lull_dB]) – crescendo_factor
    ffmpeg-kifejezésként."""
    if not _crescendo_on(c):
        return ""
    a, b, db = c[:3]
    lull = c[3] if len(c) > 3 else 0.0
    k0, k1 = 10 ** (lull / 20), 10 ** (db / 20)
    if not lull:
        return f"volume='1+{k1 - 1:.4f}*clip((t-{a:.3f})/{b - a:.3f},0,1)':eval=frame,"
    return (f"volume='if(lt(t,{a:.3f}),1+{k0 - 1:.4f}*clip((t-{a - LULL_RAMP_S:.3f})/"
            f"{LULL_RAMP_S:.3f},0,1),{k0:.4f}+{k1 - k0:.4f}*clip((t-{a:.3f})/{b - a:.3f},0,1))'"
            f":eval=frame,")


def _swell(swell: tuple[float, float] | None) -> str:
    if not swell or not swell[1]:
        return ""
    at, db = swell
    k = 10 ** (db / 20) - 1
    return f"volume='1+{k:.4f}*clip((t-{at:.3f})/{SWELL_RAMP_S},0,1)':eval=frame,"


def photo_duck_windows(tl: Timeline) -> list[tuple[float, float]]:
    """A fotókártyák ideje (a film másodpercében): alattuk a zene is lehalkul (konkurencia-k10
    P2-5: a referenciában az összevetés alatt csend van, nálunk végig egy zenefal szólt, LRA
    6,6 LU). A kártya a fejezet idejének `card_start` (photos.CARD_DELAY) részétől látszik."""
    from .photos import card_start_frame

    return [(_seconds(tl, card_start_frame(cap, tl)), _seconds(tl, tl.caption_window(cap)[1]))
            for cap in tl.captions  # a kártya előtt (az esemény alatt) a zene még szól
            if cap.photo and cap.show and cap.photo.get("mode", "card") == "card"]


def duck_lead(c: Cue) -> float:
    """Ennyivel az effekt előtt kezd halkulni a zene: a cue `duck_lead`-je, alapból DUCK_LEAD_S
    (TikTok-k3, #287: 0 – a lehalkítás az effekt beúszásával együtt indul, nem előtte)."""
    return DUCK_LEAD_S if c.duck_lead is None else c.duck_lead


class Duck(NamedTuple):
    """A zene lehalkításának ablaka (a videó másodpercében): `a`-tól DUCK_LEAD_S alatt `db`-ig
    halkul, `b` után DUCK_RELEASE_S alatt áll vissza (review Fowler 2: (a, b) és (a, b, dB)
    tuple-ök helyett)."""
    a: float
    b: float
    db: float = DUCK_DB


def duck_windows(cues: list[Cue]) -> list[Duck]:
    """A zene lehalkításának ablakai az effektek alatt. A zene már az esemény előtt elhalkul:
    „levegővétel” (Constantinople KA1). #186 (kritika-k20 P3-9: a front után 4:28,8–4:30
    −23 LUFS-es lyuk): a visszaállás az effekt kiúszásával együtt indul, nem utána – amíg az
    effekt halkul, a zene erősödik (DUCK_RELEASE_S alatt), nem marad mindkettő halk; k21
    (kritika-k21 P3-6): DUCK_EXIT_LEAD_S-mal a kiúszás előtt. TikTok-k3 (#287): a cue saját
    `duck_lead`-je és `duck_db`-je szerint."""
    return [Duck(max(c.start - duck_lead(c), 0.0),
                 max(c.end - c.fade_out - DUCK_EXIT_LEAD_S, c.start),
                 DUCK_DB if c.duck_db is None else c.duck_db)
            for c in cues if c.kind == "sfx" and c.duck]


def duck_gain(ducks: "list[Duck] | list[tuple[float, float]]") -> str:
    """A zene hangereje (ffmpeg-kifejezés, t a videó ideje): az ablak elejétől DUCK_LEAD_S
    alatt lágyan (smoothstep) az ablak mélységéig halkul, az ablak vége után DUCK_RELEASE_S
    alatt áll vissza; átfedő ablakoknál a mélyebb lehalkítás érvényes. A (kezdet, vég) pár
    (pl. a fotókártyák ablaka) DUCK_DB mélységű."""
    if not ducks:
        return "1"
    terms = []
    for w in (Duck(*w) for w in ducks):
        d = (f"clip((t-{w.a:.3f})/{DUCK_LEAD_S},0,1)*clip(({w.b:.3f}+{DUCK_RELEASE_S}-t)"
             f"/{DUCK_RELEASE_S},0,1)")
        # smoothstep d²(3−2d); a d-t háromszor írjuk ki (az st/ld-vel a kiértékelés sorrendje
        # a szorzásban nem garantált)
        terms.append(f"{w.db:.4f}*({d})*({d})*(3-2*({d}))")
    expr = terms[0]
    for other in terms[1:]:
        expr = f"min({expr},{other})"
    return f"pow(10,({expr})/20)"


def preview_window(cues: list[Cue], t0: float, t1: float) -> list[Cue]:
    """Próbarenderhez: a [t0, t1) szakaszba eső cue-k, a szakasz elejéhez tolva (a
    korábban kezdődők a fájl megfelelő pontjáról indulnak)."""
    out = []
    for c in cues:
        if c.end <= t0 or c.start >= t1:
            continue
        # az áttűnések az eredeti cue idejében maradnak: a gráf előbb a teljes cue-t
        # áttűnteti, és csak utána vágja ki a próba szakaszát (clip, full)
        out.append(replace(c, start=max(c.start - t0, 0.0), end=min(c.end, t1) - t0,
                           clip=c.clip + max(t0 - c.start, 0.0),
                           full=c.full if c.full is not None else c.end - c.start))
    return out


def extend_tail(cues: list[Cue], length: float, tail: float) -> list[Cue]:
    """A videó végéig szóló cue-k (zene, alapzaj) meghosszabbítása a visszatekerés
    idejére; a teljes hossz (full) is nő, így a kiúszás az új végre kerül, nem a régire
    (különben a meghosszabbítás néma maradna)."""
    out = []
    for c in cues:
        if c.end >= length - 0.01:
            full = (c.full if c.full is not None else c.end - c.start) + tail
            c = replace(c, end=c.end + tail, full=full)
        out.append(c)
    return out


def film_length(c: Cue, source_len: float) -> float:
    """Ennyi ideig (a videóban, s) szól a cue fájlja a `skip` után: a tempóhoz illesztett darab
    (`fit_end`) a végével és a FIT_TAIL_S-os lecsengéssel, a többi a teljes hátralévő részével
    (Fowler k19 #14: a hangellenőrzés forrás- és film-másodpercet kevert)."""
    if c.fit_end is None:
        return source_len - c.skip
    return (min(c.fit_end, source_len) - c.skip) / fit_tempo(c) + FIT_TAIL_S


def fit_to_video(c: Cue, *, film_len: float, intro: float, tail: float) -> Cue:
    """A tempóhoz illesztett zene (`fit_end`) a kész videó szerint (Codex k19 #3: az előnézet csak
    a film hosszához illesztette, és a nyitás hosszával elcsúszott): a tempó és a teljes hossz a
    nyitással és a film utáni résszel együtt, a film elején induló zene `clip`-je a nyitással
    később – a `preview_window` ebből vág. Más cue változatlan."""
    if c.kind != "music" or c.fit_end is None:
        return c
    whole = shift_for_intro(extend_tail([c], film_len, tail)[0], intro)
    return replace(c, tempo=fit_tempo(whole), full=whole.full,
                   clip=c.clip + (intro if c.start == 0.0 else 0.0))


def shift_for_intro(c: Cue, intro: float) -> Cue:
    """A videó elé tett nyitás miatt minden cue később indul, kivéve az alapzajt és a film
    elején induló zenét: azok már a nyitás alatt is szólnak (kritika-5: zene nélkül a
    hook néma volt), és ennyivel hosszabbak."""
    if c.kind == "ambience" or (c.kind == "music" and c.start == 0.0):
        full = (c.full if c.full is not None else c.end - c.start) + intro
        return replace(c, end=c.end + intro, full=full)
    return replace(c, start=c.start + intro, end=c.end + intro)


END_FADE_CUT_S = 0.2  # a kiúszás utolsó ennyi másodperce END_FADE_DB-ről lineárisan csendre


def end_fade_db_expr(start: float, length: float) -> str:
    """A záró kiúszás erősítése decibelben, ffmpeg-kifejezésként (`t`: a keverék ideje):
    `start`-tól `length` alatt egyenletesen END_FADE_DB-ig (k19, #143). Fowler k19-2 #8: ugyanez a
    szöveg kerül a szűrőbe, a teszt ezt értékeli ki."""
    return f"{END_FADE_DB}*min(max((t-{start:.3f})/{length},0),1)"


def end_fade_gain(start: float, length: float) -> str:
    """A záró kiúszás ffmpeg-szűrője (end_fade_db_expr, kockánként), a végén END_FADE_CUT_S-os
    lineáris elhalkítással csendre (Fowler k19 #18: −48 dB-ről kemény vágás volt); a vágás nem
    kezdődhet a kiúszás előtt."""
    cut = start + max(length - END_FADE_CUT_S, 0.0)
    return (f"volume='pow(10,{end_fade_db_expr(start, length)}/20)':eval=frame,"
            f"afade=t=out:st={cut:.3f}:d={min(END_FADE_CUT_S, length)}")


SEAM_FADE_S = 0.008  # körbefutó sáv: a keverék két vége ennyi alatt nullára (TikTok-k6, #316)


def seam_fade(total: float, length: float = SEAM_FADE_S) -> str:
    """A körbefutó sáv vágásának úsztatása (TikTok-k6 #316, kritika-tiktok-k5 P3-5: az utolsó minta
    −0,062, az első 0 – kattanás): a keverék első és utolsó `length` másodperce lineárisan
    nulláról, illetve nullára. A zene saját kiúszása a videó vége után ért volna véget (a cue
    vége a nyitás miatt túlnyúlt a vágáson), ezért a teljes keverék kapja, a normálás után."""
    return (f"afade=t=in:d={length}:curve=tri,"
            f"afade=t=out:st={max(total - length, 0.0):.4f}:d={length}:curve=tri")


def _t(seconds: float) -> str:
    """Idő az ffmpeg-gráfba, fix tizedes alakban: a `repr` egy 1e-13-os kivágást `9.9e-14`-ként
    írt, amit az atrim nem fogad el (2026-11-05, TikTok-próbaklip: „Invalid argument”). A
    szokásos értékek alakja nem változik (a kész keverék gráfja ugyanaz marad)."""
    s = repr(float(seconds))
    return s if "e" not in s else f"{seconds:.6f}"


def ffmpeg_audio_graph(cues: list[Cue], *, total: float, ducks: "list[Duck]",
                       audio_dir: Path, swell: tuple[float, float] | None = None,
                       crescendo: tuple[float, float, float] | None = None,
                       end_fade_s: float = 0.0, loop: bool = False) -> tuple[list[str], str]:
    """(bemeneti fájlok, filter_complex): cue-nként vágás, áttűnés, hangerő, késleltetés;
    a zene az effektek alatt halkabb; a végén keverés és hangosságnormálás → [aout].
    `swell` (kezdet s, dB): a normálás után innen hangosabb (az epilógus a film csúcsa,
    arXiv-k5 S4: a „végén nagyot szóló” ív); a limiter a csúcsot így is −1,5 dB-n tartja.
    `crescendo` (kezdet, vég, dB): a jelen felé erősödik (k14, #65, `_crescendo`).
    `end_fade_s`: a végén a teljes keverék ennyi alatt úszik ki (k18, #134).
    `loop`: körbefutó sáv – a két vége nullára fut (seam_fade, TikTok-k6 #316)."""
    duck = duck_gain(ducks)
    parts, labels = [], []
    for i, c in enumerate(cues):
        dur = c.end - c.start
        full = c.full if c.full is not None else dur
        tempo = fit_tempo(c)
        trim = ([f"atrim=start={_t(c.skip)}", "asetpts=PTS-STARTPTS", f"atempo={tempo:.5f}",
                 f"atrim=duration={_t(full)}"] if tempo != 1.0
                else [f"atrim=start={_t(c.skip)}:duration={_t(full)}"])
        chain = (["aloop=loop=-1:size=2147483647"] if c.loop else []) + [
                 *trim, "asetpts=PTS-STARTPTS",
                 "aformat=sample_rates=48000:channel_layouts=stereo"]
        if c.level:  # a halk és hangos részek kiegyenlítése, 1 s-os keretekben, lassan
            chain.append(LEVELLER)
        curve = SFX_CURVE if c.kind == "sfx" else FADE_CURVE
        if c.fade_in:
            chain.append(f"afade=t=in:d={_t(c.fade_in)}:curve={curve}")
        if c.fade_out:
            chain.append(f"afade=t=out:st={_t(max(full - c.fade_out, 0.0))}:d={_t(c.fade_out)}"
                         f":curve={curve}")
        if c.clip or full != dur:  # próba: a teljes cue-ból a szakasz kivágása
            chain += [f"atrim=start={_t(c.clip)}:duration={_t(dur)}", "asetpts=PTS-STARTPTS"]
        chain.append(f"volume={c.gain_db}dB")
        ms = round(c.start * 1000)
        chain.append(f"adelay={ms}|{ms}")
        if c.kind == "music":  # lehalkítás az effektek alatt (a késleltetés utáni időben)
            chain.append(f"volume='{duck}':eval=frame")
        parts.append(f"[{i}:a]" + ",".join(chain) + f"[c{i}]")
        labels.append(f"[c{i}]")
    # a nyitó zene felúszása a normálás UTÁN is (9. kör, kritika-k9 P2-8: a loudnorm dinamikus
    # módja a halk elejét visszaerősítette, a kórus 1 s alatt 15 LU-t ugrott)
    # csak a film elején induló, kiegyenlített (`level`) zenénél, és nem próbaklipen (ott a cue a
    # próba elejére tolódik, review k9); a TikTok körbefutó elején a cue saját felúszása elég
    opening = max((c.fade_in for c in cues if c.kind == "music" and c.start == 0.0
                   and c.clip == 0.0 and c.level), default=0.0)
    fade = (f"volume='if(lt(t,{opening}),pow(10,{OPENING_FLOOR_DB}*(1-t/{opening})/20),1)'"
            f":eval=frame," if opening else "")
    # apad: a hang sosem rövidebb a videónál (a -shortest különben levágná a végét). A vágás
    # mintaszámra megy, nem időbélyegre: a k10-es adatnál (nyitó .ogg + körbefutó madárhang +
    # loudnorm) az `atrim=duration` sosem vágott, az apad végtelen csendje órákig keveredett
    mix = (f"{''.join(labels)}amix=inputs={len(cues)}:normalize=0:duration=longest,"
           f"apad,atrim=end_sample={round(total * MIX_RATE)},"
           f"{NORMALIZE},{RETIME}{fade}{_crescendo(crescendo)}{_swell(swell)}{LIMIT}"
           + (f",{end_fade_gain(max(total - end_fade_s, 0.0), end_fade_s)}"
              if end_fade_s else "") + (f",{seam_fade(total)}" if loop else "") + "[aout]")
    return [str(audio_dir / c.file) for c in cues], ";".join([*parts, mix])
