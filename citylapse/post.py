"""Utómunka ffmpeg-gel: színkorrekció és vignetta a háttérképen, rá a feliratréteg.

A feliratok külön, átlátszó rétegben renderelődnek, hogy a mélységélesség (tilt-shift)
és a vignetta ne hasson rájuk.
"""

import math
from dataclasses import dataclass, fields
from fractions import Fraction
from typing import NamedTuple

from .interp import piecewise, smoothstep, validate_keys


class FrameError(ValueError):
    pass


def check_frame_pairs(world: list[str], overlay: list[str],
                      expected: int | None = None) -> int:
    """A háttér- és feliratkockák pontosan a 0001.png, 0002.png, … nevek legyenek (az
    ffmpeg `%04d.png` mintája), mindkét rétegben ugyanazok, és ha megadott, `expected`
    darab — különben egy megszakadt render csonkán, de „teljes” hosszal kerülne a videóba."""
    if not world:
        raise FrameError("nincs lerenderelt képkocka")
    if sorted(world) != sorted(overlay):
        missing = sorted(set(world) ^ set(overlay))[:5]
        raise FrameError(f"a háttér- és feliratkockák eltérnek (pl. {missing})")
    # halmazként: a betűrendes rendezés 10000.png-t 1001.png elé tenné
    if set(world) != {f"{i:04d}.png" for i in range(1, len(world) + 1)}:
        raise FrameError("a képkockák nevei nem folytonosak 0001.png-től (4 jegyű sorszám)")
    if expected is not None and len(world) != expected:
        raise FrameError(f"{len(world)} képkocka van, {expected} kellene (megszakadt render?)")
    return len(world)


def film_count(total_frames: int, step: int) -> int:
    """A film lerenderelt kockái lépésközzel (= Timeline.render_frames: minden `step`-edik, és
    az utolsó mindig – Codex k20-2 #1)."""
    return len(range(0, total_frames, step)) + (1 if (total_frames - 1) % step else 0)


def rendered_prologue(*, total_count: int, total_frames: int, step: int, n_pro: int) -> int:
    """A lerenderelt kockák közül ennyi a nyitó prológusé: `n_pro`, ha a film (lépésközzel
    ritkított) kockái mellett tényleg ott van, különben 0 (k20: az előnézet a post.json-t is
    megkapja, de prológust nem renderel – a compose a klip végét prológusnak vette, és 16,6
    kocka/s-mal, lassítva rakta össze). Ha a film kockái mellett a prológusnak csak egy része
    van meg, az hiba (Fowler k20 #11: csendben prológus nélkülinek vette volna)."""
    film = film_count(total_frames, step)
    if film < total_count < film + n_pro:
        raise ValueError(f"a prológus hiányos: {total_count - film} kocka a {n_pro}-ból "
                         f"(a film {film} kockája után)")
    return n_pro if total_count >= film + n_pro else 0


def rendered_epilogue(*, total_count: int, total_frames: int, step: int, n_pro: int,
                      n_epi: int) -> int:
    """A lerenderelt kockák végéből ennyi az epilógus saját kockáié (k23, #234): `n_epi`, ha a
    film és a prológus után mind megvan, 0, ha egy sincs (régebbi render, előnézet); részben
    hiba."""
    film = film_count(total_frames, step)
    if not n_epi or total_count <= film + n_pro:
        return 0
    if total_count != film + n_pro + n_epi:
        raise ValueError(f"az epilógus kockái hiányosak: {total_count - film - n_pro} a "
                         f"{n_epi}-ból")
    return n_epi


def rendered_closing(*, total_count: int, total_frames: int, step: int, n_pro: int,
                     n_close: int) -> int:
    """A lerenderelt kockák végéből ennyi a saját záró visszatekerésé (Szfv k16, #547): `n_close`,
    ha a film és a prológus után ott van, 0, ha nincs (régebbi render, előnézet)."""
    film = film_count(total_frames, step)
    if not n_close or total_count < film + n_pro + n_close:
        return 0
    return n_close


def rendered_tail(*, total_count: int, total_frames: int, step: int, n_pro: int,
                  n_epi: int) -> tuple[int, int]:
    """(prológus, epilógus) – a lerenderelt film utáni kockák (Fowler/Google k23 #5: a compose
    egy hívással kapja, a sorrend – előbb az epilógus leválasztása – itt van)."""
    epi = rendered_epilogue(total_count=total_count, total_frames=total_frames, step=step,
                            n_pro=n_pro, n_epi=n_epi)
    return rendered_prologue(total_count=total_count - epi, total_frames=total_frames, step=step,
                             n_pro=n_pro), epi


def preview_rate(count: int, total_frames: int, fps: int) -> str:
    """ffmpeg-ráta, amellyel `count` lerenderelt kocka ugyanannyi ideig tart, mint a teljes
    (`total_frames` kockás) videó, akármekkora a lépésköz."""
    rate = Fraction(count * fps, total_frames)
    return f"{rate.numerator}/{rate.denominator}"


# Paris PL2: olívásabb, kevésbé „Cities: Skylines” zöldek (kevesebb cián és kék a zöldekben);
# konkurencia-k10 P3-9: a kép 60–70%-a olívzöld volt, a víz palaszürke – enyhébb olívtolás, a
# cián/kék (víz) tisztább
OLIVE = ("selectivecolor=greens=0 0.02 0.08 0:yellows=0 0 0.05 0"
         ":cyans=-0.05 0 0.06 0:blues=-0.05 0 0.05 0")
# konkurencia-k10 P3-9 (History in 3D): hűvös árnyék, meleg csúcsfény – a terrakotta tetők a
# kékesszürke párával kiegészítő színpárt alkotnak
SPLIT_TONE = "colorbalance=rs=-0.03:bs=0.05:rh=0.04:bh=-0.03"
# Paris PL1: erősebb vignetta (makett-hatás; a PI/7 helyett). Az eltolt középpontot (x0/y0)
# kipróbáltuk: az ffmpeg a távoli sarkokat feketére vágja, ezért szimmetrikus maradt
VIGNETTE = "vignette=angle=PI/6"
# a fejezetek megállásai alatt erősebb vignetta: a kép széle sötétül, a téma (a kép közepén)
# világos marad (issue #16, konkurencia-k11: a NYC-videóban a kiemelés alatt a kép többi része
# a fényesség 63–77%-ára sötétül)
SPOTLIGHT_ANGLE, SPOTLIGHT_RAMP_S = 0.8, 0.5  # 0,95 a teljes képet sötétítette (állókép)


VIGNETTE_ANGLE = math.pi / 6  # = VIGNETTE


def spotlight_vignette(windows: list[tuple[float, float]], ramp: float = SPOTLIGHT_RAMP_S,
                       spot: float = SPOTLIGHT_ANGLE) -> str:
    """vignette-szűrő időfüggő szöggel (s-ban megadott ablakokban erősebb, `spot` szögig); ablak
    nélkül a régi."""
    if not windows:
        return VIGNETTE
    base = VIGNETTE_ANGLE
    terms = "+".join(f"clip((t-{a})/{ramp},0,1)*clip(({b}-t)/{ramp},0,1)" for a, b in windows)
    return f"vignette=angle='{base:.4f}+{spot - base:.4f}*min(1,{terms})':eval=frame"


def spotlight_angle(output: dict | None) -> float:
    """A fejezetmegállások vignettájának szöge: a konfig `output.vignette.spotlight_angle`-je
    (Sydney k3 P3-4), alapból SPOTLIGHT_ANGLE."""
    return float(((output or {}).get("vignette") or {}).get("spotlight_angle", SPOTLIGHT_ANGLE))


def vignette_gain(angle: float, x: float, y: float, aspect: float = 16 / 9) -> float:
    """Az ffmpeg `vignette` szűrőjének (alapbeállítás: középen, előre) szorzója a kép (x, y)
    pontjában (0..1, a bal felső sarok 0, 0): cos(angle · d / dmax)⁴, ahol d a középponttól mért
    távolság, dmax a sarokig (az ffmpeg vf_vignette.c képlete). Sydney k3 P3-4: a plan_check ezzel
    méri, mennyire sötét a közeli képek felső harmada."""
    dx, dy = (x - 0.5) * aspect, y - 0.5
    d = math.hypot(dx, dy) / math.hypot(0.5 * aspect, 0.5)
    return math.cos(min(angle * d, math.pi / 2)) ** 4


def grade_filter(*, vignette: bool | str = True, saturation: float | str = 0.98,
                 contrast: float = 1.05) -> str:
    """A háttérréteg színkorrekciója (filterlánc, címkék nélkül). A `saturation` lehet
    időfüggő ffmpeg-kifejezés is (pl. a front alatti deszaturálás, citylapse.war)."""
    grade = []
    if isinstance(saturation, str):
        grade.append(f"eq=saturation='{saturation}':contrast={contrast}:eval=frame")
    elif saturation != 1.0 or contrast != 1.0:
        grade.append(f"eq=saturation={saturation}:contrast={contrast}")
    grade.append(SPLIT_TONE)
    grade.append(OLIVE)
    if vignette:  # str: időfüggő vignetta (spotlight_vignette)
        grade.append(vignette if isinstance(vignette, str) else VIGNETTE)
    return ",".join(grade)


def post_cuts(timeline) -> list[list[int]]:
    """A post.json `cuts`-a (a prepare írja, a compose olvassa): vágásonként [a fekete első
    kockája a film elejétől, elsötétülés, fekete, kivilágosodás], mind kockában
    (timeline.Cut.fade_frames)."""
    return [[c.frame - timeline.frame_start, *c.fade_frames(timeline.fps)] for c in timeline.cuts]


def cut_fade_windows(cuts: list[list[int]], fps: int
                     ) -> list[tuple[float, float, float, float]]:
    """A vágások áttűnése másodpercben, a film elejétől: (az elsötétülés eleje, a fekete eleje,
    a kivilágosodás eleje, a kivilágosodás vége). Bemenet vágásonként [a fekete első kockája,
    elsötétülés, fekete, kivilágosodás], mind kockában (a prepare post.json `cuts`-a:
    timeline.Cut.frame − frame_start és Cut.fade_frames; Fowler/Google P3-12: egy kerekítés, a
    kockák a Cut.zone-nal azonosak)."""
    return [((frame - fade_out) / fps, frame / fps, (frame + black) / fps,
             (frame + black + fade_in) / fps) for frame, fade_out, black, fade_in in cuts]


def cut_fade_filter(cuts: list[list[int]], fps: int, offset: float = 0.0) -> str:
    """A vágások áttűnése ffmpeg-szűrőláncként (2026-11-09; vesszővel kezdődik, üres lista: ""),
    a `cut_fade_windows` ablakaival; az `offset` (s) a próbaklip eleje a filmben. Az elsötétülés
    a `fade` kimenő ága, ami a végén feketén marad – az `enable` ablaka a fekete végéig tart,
    utána a kép érintetlen; a kivilágosodás a bemenő ág a saját ablakában. Az ablakok fél
    kockánál zárulnak, így kocka nem esik a határukra. A feliratréteg rárakása után fut: az egész
    kép sötétül, a HUD és a cím is.

    Próbaklipnél (Codex P2-1): a klip eleje előtt véget érő áttűnés kimarad; a klip elejét metsző
    áttűnés a film idejében számol – a lánc a kockák idejét `offset`-tel a film idejére tolja
    (setpts), a `fade` így a klip első kockáján is a helyes fényességet adja (negatív `st`-t az
    ffmpeg nem fogad el), a végén visszatolja."""
    h = 0.5 / fps
    parts = []
    for a, t, b, e in cut_fade_windows(cuts, fps):
        if e <= offset:  # a klip előtt véget ért
            continue
        parts.append(f"fade=t=out:st={a:.4f}:d={t - a:.4f}:enable='between(t,{a - h:.4f},"
                     f"{b - h:.4f})'")
        parts.append(f"fade=t=in:st={b:.4f}:d={e - b:.4f}:enable='between(t,{b - h:.4f},"
                     f"{e - h:.4f})'")
    if not parts:
        return ""
    if offset:
        parts = [f"setpts=PTS+{offset:.4f}/TB", *parts, f"setpts=PTS-{offset:.4f}/TB"]
    return "".join(f",{p}" for p in parts)


def video_filter(*, vignette: bool | str = True, saturation: float | str = 0.98,
                 contrast: float = 1.05, pix_fmt: str | None = "yuv420p",
                 credits: tuple[float, float] | None = None, card_input: int = 2,
                 fades: str = "") -> str:
    """filter_complex: [0:v] = háttér, [1:v] = átlátszó feliratréteg → [out].
    `pix_fmt=None`: nincs kimeneti formátumkényszer (állóképekhez). `credits` = (kezdet, vég)
    másodpercben: a forráskártya (átlátszó PNG, a `card_input`. bemenet; issue #36) ekkor
    CREDITS_FADE_S be- és kiúszással kerül a képre (a helyi ffmpeg-ben nincs drawtext). A
    `fades` (cut_fade_filter) a kész képre, a formátumkényszer előtt."""
    base = grade_filter(vignette=vignette, saturation=saturation, contrast=contrast)
    fmt = f"{fades},format={pix_fmt}" if pix_fmt else fades
    if credits is None:
        return f"[0:v]{base}[bg];[bg][1:v]overlay=format=auto{fmt}[out]"
    start, end = credits
    fade = CREDITS_FADE_S
    return (f"[0:v]{base}[bg];[bg][1:v]overlay=format=auto[v0];"
            f"[{card_input}:v]format=rgba,fade=t=in:st={start}:d={fade}:alpha=1,"
            f"fade=t=out:st={end - fade}:d={fade}:alpha=1[cr];"
            f"[v0][cr]overlay=enable='between(t,{start},{end})'{fmt}[out]")


def rewind_frames(count: int, *, seconds: float, fps: int, hold: float = 0.0,
                  keys: "list[tuple[float, float]] | None" = None) -> list[int]:
    """Visszatekerős záráshoz (a hasonló videók mintájára): a lerenderelt kockák
    sorszámai visszafelé, egyenletesen ritkítva `seconds` másodpercre, az utolsótól az
    elsőig (az üres tájig). Kevés kockánál mind. `hold` másodpercig előbb a mai városon
    áll meg (a `seconds`-ba beleszámít). `keys` (Szfv k16, #547: „a visszatekerés a végén
    rohan”; a timeline kulcsai, [kocka, év]): az évek egyenletesen fogynak (év/s állandó), nem a
    kockák – a kockaszegény középkor nem pörög el több száz év/s-mal."""
    keep = min(round(hold * fps), round(seconds * fps))
    if keep:
        return [count] * keep + rewind_frames(count, seconds=seconds - keep / fps, fps=fps,
                                               keys=keys)
    n = round(seconds * fps)
    if n <= 1:  # túl rövid: legfeljebb egy (az üres táj) kocka
        return [1][:n]
    if keys and keys[-1][0] == count:
        return _rewind_by_year(count, n, keys)
    if count <= n:
        return list(range(count, 0, -1))
    return [round(count - (count - 1) * k / (n - 1)) for k in range(n)]


def _rewind_by_year(count: int, n: int, keys: "list[tuple[float, float]]") -> list[int]:
    """`n` kocka a film kockáiból visszafelé úgy, hogy a kijelzett év egyenletesen fogyjon (a
    kulcsok közt lineárisan; az álló évű szakaszon az első kockája)."""
    pts = [(float(f), float(y)) for f, y in keys]
    y_hi, y_lo = pts[-1][1], pts[0][1]

    def frame_of(year: float) -> int:
        for (f0, y0), (f1, y1) in zip(pts, pts[1:], strict=False):
            if y0 <= year <= y1:
                f = f0 if y1 == y0 else f0 + (f1 - f0) * (year - y0) / (y1 - y0)
                return min(max(round(f), 1), count)
        return 1 if year <= y_lo else count
    return [frame_of(y_hi - (y_hi - y_lo) * k / (n - 1)) for k in range(n)]


def teaser_filter(*, n: int, card_fade: float, seconds: float, fade_in: bool = True,
                  fade_out: bool = True) -> str:
    """A nyitó teaser szűrője ([0:v] a mai város háttérrétege, [1:v] a címkártya): a háttér
    utolsó kockája kitart (tpad), így kevés renderelt kockánál is pontosan n kocka lesz –
    a hang és a fejezetjelek ennyivel csúsznak."""
    # a kiúszás csak a kártyáé (alfa): a kép nem sötétül el a film előtt (kritika-ej3 P2:
    # a cím után 0,4 s fekete volt)
    out = f",fade=t=out:st={seconds - card_fade}:d={card_fade}:alpha=1" if fade_out else ""
    return (f"[0:v]{grade_filter()},tpad=stop_mode=clone:stop={n}[bg];"
            f"[1:v]format=rgba,fade=t=in:st=0.3:d={card_fade}:alpha=1{out}[t];"
            f"[bg][t]overlay=shortest=1,trim=end_frame={n},"
            + (f"fade=t=in:d={card_fade}," if fade_in else "")
            + "format=yuv420p[out]")


HOOK_SECONDS, INTRO_REWIND_SECONDS, TITLE_SECONDS = 3.0, 2.0, 2.5
RENDERED_FILM_HEAD = 1  # a renderelt kockák sorszámozásában a film első kockája (a compose-ban)
INTRO_SECONDS = HOOK_SECONDS + INTRO_REWIND_SECONDS + TITLE_SECONDS  # a hang ennyivel csúszik


def trimmed_prologue(prologue: list[int], trim_s: float, fps: int) -> list[int]:
    """A prológus kockái az utolsó `trim_s` másodperc nélkül (az epilógus ott áll meg)."""
    cut = round(trim_s * fps)
    if cut and prologue and cut >= len(prologue):
        raise ValueError(f"az epilógus trim_s ({trim_s} s) nem hosszabb a prológusnál")
    return prologue[:-cut] if cut else prologue


def epilogue_frames(prologue: list[int]) -> list[int]:
    """A prológus kockái az epilógushoz: az első (a nyitó, évszám nélküli állókép, k18 #121) nélkül,
    így a pörgő évszám az epilógusban és a 2026-os záróképen is látszik (Codex k18 #2)."""
    return prologue[1:] if len(prologue) > 1 else prologue


class EpilogueParts(NamedTuple):
    """Az epilógus szakaszai (kockasorszámok), sorrendben (Fowler k19 #15: a hosszuk eddig a
    terv, az újraépülés kezdete és a kitartás-ellenőrzés három helyén külön számolódott). A
    mezők sorrendje az epilógus sorrendje: az epilogue_parts, az epilogue_positions és a spans
    is ebből fűz (Fowler/Google k24 #5)."""
    title_hold: list[int]  # csak a városnév áll, évszám nélkül (k24, a nyitó állókép)
    start_hold: list[int]  # a cím és 2026 áll (k19, #139)
    back: list[int]  # vissza a kezdetekig
    hold: list[int]  # a kezdeteknél áll
    rebuild: list[int]  # újra kiépül, lágyan (k19, #140)
    end_hold: list[int]  # a kiépült mai város áll a sötétedés előtt

    def spans(self) -> dict[str, slice]:
        """Szakaszonként a helye az epilógus kockasorában (epilogue_plan, epilogue_positions)."""
        out, a = {}, 0
        for name, part in zip(self._fields, self, strict=True):
            out[name] = slice(a, a + len(part))
            a += len(part)
        return out


HOLD_PARTS = ("title_hold", "start_hold", "hold", "end_hold")  # egy helyben álló szakaszok
EPILOGUE_HOLD_S = 2.5  # a kezdeteknél ennyit áll (output.epilogue.hold_s)
EPILOGUE_REBUILD_S = 3.0  # az újraépülés alapértelmezett hossza (output.epilogue.rebuild_s)


@dataclass(frozen=True)
class EpilogueSpec:
    """Az `output.epilogue` epilogue_parts-kulcsai és alapértékei egy helyen (Fowler/Google k24
    #5: az alapértékek eddig az epilogue_parts szignatúrájában és az epilogue_positions
    `s.get(…)` hívásaiban külön éltek)."""
    back_s: float | None = None  # a visszaút hossza (alapból a prológusé)
    hold_s: float = EPILOGUE_HOLD_S
    rebuild_s: float = EPILOGUE_REBUILD_S
    end_hold_s: float = 0.0
    trim_s: float = 0.0
    start_hold_s: float = 0.0
    title_hold_s: float = 0.0
    rebuild_curve: list[list[float]] | None = None

    def hold_frames(self, fps: int) -> dict[str, int]:
        """A kitartások kockaszáma szakaszonként (HOLD_PARTS)."""
        return {name: round(getattr(self, f"{name}_s") * fps) for name in HOLD_PARTS}


EPILOGUE_KEYS = tuple(f.name for f in fields(EpilogueSpec))


def epilogue_spec(spec: dict | None) -> dict:
    """Az `output.epilogue` epilogue_parts-kulcsai (a jegyzetek és a plan_check `rebuild_eras`-a
    nélkül; Fowler k21-1 #7: az epilogue_parts eddig egy csak törölt paramétert kapott)."""
    return {k: v for k, v in (spec or {}).items() if k in EPILOGUE_KEYS}


def epilogue_parts(prologue: list[int], *, fps: int, smooth_from: int | None = None,
                   **spec) -> EpilogueParts:
    """A film vége (5. kör, a tulajdonos): a mai városból egy kameraállásban vissza az
    „icurka-picurka” kezdetekig (a prológus kockái előre: 2025 → 1690), ott `hold_s`-ig áll,
    majd `rebuild_s` alatt újra kiépül (a prológus visszafelé, ritkítva) – a bal alsó
    évszám végig követi. `back_s`: a visszaút hossza (alapból a prológusé). `start_hold_s`
    (k19): az első kocka (a cím és 2026) ennyit áll, mielőtt a visszaszámolás indul; előtte
    `title_hold_s`-ig a nyitó állókép (a prológus első kockája: csak a városnév, évszám nélkül;
    k24, a tulajdonos: „a végén a visszatekerés előtt örülnék a szentendre kiírásnak 2026 nélkül
    1 másodpercig” … „azt is kitartjuk még egy picit, és utána megy vissza”).
    `rebuild_curve` (k20, `rebuild_curve` a prepare-ből): az újraépülés (idő-arány, kocka-arány)
    töréspontjai – a korszakok saját időt kapnak (kritika-k20 P3-8, #185: a tábor 5,5 s-ig állt,
    100–1800 egy villanás volt); nélküle lágy indulás és érkezés (smoothstep). A post.json
    epilógusa `epilogue_spec`-en át kerül ide (a `rebuild_eras` a plan_check-é).
    `smooth_from` (k23, #234): a visszaút és az újraépülés a saját, ettől a sorszámtól folytonos
    kockáit kapja (epilogue_positions: a prológus tört időpontjain renderelve), nem a prológus
    kockáit ismételve-ugorva – a prológus kamerája kockánként akár 85 m-t mozdul, az 1–2-es
    lépésköz ugráló mozgás volt. A `spec` kulcsai és alapértékei: EpilogueSpec."""
    if not prologue:
        return EpilogueParts([], [], [], [], [], [])
    s = EpilogueSpec(**spec)
    sch = _epilogue_schedule(prologue, fps=fps, spec=s)
    if smooth_from is not None:
        # k24 (#252; a tulajdonos: „a kitartás ugye nem teljes freeze, szóval felhők mozognak
        # tovább”): minden szakasz – a kitartások is – saját, folytonos sorszámú kockákat kap
        # (epilogue_positions), a kitartásokon a felhők tovább úsznak
        lengths = {**s.hold_frames(fps), "back": sch.n_back, "rebuild": sch.n_rebuild}
        out, a = {}, smooth_from
        for name in EpilogueParts._fields:
            out[name], a = list(range(a, a + lengths[name])), a + lengths[name]
        return EpilogueParts(**out)
    # `end_hold_s`: a végén a kiépült mai város még áll a sötétedés előtt (kritika-k5 P3-30);
    # k19 (a tulajdonos: „az időben előretekerés túl gyors, legyen lassabb, nyugodtabb”): az
    # újraépülés lágyan indul és érkezik
    return _assemble(prologue[0], _resample(sch.ahead[::-1], sch.n_back, sch.back_ease),
                     _resample(sch.ahead, sch.n_rebuild, sch.ease), s.hold_frames(fps))


def _assemble(title, back: list, rebuild: list, holds: dict[str, int]) -> EpilogueParts:
    """A szakaszok a mozgó részekből és a kitartások hosszából: a nyitó állókép (`title`), a
    visszaút eleje, a kezdetek (a visszaút vége) és a kész város (az újraépülés vége) áll."""
    still = {"title_hold": title, "start_hold": back[0], "hold": back[-1],
             "end_hold": rebuild[-1]}
    return EpilogueParts(**{name: [still[name]] * n for name, n in holds.items()},
                         back=back, rebuild=rebuild)


class _Schedule(NamedTuple):
    """Az epilógus visszaútjának és újraépülésének ütemezése (Fowler/Google k23 #4: az
    epilogue_parts egész és az epilogue_positions tört kockái ugyanebből)."""
    ahead: list[int]  # az újraépülés kockái (rebuild_frames); a visszaút ennek fordítottja
    n_back: int
    n_rebuild: int
    ease: object
    back_ease: object  # a visszaút egyenletes, a végén BACK_LAND_S alatt fékez (k24, #255)


# k24 (#255, kritika-k23 P3-4: 5:59-kor a visszaút teljes sebességgel ért a táborba, 8,9 → 1,5
# egy másodperc alatt): a visszaút utolsó ennyi másodpercében a sebesség egyenletesen 0-ra fogy
BACK_LAND_S = 1.5


def back_ease(share: float):
    """Egyenletes menet, az utolsó `share` részben egyenletesen fogyó sebességgel (a sebesség
    folytonos, a végén 0): u ∈ [0, 1] → a megtett út aránya."""
    a = min(max(1.0 - share, 0.0), 1.0)
    v = 2.0 / (1.0 + a)

    def ease(u: float) -> float:
        if u <= a:
            return v * u
        d = u - a
        return min(v * a + v * d - v * d * d / (2.0 * (1.0 - a)), 1.0)
    return ease


def _epilogue_schedule(prologue: list[int], *, fps: int, spec: EpilogueSpec) -> _Schedule:
    ahead = rebuild_frames(prologue, fps=fps, trim_s=spec.trim_s)
    n_back = round(spec.back_s * fps) if spec.back_s else len(ahead)
    return _Schedule(ahead, n_back, max(round(spec.rebuild_s * fps), 1),
                     _curve_ease(spec.rebuild_curve),
                     back_ease(BACK_LAND_S * fps / max(n_back - 1, 1)))


def _resample(seq: list[int], n: int, ease=lambda u: u) -> list[int]:
    n = max(n, 1)
    return [seq[min(round(ease(k / max(n - 1, 1)) * (len(seq) - 1)), len(seq) - 1)]
            for k in range(n)]


def _positions(seq: list[int], n: int, ease=lambda u: u) -> list[float]:
    """Mint a _resample, de kerekítés nélkül (a `seq` egymást követő kockák)."""
    n = max(n, 1)
    return [seq[0] + (seq[-1] - seq[0]) * ease(k / max(n - 1, 1)) for k in range(n)]


def epilogue_positions(prologue: list[int], *, fps: int, **spec) -> list[float]:
    """k23 (#234): az epilógus visszaútjának és újraépülésének kockái a prológus tört
    időpontjain (timeline-kocka), az epilogue_parts ütemezése szerint (_epilogue_schedule), de
    egyenletesen: ezeket a Blender külön rendereli (Timeline.epilogue_render_frames). A k24 óta
    (#252, a tulajdonos: „a végén a felhők mozgása ne álljon meg, a fadeout alatt is finoman élő
    maradhat a kép”; „a kitartás ugye nem teljes freeze”) a kitartások is: a városnév, a cím és
    2026, a kezdetek és a záró kitartás kockái egy helyben állnak, rajtuk csak a felhők mozognak
    (timeline.epilogue_cloud_offset). Sorrend: EpilogueParts (_assemble, mint az
    epilogue_parts)."""
    if not prologue:
        return []
    s = EpilogueSpec(**epilogue_spec(spec))
    sch = _epilogue_schedule(prologue, fps=fps, spec=s)
    parts = _assemble(float(prologue[0]), _positions(sch.ahead[::-1], sch.n_back, sch.back_ease),
                      _positions(sch.ahead, sch.n_rebuild, sch.ease), s.hold_frames(fps))
    return [round(p, 4) for part in parts for p in part]


def epilogue_cloud_frames(prologue: list[int], *, fps: int, **spec) -> list[int]:
    """Az epilógus saját kockáinként a felhők órájának eltolása kockában (Fowler/Google k24 #9:
    a runtime eddig az `epilogue_positions` lebegőpontos egyezéséből következtette ki a
    kitartást; egy lapos `rebuild_curve` a mozgó szakaszon is „kitartást” jelzett volna). A
    szerkezetből: a kitartások (HOLD_PARTS) minden kockája és a kitartás után induló mozgó
    szakasz első kockája (az a kitartott kép) egy kockával viszi tovább a felhőket; az első kocka
    0. A prepare a scene.json `timeline.epilogue_cloud_frames`-ébe írja
    (timeline.epilogue_cloud_offset)."""
    if not prologue:
        return []
    parts = epilogue_parts(prologue, fps=fps, smooth_from=0, **epilogue_spec(spec))
    held, prev = [], None
    for name, part in zip(EpilogueParts._fields, parts, strict=True):
        if name in HOLD_PARTS:
            held += [1] * len(part)
        elif part:
            held += [1 if prev in HOLD_PARTS else 0] + [0] * (len(part) - 1)
        prev = name if part else prev
    out, total = [], 0
    for k, h in enumerate(held):
        total += h if k else 0
        out.append(total)
    return out


def _curve_ease(curve: list[list[float]] | None):
    """Az újraépülés (idő-arány → kocka-arány) görbéje (0, 0) és (1, 1) között, a tesztelt
    interp.piecewise-zal (Fowler k20 review-3 #5: a saját másolata a nem növekvő töréspontokat
    sem utasította el); görbe nélkül smoothstep."""
    if not curve:
        return smoothstep
    keys = [(0.0, 0.0), *((float(t), float(k)) for t, k in curve), (1.0, 1.0)]
    validate_keys(keys)
    return lambda u: piecewise(keys, u)


def rebuild_frames(prologue: list[int], *, fps: int, trim_s: float = 0.0) -> list[int]:
    """Az újraépülés kockái a tábortól a mai városig (Fowler k20 review-3 #7: az epilogue_parts
    és a prepare görbéje egyaránt ebből): a prológus visszafelé, a nyitó állókép (epilogue_frames)
    és a `trim_s`-nyi vége nélkül – a prológus utolsó része (a tábor lebomlása,
    roman.CASTRUM_FALL_S) kimarad, a kezdeteknél a kész táboron áll meg, onnan épül újra
    (kritika-k10 P1-1: eltűnt, visszaugrott)."""
    return trimmed_prologue(epilogue_frames(prologue), trim_s, fps)[::-1]


def rebuild_curve(frames: list[int], year_of, eras: list[list[float]]) -> list[list[float]]:
    """Az újraépülés töréspontjai a korszakokból: `eras` [év, az újraépülés idejének addig eltelt
    része] párok; `frames` az újraépülés kockái (rebuild_frames), `year_of` a kocka éve.
    Eredmény: [idő-arány, kocka-arány] – az év első kockájáig ennyi idő telik. Ha két korszak
    ugyanarra a kockára esik, hiba (a görbe ott függőlegesen ugrana; Fowler k20 review-3 #6)."""
    years = [year_of(f) for f in frames]
    out, seen = [], {}
    for year, share in eras:
        idx = next((i for i, y in enumerate(years) if y >= year), len(years) - 1)
        if idx in seen:
            raise ValueError(f"epilógus: a {seen[idx]:g} és a {year:g} korszak ugyanarra a "
                             f"kockára esik (rebuild_eras)")
        seen[idx] = year
        out.append([round(float(share), 4), round(idx / max(len(years) - 1, 1), 4)])
    return out


def with_rebuild_curve(output: dict, tl) -> dict:
    """Az `output` epilógusa a korszakokból (`rebuild_eras`, év → az újraépülés idejének része)
    számolt `rebuild_curve`-vel (a prepare a post.json-ba; k20, #185). A korszakok is maradnak:
    a plan_check ezekhez méri a ténylegesen kapott időt (check_epilogue_eras). `tl`: Timeline."""
    spec = (output or {}).get("epilogue")
    if not spec or "rebuild_eras" not in spec:
        return output
    frames = rebuild_frames(tl.prologue_render_frames(), fps=tl.fps,
                            trim_s=spec.get("trim_s", 0.0))
    return {**output, "epilogue": {**spec, "rebuild_curve": rebuild_curve(
        frames, tl.year_at, spec["rebuild_eras"])}}


def epilogue_plan(prologue: list[int], *, fps: int, smooth_from: int | None = None,
                  **spec) -> list[int]:
    """Az epilógus kockái (epilogue_parts) egymás után."""
    return [f for part in epilogue_parts(prologue, fps=fps, smooth_from=smooth_from,
                                         **epilogue_spec(spec)) for f in part]


def epilogue_rebuild_at(prologue: list[int], *, fps: int, **spec) -> float:
    """Az epilógus elejétől hány másodperc múlva indul az újraépülés (ekkor jön a hangcsúcs)."""
    parts = epilogue_parts(prologue, fps=fps, **epilogue_spec(spec))
    return parts.spans()["rebuild"].start / fps


# #190 (konkurencia-k20 P2-2: a nyitó 3 s-os tartás „nem lassú kép, hanem ugyanaz a kocka
# ismételve”, a lejátszó fölötte bélyegképnek hat): a compose ismételt kockával tartott szakaszai
# (nyitó tartás, a tábor kitartása, az epilógus tartásai) lassan közelítenek – render nélkül, a
# kész kép ffmpeg-es nagyításával a kép közepére. A sebesség állandó (3 s alatt 2%, a nyitó
# tartásé pont ennyi), a tartás után a mozgásban HOLD_RELEASE_S alatt lágyan áll vissza 1,0-ra
HOLD_MIN_S = 0.5  # ennél hosszabb, azonos kockából álló szakasz számít tartásnak
HOLD_ZOOM_PER_S = 0.02 / 3.0
HOLD_ZOOM_MAX = 0.03  # a hosszú (5 s-os) záró tartás se közelítsen ennél többet
HOLD_RELEASE_S = 1.5
OPEN_FADE_S = 0.5  # a film eleje feketéből úszik elő (#190)


def hold_runs(order: list, fps: int, min_s: float = HOLD_MIN_S) -> list[tuple[int, int]]:
    """Az azonos kockák egymást követő sorozatai [a, b) indexként, ha legalább `min_s` hosszúak."""
    out, a = [], 0
    for i in range(1, len(order) + 1):
        if i == len(order) or order[i] != order[a]:
            if i - a >= max(round(min_s * fps), 2):
                out.append((a, i))
            a = i
    return out


def hold_windows(order: list, fps: int, *, offset: float = 0.0
                 ) -> list[tuple[float, float, float]]:
    """A tartások (kezdet s, utolsó kocka s, közelítés) a kockasor `offset`-tel eltolt idejében:
    a közelítés az első tartott kockán 0, az utolsón a hossz × HOLD_ZOOM_PER_S. Két közvetlenül
    egymást követő tartás (a visszatekerés végi kitartás után a cím más kockán) egy közelítés:
    külön ablakkal a második eleje az első visszaállásába esne, a nagyítás ott fogyna (Codex k20
    review-3 P2)."""
    runs: list[tuple[int, int]] = []
    for a, b in hold_runs(order, fps):
        if runs and runs[-1][1] == a:
            runs[-1] = (runs[-1][0], b)
        else:
            runs.append((a, b))
    return [(offset + a / fps, offset + (b - 1) / fps,
             min((b - 1 - a) / fps * HOLD_ZOOM_PER_S, HOLD_ZOOM_MAX))
            for a, b in runs]


def hold_zoom_expr(windows: list[tuple[float, float, float]], t: str = "t") -> str:
    """A nagyítás ffmpeg-kifejezésként (`t`: a videó ideje, s): tartásonként a kezdettől a végéig
    egyenletesen nő, utána HOLD_RELEASE_S alatt smoothstep-pel 0-ra fogy; átfedésnél a nagyobb."""
    terms = []
    for a, b, amount in windows:
        u = f"clip(({t}-{b:.4f})/{HOLD_RELEASE_S},0,1)"
        terms.append(f"{amount:.5f}*clip(({t}-{a:.4f})/{max(b - a, 1e-3):.4f},0,1)"
                     f"*(1-{u}*{u}*(3-2*{u}))")
    if not terms:
        return "1"
    d = terms[0]
    for other in terms[1:]:
        d = f"max({d},{other})"
    return f"1+{d}"


def video_hold_windows(intro: list, main_s: float, epilogue: list, fps: int, *,
                       film_head=None) -> list[tuple[float, float, float]]:
    """A kész videó tartásai (hold_windows): a nyitás kockáiban, és a film (`main_s` s, saját
    kockái nem ismétlődnek) után az epilóguséban. A compose és a plan_check is ebből számol.
    `film_head`: a film első kockája (a nyitás azonosítóival); ha a nyitás ugyanazon a kockán ér
    véget (a cím a film első kockáján áll), a kész videóban az is a tartás része, a közelítés ott
    még nő (Codex k20 review-3 P2: a címhatáron fogyott, a plan_check fagyott tartást jelzett)."""
    head = [film_head] if intro and film_head is not None and intro[-1] == film_head else []
    return [*hold_windows([*intro, *head], fps),
            *hold_windows(epilogue, fps, offset=len(intro) / fps + main_s)]


_EXPR_ENV = {"__builtins__": {}, "clip": lambda x, a, b: min(max(x, a), b), "max": max}


def hold_zoom(windows: list[tuple[float, float, float]], t: float) -> float:
    """A hold_zoom_expr értéke `t`-ben (a teszt és a plan_check ugyanazt a szöveget értékeli ki,
    ami a szűrőbe kerül)."""
    return eval(hold_zoom_expr(windows), {**_EXPR_ENV, "t": t})  # noqa: S307


def hold_zoom_filter(windows: list[tuple[float, float, float]], fps: int) -> str:
    """A tartások lassú közelítése ffmpeg-szűrőként (a kép közepére): a `perspective` a kép
    közepének 1/z-ed részét nyújtja a teljes képre, kockánként (eval=frame), képpont alatti
    pontossággal – a zoompan és a scale egész (páros) pixelre kerekít, ezért a 2%-os közelítés
    alatt csak minden 4. kocka változott. Az idő a kimeneti kockaszámból (`on`/fps: előtte fps-
    szűrő kell); csak a tartások és a visszaállásuk alatt fut (enable). Tartás nélkül üres."""
    if not windows:
        return ""
    z = hold_zoom_expr(windows, t=f"(on/{fps})")
    dx, dy = f"W/2*(1-1/({z}))", f"H/2*(1-1/({z}))"
    on = "+".join(f"between(t,{a - 1 / fps:.4f},{b + HOLD_RELEASE_S + 1 / fps:.4f})"
                  for a, b, _ in windows)
    return (f"perspective=x0='{dx}':y0='{dy}':x1='W-{dx}':y1='{dy}':x2='{dx}':y2='H-{dy}'"
            f":x3='W-{dx}':y3='H-{dy}':interpolation=cubic:eval=frame:enable='{on}'")


def sequence_index(frame: float, *, step: int, count: int) -> int:
    """A timeline-kocka (1-től) helye a lerenderelt kockák között (render_frames(step):
    1, 1+step, …, folytonos sorszámmal): a kockánál nem későbbi utolsó renderelt kocka."""
    return min(max(int((frame - 1) // step) + 1, 1), count)


INTRO_KEYS = ("hook_s", "rewind_s", "title_s", "hold_s", "rest_s")  # output.intro → intro_plan


def intro_spec(intro: dict | None) -> dict:
    """Az `output.intro` intro_plan-kulcsai (a jegyzetek és a `fade_in` nélkül); a compose.py és a
    plan_check is ebből (Fowler k18 #5)."""
    return {k: v for k, v in (intro or {}).items() if k in INTRO_KEYS}


class IntroParts(NamedTuple):
    """A nyitás szakaszai (kockasorszámok) a kész videóban, sorrendben."""
    hook: list[int]
    rewind: list[int]
    title: list[int]

    @property
    def order(self) -> list[int]:
        """A nyitás kockái a kész videó sorrendjében (a film előtt)."""
        return [*self.hook, *self.rewind, *self.title]


def require_hook_card(cards, intro: dict | None) -> bool:
    """A hook-kártya (cards/hook.png) kell, ha a nyitás hookot kér (`hook_s` > 0): hiánya hiba,
    nem csendes kihagyás – különben a kész videó nyitása más lenne, mint amit a plan_check, a
    check_render és a year_dwell (video_time.intro_frames) számol (Codex k21-1 #6). Mindig a
    teljes nyitást adja (True, a video_intro `hook_card`-ja): hook_s 0-nál kártya nélkül is
    (a hook ott üres, a visszatekerés marad)."""
    if intro_spec(intro).get("hook_s", HOOK_SECONDS) <= 0:
        return True
    if not (cards / "hook.png").exists():
        raise FileNotFoundError(f"hiányzik a hook-kártya: {cards / 'hook.png'} (a nyitás "
                                "hookot kér; output.intro.hook_s 0-val kikapcsolható)")
    return True


def video_intro(*, hook_card: bool = True, **plan) -> IntroParts:
    """A kész videó nyitása (intro_plan): hook-kártya nélkül (`require_hook_card`) nincs hook és
    visszapörgetés, csak a cím. Fowler k20 review-3 #13: a compose két helyen és a plan_check
    külön rakta össze, a hiányzó kártyát csak a compose kezelte."""
    hook, rewind, title = intro_plan(**plan)
    return IntroParts(hook, rewind, title) if hook_card else IntroParts([], [], title)


def intro_plan(*, count: int, hook_frame: int, step: int, fps: int,
               hook_s: float = HOOK_SECONDS, rewind_s: float = INTRO_REWIND_SECONDS,
               title_s: float = TITLE_SECONDS, hold_s: float = 0.0, rest_s: float = 0.0,
               prologue: list[int] | None = None) -> tuple[list[int], list[int], list[int]]:
    """A nyitás három szakaszának kockái. `prologue` (a prológus renderelt kockáinak
    sorszámai) esetén: hook – a prológus első kockája (a zárókép kameraállása, a mai város)
    áll `hook_s` másodpercig; időhámozás – a prológus kockái (egy kameraállásban fut vissza
    az idő, CityEons 0:04); cím – a film első kockái. Prológus nélkül a régi vágott
    visszapörgetés (lásd lent)."""
    if prologue:
        n_hook, n_title, n_hold, n_rest = (round(s * fps)
                                           for s in (hook_s, title_s, hold_s, rest_s))
        # a cím az első kockán áll (a film utána onnan indul: nincs visszaugrás – 5. kör);
        # `hold_s`: a mai város áll (a prológus első kockáján csak a városnév, k18 #121), mielőtt
        # az idő visszafut; `rest_s`: a visszatekerés végén (a kész táboron) ennyit kitart (#121)
        # cím és kitartás nélkül a prológus utolsó kockája (= a film első képe) kimarad, különben
        # a varratnál egy kocka kimerevedik (k14, #62, kritika-k13 P3-9)
        back = (list(prologue) + [prologue[-1]] * max(n_rest - 1, 0)
                if n_title or n_rest or len(prologue) < 2 else list(prologue[:-1]))
        return ([prologue[0]] * n_hook, [prologue[0]] * n_hold + back,
                [sequence_index(1, step=step, count=count)] * n_title)
    hook, rewind, title = _rewind_intro(count=count, hook_frame=hook_frame, step=step, fps=fps,
                                        hook_s=hook_s, rewind_s=rewind_s, title_s=title_s)
    if rewind and (n_rest := round(rest_s * fps)):  # a kitartás itt is (Codex k18 #6); az
        rewind = rewind + [rewind[-1]] * (n_rest - 1)  # utolsó kocka már benne van
    return hook, rewind, title


def _rewind_intro(*, count: int, hook_frame: int, step: int, fps: int, hook_s: float,
                  rewind_s: float, title_s: float) -> tuple[list[int], list[int], list[int]]:
    """A nyitás három szakaszának kockái (konkurencia-kritika 2.): hook – a mai város a
    `hook_frame` (timeline-kocka) előtti `hook_s` másodpercben, valós időben; gyors
    visszapörgetés onnan az üres tájig; cím – a film első `title_s` másodperce (1690).
    Lépésközzel ritkított rendernél a kockák ismétlődnek, a tempó nem gyorsul (Codex r37)."""
    n_hook, n_title = round(hook_s * fps), round(title_s * fps)
    hook = [sequence_index(max(hook_frame - n_hook + 1 + k, 1), step=step, count=count)
            for k in range(n_hook)]
    end = sequence_index(hook_frame, step=step, count=count)
    rewind = rewind_frames(end, seconds=rewind_s, fps=fps)
    title = [sequence_index(1 + k, step=step, count=count) for k in range(n_title)]
    return hook, rewind, title


# a források a záró kihúzás alatt, a mozgó képen (issue #36, konkurencia-k12: Grachtengordel
# 4:50–5:04 – nem fekete záróképernyőn): két halvány sor alul középen
CREDITS_FADE_S = 0.6  # a forráskártya be- és kiúszása


def _names(credits: list) -> list[str]:
    """A kreditsorok szerzői/forrásai, ismétlés nélkül: a konfig `author` mezője vágás nélkül
    (#43, k13 Fowler P3: a kórus előadója és a fotós neve kimaradt), nélküle a szöveg „:”, „,”
    vagy „ / ” előtti része. Egy elem szöveg vagy {credit, author} szótár."""
    out: list[str] = []
    for c in credits:
        if isinstance(c, dict) and c.get("author"):
            name = c["author"].strip()
        else:
            text = c.get("credit", "") if isinstance(c, dict) else c
            name = text.split(":")[0].split(",")[0].split(" / ")[0].strip()
        if name and name not in out:
            out.append(name)
    return out


def closing_credit_lines(*, music: list, sounds: list[str], photos: list) -> list[str]:
    """A záró kihúzás két forrássora a konfig kreditjeiből (városfüggetlen)."""
    data = ["OpenStreetMap", "Terrarium-domborzat", *(_names(photos))]
    sound = (["Freesound"] if any("freesound" in s.lower() for s in sounds) else [])
    return [f"Adatok és fotók: {', '.join(data)}",
            f"Zene: {', '.join(_names(music))}" + (f" · Hangok: {', '.join(sound)}"
                                                    if sound else "")]


CREDITS_MARGIN_S = 0.5  # a forráskártya az utolsó cím után ennyivel jön, a film vége előtt eltűnik


def closing_window(timeline, enabled: bool = True) -> list[float]:
    """A záró kihúzás ideje a film elejétől (s): az utolsó látható cím vége után – a film vége
    előtt CREDITS_MARGIN_S-mal; ha nincs elég idő (≤ 2 s), vagy a források nem kellenek
    (`enabled`; k14, #68, a tulajdonos: „majd a videó leírásába beleteszem”), üres."""
    if not enabled:
        return []
    shown = [c for c in timeline.captions if c.show]
    if not shown:
        return []
    a = timeline.seconds_at(timeline.caption_window(shown[-1])[1]) \
        + CREDITS_MARGIN_S
    b = timeline.film_length() - CREDITS_MARGIN_S
    return [round(a, 2), round(b, 2)] if b - a > 2.0 else []
