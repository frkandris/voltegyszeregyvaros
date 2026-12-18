"""Render utáni ellenőrzés a kész videón (a render előtti párja: tools/plan_check.py).

Mit csinál: ffmpeg-gel megméri a kész MP4-et, és hibát jelez, ha
- a hangosság nem −14 ± 1 LUFS (YouTube), vagy a valódi csúcs (true peak) −1 dBTP fölött van
  (kritika-k7 P1-6: a tűznél +1,0 dBTP lett a kódolás után);
- van 0,5 s-nál hosszabb fekete szakasz (a nyitó és záró elsötétülés kivételével);
- van 3 s-nál hosszabb teljesen álló kép (befagyott render, hiányzó kockák) – kivéve a videó
  elején az `--intro-hold` másodpercnyi, szándékos nyitó állóképet (k18, #121);
- a hossz eltér a várttól (`--expect-s`, ±0,5 s);
- egy kockán kiugró képkülönbség van (villanás, lépcsős fényességváltás – pl. a különböző
  GPU-kon renderelt kötegek határán; a `--scene` elrendezésének HUD-sávja nélkül, #317), vagy
  váratlan vágás (hirtelen jelenetváltás);
- a kódolás nem H.264/yuv420p/24 fps/páros méret, illetve AAC 48 kHz;
- a hang hirtelen elhalkul (0,3 s alatt 9 LU-nál többet), hirtelen felhangosodik (1 s alatt
  10 LU-nál többet), a zene 8 s-nál tovább a film átlagánál 10 LU-val halkabb (mélypont), vagy a
  film közben 1 s-nál hosszabb csend van;
- a kép túl gyorsan mozog (két kocka különbsége másodpercenként átlagolva 10 fölött);
- a nyitó (= záró) nagytotál fakó (telítettsége a film mediánjának 0,85-szörösénél kisebb);
- körbefutó videónál (a `--scene` melletti audio.json `loop`-ja, vagy `--loop`) az első és az
  utolsó kocka képe eltér (TikTok-k7, #323: átlagos fényességkülönbség SEAM_DIFF_MAX fölött),
  vagy a HUD-sávja (az évszám) eltér (Codex C3: csempénként, SEAM_TILE_MAX fölött);
- a fejezetkártyák sötét sávjában a szöveg fölött és alatt nem egyforma a hely (Google G3:
  ±10%; kemény szélű elrendezésben a `--scene` minden címablakának közepén magától, és a
  `--band-at` másodpercekben; a csík helye az elrendezésből, blender_contract.strip_rows).
A ritmust (k19, #154, konkurencia-k18 P3-4: a citylapse/rhythm.py számítása, a HUD, a cím és
a fotókártya nélkül) jelentésként írja ki, és figyelmeztet (nem hiba), ha cím nélkül 4 s-nál
hosszabb a halott szakasz (a változás < 1,5); hiba (Szfv k16, #564, K5), ha hirtelen megáll a
kép (≥ 5 → < 1,5 egy, köztes vödörrel két másodperc alatt). A fejezetcímek ablaka a `--scene`
scene.json idővonalából jön (a nyitás hossza a mellette lévő post.json-ból, mint a compose.py-ban);
nélküle minden halott szakasz cím nélkülinek számít.
Bemenet: a kész videó. Futtatás:
    uv run python tools/check_render.py out/deliver/k7/szentendre.mp4 [--expect-s 245.3]
        [--intro-hold 3] [--scene data/budapest/scene.json] [--loop]
        [--band-at 18.5 ...]
Kilépési kód: 0, ha rendben; 1, ha hiba van (a figyelmeztetés nem hiba).
"""

import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from citylapse.blender_contract import INK_LEVEL  # noqa: E402
from citylapse.camera_plan import FINAL_MOTION_MAX  # noqa: E402
from citylapse.rhythm import DEAD, measure, mmss, rhythm, runs, stop_from  # noqa: E402

LUFS_TARGET, LUFS_TOL = -14.0, 1.0
MAX_TRUE_PEAK = -1.0
BLACK_MIN_S, EDGE_S = 0.5, 4.0  # a film első és utolsó EDGE_S-ában az elsötétülés szándékos
FREEZE_MIN_S = 3.0
STILL_TOL_S = 0.3  # a nyitó állókép (--intro-hold) mérési tűrése
# villanás / fényességugrás: egy kocka képkülönbsége (YDIF, 320 px széles kicsinyítésen) a
# szomszédos kockák mediánjának legalább STEP_REL-szerese és legalább STEP_ABS (7. kör: a
# különböző GPU-kon renderelt kötegek határán a kép egy kockán fényességet váltott)
STEP_REL, STEP_ABS, STEP_NEIGHBOURS = 3.0, 1.5, 3
CUT_SCORE = 0.3  # ennél nagyobb jelenetváltás-pontszám: vágás (a filmben nincs vágás)
# hang: hirtelen elhalkulás (a tulajdonos, 7. kör: „túl darabosan halkulnak el dolgok”) – a
# pillanatnyi hangosság (M) 0,3 s alatt ennyi LU-nál többet esik hallható szintről; a 6. körös
# film lépcsős lehalkítását (47 s, 9,6 LU) megfogja, a zenei dinamikát (≤ 9 LU) nem
DROP_LU, DROP_S, AUDIBLE_LUFS = 9.0, 0.3, -40.0
SILENCE_DB, SILENCE_S = -50.0, 1.0  # a film közben ennél hosszabb csend hiba
# hirtelen felhangosodás és hosszú mélypont (kritika-k9 P2-8: a nyitó zene 0,5 s alatt 12 LU-t
# ugrott; 13 s-os mélypont −23 LUFS-en)
JUMP_LU, JUMP_S = 10.0, 1.0
SHORT_JUMP_S = 0.6  # kritika-k11 P3-6: a kórus belépése 0,6 s alatt 11–12 LU (az 1 s elmossa)
DIP_LU, DIP_S = 10.0, 8.0
# a nyitó és záró nagytotál telítettsége a film mediánjának legalább ennyiszerese (kritika-k7
# P2-9: a 6. körös nyitókép 0,75-szörös volt, fakó; a 7. körös 0,91)
WIDE_SAT_REL = 0.85
# a kép mozgása: két egymást követő kocka különbsége (tblend, 320 px), másodpercenként átlagolva;
# a 7. körös próbán pontosan a render előtti képtérbeli ellenőrzés (plan_check
# check_screen_flow) szakaszain lépi át a 10-et (kritika-k8 P1-1)
MAX_MOTION = FINAL_MOTION_MAX
# k19 (#154, konkurencia-k18 P3-4): a ritmus mérésének beállításai (rhythm.measure): a docs
# mérésének levágása (felül a cím, alul a HUD, jobbra a fotókártya); review Fowler 13: nem csak
# levágás, ezért RHYTHM_OPTS; cím nélkül legfeljebb DEAD_MAX_S halott szakasz.
# TikTok-k4 (#296, kritika-tiktok-k3 P3-1): a teljes kép fény-/kontrasztváltozása (a kiemelés
# vége, a címsötétítés) nem mozgás – a „hirtelen megállás 0:24” a visszatérő színekből jött
RHYTHM_OPTS = {"top": 0.2, "bottom": 0.22, "right": 0.3, "normalize": True}
DEAD_MAX_S = 4.0
# Szfv k16 (#564, vágási elv K5: nincs rántás, meglódulás, hirtelen megállás): a videón mért
# hirtelen megállás hiba, nem figyelmeztetés (a k14-es próbán öt volt); a szándékos állóképet (a
# nyitás rest_s-e, a film utáni zárás) a --scene alapján a rhythm_report kihagyja (#559)
STOP_ERROR = "hirtelen megállás"
FORMAT = {"codec": "h264", "pix_fmt": "yuv420p", "fps": "24/1", "audio": "aac", "rate": "48000"}


# TikTok-k7 (#323, a tulajdonos: „a videó első és az utolsó kocka ugyanaz legyen, mert loopol a
# tiktok”): a körbefutó videó első és utolsó kockájának átlagos abszolút fényességkülönbsége
# (0–255, 64 × 36-os szürke kép) legfeljebb ennyi – a felhők egy kockányi úszása és a kódolás zaja
# alatta marad, egy évszám- vagy kameraváltás fölötte
SEAM_W, SEAM_H, SEAM_DIFF_MAX = 64, 36, 2.0


def seam_diff(path: Path, tmp: Path) -> float:
    """A videó első és utolsó kockájának átlagos abszolút fényességkülönbsége (0–255), kicsinyített
    szürke képen (#323)."""
    raw = tmp / "seam.gray"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(path), "-map", "0:v", "-vf",
                    f"scale={SEAM_W}:{SEAM_H},format=gray", "-f", "rawvideo", str(raw)],
                   check=True)
    data, n = raw.read_bytes(), SEAM_W * SEAM_H
    first, last = data[:n], data[len(data) - n:]
    return sum(abs(a - b) for a, b in zip(first, last, strict=True)) / n


# TikTok-k7 review (Codex C3): a 64 × 36-os átlag egy eltérő évszám-számjegyet ~1,8-del lát (a
# határ alatt) – a HUD-sáv (évszám, korszak, lakosság) külön, SEAM_BAND_W px széles szürke
# kivágáson, SEAM_TILE px-es csempénként mérve: a legnagyobb csempe-átlag legfeljebb
# SEAM_TILE_MAX (egy számjegy váltása 1080p-n a csempe nagy részét átfesti, a kódolás zaja
# és a felhők úszása 1–3)
SEAM_BAND_W, SEAM_TILE, SEAM_TILE_MAX = 270, 6, 12.0
SEAM_DEFAULT_ROWS = (0.0, 1.0)  # --scene nélkül az egész kép csempénként


def video_size(path: Path) -> tuple[int, int]:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=width,height", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True, check=True)
    w, h = out.stdout.strip().splitlines()[0].split(",")[:2]
    return int(w), int(h)


def first_last_gray(path: Path, tmp: Path, vf: str, size: tuple[int, int]
                    ) -> tuple[bytes, bytes]:
    """A videó első és utolsó kockája a `vf` szűrő (kimenete `size` méretű) után, szürkén."""
    raw = tmp / "first_last.gray"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(path), "-map", "0:v", "-vf",
                    f"{vf},format=gray", "-f", "rawvideo", str(raw)], check=True)
    data, n = raw.read_bytes(), size[0] * size[1]
    return data[:n], data[len(data) - n:]


def tile_max_diff(a: bytes, b: bytes, w: int, h: int, tile: int = SEAM_TILE) -> float:
    """Két szürke kép csempénkénti (tile × tile) átlagos abszolút különbségének legnagyobbja."""
    best = 0.0
    for y0 in range(0, h - tile + 1, tile):
        for x0 in range(0, w - tile + 1, tile):
            tot = sum(abs(a[y * w + x] - b[y * w + x])
                      for y in range(y0, y0 + tile) for x in range(x0, x0 + tile))
            best = max(best, tot / (tile * tile))
    return best


def seam_band_diff(path: Path, tmp: Path, rows: tuple[float, float]) -> float:
    """A körbefutó videó első és utolsó kockájának HUD-sávja (`rows`: teteje, alja a
    képmagasság arányában): a legnagyobb csempe-különbség (tile_max_diff, 0–255; Codex C3)."""
    top, bottom = rows
    w, h = video_size(path)
    band = max(round(h * (bottom - top)), 2)
    out_h = max(round(SEAM_BAND_W * band / w / 2) * 2, SEAM_TILE)
    vf = f"crop={w}:{band}:0:{round(h * top)},scale={SEAM_BAND_W}:{out_h}:flags=area"
    first, last = first_last_gray(path, tmp, vf, (SEAM_BAND_W, out_h))
    return tile_max_diff(first, last, SEAM_BAND_W, out_h)


# TikTok-k7 review (Google G3): a fejezetkártya sötét sávjának margója a kész képen. A 2. review
# (Codex CR2-2, Fowler FR2-6) óta a csík helye az elrendezésből jön (blender_contract.strip_rows:
# a sáv áttetsző, alfa 0,32 / 0,38 – világos háttér előtt a mediánja 60 fölött van, a régi
# „legfeljebb BAND_DARK” keresés nem találta); a tinta a csíkon belül az a sor, amelyben legalább
# INK_MIN_PX képpont legalább INK_LEVEL világos ÉS a sor mediánjánál legalább INK_CONTRAST-tal
# világosabb (a sötétített világos háttér 255 · 0,62 ≈ 158 is lehet, a fehér szöveg 255). Elrendezés
# nélkül a régi keresés: a leghosszabb, legfeljebb BAND_DARK mediánú sorszakasz. A felső és az alsó
# hely legfeljebb plan_check.BAND_BALANCE_TOL-lal (10%) tér el. Az INK_LEVEL a blender_contract
# „látható tinta” küszöbe (3. review, FR3-1: a plan_check a zászlóból is csak ezt számolja).
# k27 (#329): az INK_MIN_PX a teljes felbontásra (rövidebb oldal INK_REF_PX) szól, és a képmérettel
# arányos (ink_min_px): a 960×540-es próbán az ékezet 1 px széles, a 2 px-es küszöb nem látta
BAND_DARK, INK_MIN_PX, INK_CONTRAST, INK_REF_PX = 60, 2, 60, 1080


def ink_min_px(w: int, h: int) -> int:
    """Ennyi tintaképpont kell egy sorban (INK_MIN_PX a rövidebb oldal INK_REF_PX-énél, arányosan,
    a Python round() szerint kerekítve; legalább 1)."""
    return max(1, round(INK_MIN_PX * min(w, h) / INK_REF_PX))


def _dark_run(rows: list[bytes], w: int) -> tuple[int, int] | None:
    dark = [sorted(r)[w // 2] <= BAND_DARK for r in rows]
    best, start = (0, -1, -1), None
    for y, d in enumerate([*dark, False]):
        if d and start is None:
            start = y
        elif not d and start is not None:
            best = max(best, (y - start, start, y - 1))
            start = None
    return (best[1], best[2]) if best[1] >= 0 else None


def band_margins(gray: bytes, w: int, h: int,
                 strip: tuple[float, float] | None = None) -> tuple[int, int] | None:
    """(felső, alsó) hely képpontban a sötét csík széle és a benne lévő szöveg tintája közt;
    `strip`: a csík (teteje, alja) a képmagasság arányában (strip_rows), különben a legmagasabb
    sötét sorszakasz. None, ha nincs csík vagy tinta benne."""
    rows = [gray[y * w:(y + 1) * w] for y in range(h)]
    if strip is None:
        if (run := _dark_run(rows, w)) is None:
            return None
        top, bottom = run
    else:
        top, bottom = round(strip[0] * h), min(round(strip[1] * h), h) - 1

    need = ink_min_px(w, h)

    def ink_px(r: bytes) -> int:
        floor = max(INK_LEVEL, sorted(r)[w // 2] + INK_CONTRAST)
        return sum(v >= floor for v in r)
    # k27 (#329, review P2-1 és a Codex P2-je a javításra): egy sor tinta, ha legalább `need`
    # képpontja az; a csak 1 képpontos sor (a fél felbontás küszöbe) akkor, ha a szomszéd sora is
    # tinta – egy magányos zajpont nem, a két sor magas ékezet és a széles egysoros vonal igen
    count = {y: ink_px(rows[y]) for y in range(top, bottom + 1)}
    inked = {y for y, n in count.items() if n >= need}
    hits = sorted(y for y in inked if count[y] > 1 or y - 1 in inked or y + 1 in inked)
    return (hits[0] - top, bottom - hits[-1]) if hits else None


def band_problems(path: Path, tmp: Path, at: float,
                  strips: list[tuple[float, float]] | None = None) -> list[str]:
    """A videó `at` másodpercében a sötét csík(ok) szövegének felső és alsó helye kiegyensúlyozott
    (`strips`: az elrendezés csíkjai, strip_rows; None: a sötét sor-szakasz keresése)."""
    from citylapse.plan_check import BAND_BALANCE_TOL

    w, h = video_size(path)
    raw = tmp / "band.gray"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{at:.3f}", "-i", str(path),
                    "-frames:v", "1", "-vf", "format=gray", "-f", "rawvideo", str(raw)],
                   check=True)
    gray = raw.read_bytes()[:w * h]
    out = []
    for strip in strips or [None]:
        m = band_margins(gray, w, h, strip)
        if m is None:
            out.append(f"sötét sáv {at:.1f} s-nál: nincs sáv vagy szöveg benne")
            continue
        top, bottom = m
        if abs(top - bottom) > BAND_BALANCE_TOL * max(top, bottom):
            out.append(f"sötét sáv {at:.1f} s-nál kiegyensúlyozatlan: felül {top} px, alul "
                       f"{bottom} px (legfeljebb {BAND_BALANCE_TOL:.0%} eltérés)")
    return out


def band_strips(scene: Path | None) -> list[tuple[float, float]]:
    """A scene.json elrendezésének kemény szélű sötét csíkjai (strip_rows); lágy szélű
    elrendezésnél vagy jelenet nélkül üres."""
    if scene is None:
        return []
    from citylapse.blender_contract import layout, strip_rows

    return strip_rows(layout(json.loads(scene.read_text())["meta"].get("format")))


def band_times(scene: Path | None, extra: list[float]) -> list[float]:
    """Fowler FR2-6: kemény szélű sávnál a sávot minden címablak közepén magától méri (a
    `--band-at` időpontjai mellé)."""
    auto = [(a + b) / 2 for a, b in title_windows(scene)] if band_strips(scene) else []
    return sorted({round(t, 3) for t in (*auto, *extra)})


def loops(scene: Path | None) -> bool:
    """A videó körbefut-e: a scene.json melletti audio.json `loop`-ja (TikTok-k2 #268)."""
    audio = scene.parent / "audio.json" if scene else None
    return bool(audio and audio.exists() and json.loads(audio.read_text()).get("loop"))


def _ffmpeg(args: list[str]) -> str:
    out = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", *args, "-f", "null", "-"],
                         capture_output=True, text=True, check=False)
    return out.stderr


def duration(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "default=nw=1:nk=1", str(path)], capture_output=True,
                         text=True, check=True)
    return float(out.stdout.strip())


def loudness(path: Path) -> tuple[float, float]:
    """(integrált LUFS, true peak dBTP) az ebur128 összegzéséből."""
    err = _ffmpeg(["-i", str(path), "-map", "0:a", "-af", "ebur128=peak=true"])
    lufs = float(re.findall(r"^\s*I:\s*(-?[\d.]+) LUFS", err, re.M)[-1])
    peak = float(re.findall(r"^\s*Peak:\s*(-?[\d.]+|-inf) dBFS", err, re.M)[-1])
    return lufs, peak


def spans(err: str, start_key: str, end_key: str, total: float) -> list[tuple[float, float]]:
    """(kezdet, vég) párok a detektor kimenetéből; a videó végéig tartó szakasznak nincs
    vége a kimenetben: azt a videó hossza zárja (Codex k7 #6: a befagyott vég elveszett)."""
    starts = [float(x) for x in re.findall(rf"{start_key}:\s*([\d.]+)", err)]
    ends = [float(x) for x in re.findall(rf"{end_key}:\s*([\d.]+)", err)]
    return [(a, ends[k] if k < len(ends) else total) for k, a in enumerate(starts)]


def steps(ydif: list[tuple[float, float]]) -> list[tuple[float, float, float]]:
    """(idő, ugrás, a szomszédok mediánja): a kockák, amelyek képkülönbsége kiugrik a
    környezetükből (egy- vagy kétkockás villanás, lépcsős fényességváltás). Az egymást
    követő kockák egy helynek számítanak."""
    out: list[tuple[float, float, float]] = []
    k = STEP_NEIGHBOURS
    for i in range(k, len(ydif) - k):
        around = sorted(v for _, v in ydif[i - k:i] + ydif[i + 1:i + 1 + k])
        median = around[len(around) // 2]
        t, v = ydif[i]
        if v > max(STEP_REL * median, STEP_ABS):
            if out and t - out[-1][0] < 0.1:
                continue
            out.append((t, v, median))
    return out


def hud_rows(scene: Path | None) -> tuple[float, float] | None:
    """A HUD-sáv sorai (teteje, alja; a képmagasság arányában) a scene.json elrendezéséből
    (`meta.format`, blender_contract.hud_band_rows), vagy None, ha nincs jelenet."""
    if scene is None:
        return None
    from citylapse.blender_contract import hud_band_rows, layout

    return hud_band_rows(layout(json.loads(scene.read_text())["meta"].get("format")))


def flash_filter(hud: tuple[float, float] | None) -> str:
    """A villanásmérés ffmpeg-szűrője: 320 px széles kicsinyítés, a HUD-sáv (ha van) feketével
    kitöltve, YDIF. TikTok-k6 (#317, kritika-tiktok-k5 P3-6): a HUD évszámváltása (1837 → 1838)
    egy kockán a jelzett képkülönbség kb. fele volt – a sáv kitöltve kockáról kockára állandó,
    a különbségbe nem számít."""
    box = ""
    if hud is not None and hud[1] > hud[0]:
        top, bottom = hud
        box = (f"drawbox=x=0:y=ih*{top:.4f}:w=iw:h=ih*{bottom - top:.4f}:color=black:t=fill,")
    return f"scale=320:-1,{box}signalstats"


def frame_diffs(path: Path, tmp: Path, hud: tuple[float, float] | None = None
                ) -> tuple[list[tuple[float, float]], list[float]]:
    """(idő, YDIF) kockánként (a `hud` sávja nélkül, flash_filter) és a vágások ideje
    (jelenetváltás-pontszám). A kitöltött sáv YDIF-je 0, ezért az átlagot a sáv nélküli részre
    skálázzuk (1 / (1 − sávarány); review Google P3-1: különben a STEP_ABS-határ a sávaránnyal –
    16:9-en kb. 27%-kal – gyengült)."""
    _ffmpeg(["-i", str(path), "-map", "0:v", "-vf",
             f"{flash_filter(hud)},metadata=print:file={tmp}"])
    text = tmp.read_text()
    times = [float(x) for x in re.findall(r"pts_time:([\d.]+)", text)]
    scale = 1.0 / max(1.0 - (hud[1] - hud[0]), 1e-6) if hud is not None and hud[1] > hud[0] else 1.0
    ydif = [float(x) * scale
            for x in re.findall(r"lavfi\.signalstats\.YDIF=([\d.]+)", text)]
    err = _ffmpeg(["-i", str(path), "-map", "0:v", "-vf",
                   f"scale=320:-1,select='gt(scene,{CUT_SCORE})',showinfo"])
    cuts = [float(x) for x in re.findall(r"pts_time:([\d.]+)", err)]
    return list(zip(times, ydif, strict=False)), cuts


def probe(path: Path) -> list[dict]:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                          "stream=codec_type,codec_name,pix_fmt,r_frame_rate,sample_rate,"
                          "width,height", "-of", "json", str(path)],
                         capture_output=True, text=True, check=True)
    return json.loads(out.stdout)["streams"]


def format_problems(streams: list[dict]) -> list[str]:
    """Kódolás: H.264 yuv420p 24 fps páros mérettel, AAC 48 kHz (YouTube-ajánlás)."""
    out = []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if video is None:
        return ["nincs videósáv"]
    for key, want in (("codec_name", FORMAT["codec"]), ("pix_fmt", FORMAT["pix_fmt"]),
                      ("r_frame_rate", FORMAT["fps"])):
        if video.get(key) != want:
            out.append(f"videó {key}: {video.get(key)} (várt: {want})")
    if video.get("width", 0) % 2 or video.get("height", 0) % 2:
        out.append(f"páratlan felbontás: {video.get('width')}×{video.get('height')}")
    if audio is None:
        out.append("nincs hangsáv")
    elif audio.get("codec_name") != FORMAT["audio"] or audio.get("sample_rate") != FORMAT["rate"]:
        out.append(f"hang: {audio.get('codec_name')} {audio.get('sample_rate')} Hz "
                   f"(várt: {FORMAT['audio']} {FORMAT['rate']} Hz)")
    return out


def momentary(path: Path, tmp: Path) -> list[tuple[float, float]]:
    """(idő, pillanatnyi hangosság LUFS) 0,1 s-onként."""
    _ffmpeg(["-i", str(path), "-map", "0:a", "-af",
             f"ebur128=metadata=1,ametadata=print:key=lavfi.r128.M:file={tmp}"])
    out, t = [], None
    for line in tmp.read_text().splitlines():  # blokkonként: a -inf/nan nem csúsztatja el
        if m := re.search(r"pts_time:([\d.]+)", line):
            t = float(m.group(1))
        elif (m := re.match(r"lavfi\.r128\.M=(-?[\d.]+)$", line)) and t is not None:
            out.append((t, float(m.group(1))))
    return out


DROP_HOLD_S = 1.0  # … és utána ennyi ideig alacsony is marad (egy rövid zenei szünet nem
# elhalkulás – 9. kör, tools/audio_check.py: Brahms 0,2 s-os szünete)


def drops(levels: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """(idő, esés LU): ahol a hangosság DROP_S alatt (időben mérve, nem mintaszámban: az
    ebur128 hangkockánként ír) DROP_LU-nál többet esik hallható szintről, és utána DROP_HOLD_S
    ideig átlagosan legalább DROP_LU/2-vel alacsonyabb marad; egy helyen egyszer."""
    import bisect

    times = [t for t, _ in levels]
    out: list[tuple[float, float]] = []
    for t, a in levels:
        j = bisect.bisect_left(times, t + DROP_S)
        if j >= len(levels):
            break
        b = levels[j][1]
        k = bisect.bisect_left(times, t + DROP_S + DROP_HOLD_S)
        after = [v for _, v in levels[j:k]] or [b]
        held = sum(after) / len(after) < a - DROP_LU / 2
        if a > AUDIBLE_LUFS and a - b > DROP_LU and held \
                and not (out and t - out[-1][0] < 1.0):
            out.append((t, a - b))
    return out


def motion_seconds(path: Path, tmp: Path) -> dict[int, float]:
    """Másodpercenként a szomszédos kockák átlagos különbsége (YAVG, 0–255)."""
    _ffmpeg(["-i", str(path), "-map", "0:v", "-vf",
             f"scale=320:-1,tblend=all_mode=difference,signalstats,"
             f"metadata=print:key=lavfi.signalstats.YAVG:file={tmp}"])
    text = tmp.read_text()
    times = [float(x) for x in re.findall(r"pts_time:([\d.]+)", text)]
    values = [float(x) for x in re.findall(r"YAVG=([\d.]+)", text)]
    per: dict[int, list[float]] = {}
    for t, v in zip(times, values, strict=False):
        per.setdefault(int(t), []).append(v)
    return {s: sum(v) / len(v) for s, v in per.items()}


def motion_limit_at(sec: int, windows: list[tuple[float, float, float]] = (),
                    limit: float = MAX_MOTION) -> float:
    """A videó `sec`. másodpercének kész fájl-határa: a `windows` (motion_windows) ezt fedő
    szakaszainak határa, részben fedett másodpercnél a nagyobbik (Fowler/Google k23 #2), különben
    `limit`. Szfv k16 (P2-1): a tools/cloud_critic_frames.py összegzése is ezt kérdezi."""
    return max([limit, *(w for a, b, w in windows if a < sec + 1 and sec < b)])


def motion_spans(per_second: dict[int, float], limit: float = MAX_MOTION,
                 windows: list[tuple[float, float, float]] = ()) -> list[tuple]:
    """(első s, utolsó s, csúcs, határ): a határt átlépő másodpercek összevonva (2 s-os résig,
    azonos határúak). A `windows` (kezdet, vég, határ) szakaszain a saját határ (k23, #232: a
    templomszakasz, video_time.video_motion_windows); a szakasz szélén, részben fedett másodperc
    a nagyobbikat kapja (Fowler/Google k23 #2: különben a szélén hamis riasztás)."""
    out: list[list] = []
    for sec in sorted(per_second):
        v, lim = per_second[sec], motion_limit_at(sec, windows, limit)
        if v <= lim:
            continue
        if out and sec - out[-1][1] <= 2 and out[-1][3] == lim:
            out[-1][1], out[-1][2] = sec, max(out[-1][2], v)
        else:
            out.append([sec, sec, v, lim])
    return [tuple(x) for x in out]


def saturation_curve(path: Path, tmp: Path, every_s: float = 1.0) -> list[tuple[float, float]]:
    """(idő, átlagos telítettség) másodpercenként (signalstats SATAVG, 320 px)."""
    _ffmpeg(["-i", str(path), "-map", "0:v", "-vf",
             f"fps=1/{every_s},scale=320:-1,signalstats,"
             f"metadata=print:key=lavfi.signalstats.SATAVG:file={tmp}"])
    text = tmp.read_text()
    times = [float(x) for x in re.findall(r"pts_time:([\d.]+)", text)]
    sats = [float(x) for x in re.findall(r"SATAVG=([\d.]+)", text)]
    return list(zip(times, sats, strict=False))


def jumps(levels: list[tuple[float, float]], window: float = JUMP_S
          ) -> list[tuple[float, float]]:
    """(idő, emelkedés LU): ahol az egymást követő `window` hosszú ablakok átlagos hangossága
    JUMP_LU-nál többet nő hallható szintre (a pillanatnyi érték a zenei ütésektől magától is
    ugrál); egy helyen egyszer."""
    import bisect

    times = [t for t, _ in levels]

    def mean(a: float, b: float) -> float | None:
        i, j = bisect.bisect_left(times, a), bisect.bisect_left(times, b)
        vals = [max(v, AUDIBLE_LUFS) for _, v in levels[i:j]]
        return sum(vals) / len(vals) if vals else None
    out: list[tuple[float, float]] = []
    for t, _ in levels[::5]:
        before, after = mean(t - window, t), mean(t, t + window)
        if before is None or after is None:
            continue
        if after > AUDIBLE_LUFS and after - before > JUMP_LU \
                and not (out and t - out[-1][0] < 2.0):
            out.append((t, after - before))
    return out


def dips(levels: list[tuple[float, float]], average: float) -> list[tuple[float, float]]:
    """(kezdet, vég): ahol a pillanatnyi hangosság DIP_S-nál tovább az átlag − DIP_LU alatt
    marad (a csendet a silencedetect külön méri); a fájl végéig tartó mélypont is."""
    out, start = [], None
    end = levels[-1][0] if levels else 0.0
    for t, v in [*levels, (end, average)]:
        low = v < average - DIP_LU
        if low and start is None:
            start = t
        elif not low and start is not None:
            if t - start > DIP_S:
                out.append((start, t))
            start = None
    return out


def title_windows(scene: Path) -> list[tuple[float, float]]:
    """A látható fejezetcímek ablaka (kezdet, vég) a videó idejében, s: a közös
    plan_check.video_title_windows (Fowler #10), a scene.json melletti post.json `output`-jával
    (a nyitás hossza, mint a compose.py-ban)."""
    from citylapse.timeline import Timeline
    from citylapse.video_time import post_output, video_title_windows

    tl = Timeline.from_dict(json.loads(scene.read_text())["timeline"])
    return [(a, b) for a, b, _ in video_title_windows(tl, post_output(scene.parent))]


# a vágás áttűnése körül ennyivel tágabb a kivétel: a villanásmérés (steps) a szomszédos
# STEP_NEIGHBOURS kockával vet össze, a vágásmérés a fekete utáni első kockán jelez
CUT_MARGIN_S = 0.25


def cut_windows(scene: Path | None) -> list[tuple[float, float]]:
    """A vágások tervezett áttűnései a videó idejében, s (2026-11-09; video_time.video_cut_windows,
    a post.json `output`-jával): itt az elsötétülés szándékos. Jelenet nélkül üres."""
    if scene is None:
        return []
    from citylapse.timeline import Timeline
    from citylapse.video_time import post_output, video_cut_windows

    tl = Timeline.from_dict(json.loads(scene.read_text())["timeline"])
    return video_cut_windows(tl, post_output(scene.parent), CUT_MARGIN_S)


def planned(t: float, windows: list[tuple[float, float]]) -> bool:
    """A `t` (s) egy tervezett áttűnésbe esik-e."""
    return any(a <= t <= b for a, b in windows)


def motion_windows(scene: Path) -> list[tuple[float, float, float]]:
    """A `camera.motion_limits` saját határú szakaszai a videó idejében (k23, #232)."""
    from citylapse.timeline import Timeline
    from citylapse.video_time import post_output, video_motion_windows

    data = json.loads(scene.read_text())
    return video_motion_windows(Timeline.from_dict(data["timeline"]), post_output(scene.parent),
                                data["meta"]["camera"])


def still_windows(scene: Path | None) -> list[tuple[float, float]]:
    """A videó szándékosan álló szakaszai (video_time.video_still_windows: a nyitás kitartásai, a
    film utáni zárás); jelenet nélkül üres."""
    if scene is None:
        return []
    from citylapse.timeline import Timeline
    from citylapse.video_time import post_output, video_still_windows

    tl = Timeline.from_dict(json.loads(scene.read_text())["timeline"])
    return video_still_windows(tl, post_output(scene.parent))


def rhythm_report(secs: list[float], *, total: float, titles: list[tuple[float, float]] = (),
                  intro_hold: float = 0.0, stills: list[tuple[float, float]] = ()
                  ) -> tuple[list[str], str]:
    """(figyelmeztetések, összefoglaló sor) a másodpercenkénti változássorból (a change_density
    `rhythm`-je; az i. érték az i + 1. s-ra vonatkozik). A film eleje (EDGE_S, a nyitó állókép)
    és vége (EDGE_S, az elsötétülés) kimarad; a halott másodperc cím alatt nem pangás. Szfv k16
    (#559): a szándékosan álló szakaszba (`stills`, still_windows: a nyitás `rest_s`-e, a film
    utáni zárás) belelógó másodperc sem megállás, sem halott kép."""
    secs = list(secs)
    r = rhythm(secs)
    lo, hi = max(EDGE_S, intro_hold), total - EDGE_S

    def inside(i: int) -> bool:
        return lo < i + 1 < hi and not any(i < b and a < i + 1 for a, b in stills)

    dead = {i for a, b in r.dead for i in range(a, b)}
    bare = [i in dead and inside(i) and not any(s <= i + 1 <= e for s, e in titles)
            for i in range(len(secs))]
    warn = [f"cím nélkül halott kép {mmss(a + 1)}–{mmss(b + 1)} ({b - a} s, legfeljebb "
            f"{DEAD_MAX_S:g} s; a változás < {DEAD:g})"
            for a, b in runs(bare) if b - a > DEAD_MAX_S]
    warn += [f"hirtelen megállás {mmss(i + 1)}-nál (a változás {secs[k]:.1f} → "
             f"{secs[i]:.1f} {i - k} másodperc alatt)"
             for i in r.stops if inside(i) for k in (stop_from(secs, i),)]
    n_dead = len(dead)
    line = (f"ritmus: |Δ| medián {r.diff_median:.2f}, halott {n_dead} s "
            f"({100 * n_dead / max(1, len(secs)):.0f}%), hirtelen megállás "
            f"{sum(1 for i in r.stops if inside(i))}")
    return warn, line


def split_stops(warnings: list[str]) -> tuple[list[str], list[str]]:
    """(hibák, figyelmeztetések) a rhythm_report figyelmeztetéseiből: a hirtelen megállás
    (STOP_ERROR) hiba (Szfv k16, #564, K5), a cím nélküli halott kép figyelmeztetés marad."""
    return ([w for w in warnings if w.startswith(STOP_ERROR)],
            [w for w in warnings if not w.startswith(STOP_ERROR)])


def render_log_problems(paths: list[Path]) -> list[str]:
    """Sydney k3 P1-4: a render naplóiban a betelt EEVEE-árnyéktár („Shadow buffer full”, a vetett
    árnyék kimaradhat) hiba; a cloud_render shadow_full.tsv-je (kocka, kért, elérhető lap) is
    olvasható. Fájlonként egy sor."""
    from citylapse.render_log import read_shadow_tsv, shadow_full, shadow_full_summary

    out = []
    for path in paths:
        if not path.exists():
            out.append(f"{path}: a render-napló nem létezik")
            continue
        if path.suffix == ".tsv":
            items = read_shadow_tsv(path)
        else:
            items = shadow_full(path.read_text(errors="replace"))
        if items:
            out.append(f"{path.name}: {shadow_full_summary(items)}")
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("video", type=Path)
    ap.add_argument("--expect-s", type=float, default=None)
    # k18 (#121): a nyitó, csak címes állókép (output.intro.hold_s) szándékosan áll
    ap.add_argument("--intro-hold", type=float, default=0.0,
                    help="a videó elején ennyi másodpercig engedélyezett az álló kép")
    # k19 (#154): a fejezetcímek ablaka a ritmus-figyelmeztetéshez (opcionális)
    ap.add_argument("--scene", type=Path, default=None,
                    help="a videó scene.json-ja: a cím alatti halott kép nem pangás")
    ap.add_argument("--band-at", type=float, action="append", default=[],
                    help="ebben a másodpercben a sötét sáv szövege kiegyensúlyozott (G3; "
                         "ismételhető, pl. egy fejezetcím alatt)")
    # Sydney k3 P1-4: a render naplója (a tools/cloud_render.py naplója, a gépek Blender-naplója
    # vagy a <frames-dir>.cloud/shadow_full.tsv): a „Shadow buffer full” hiba (kimaradó árnyék)
    ap.add_argument("--render-log", type=Path, action="append", default=[],
                    help="render-napló: a betelt árnyéktár („Shadow buffer full”) hiba "
                         "(ismételhető)")
    ap.add_argument("--loop", action="store_true",
                    help="körbefutó videó: az első és az utolsó kocka egyezzen (#323)")
    args = ap.parse_args()
    if args.scene is None:  # k23 (#232): a templomszakasz határa a scene.json-ból
        guess = Path(__file__).resolve().parent.parent / "data" / args.video.stem / "scene.json"
        args.scene = guess if guess.exists() else None
    # Fowler/Google k23 #18: kiírjuk, melyik jelenet határaival mér (vagy hogy nélküle)
    print(f"jelenet: {args.scene or 'nincs (--scene nélkül: egységes képmozgás-határ)'}")
    problems = render_log_problems(args.render_log)
    fades = cut_windows(args.scene)  # 2026-11-09: a vágások tervezett áttűnése
    total = duration(args.video)
    if args.expect_s is not None and abs(total - args.expect_s) > 0.5:
        problems.append(f"a hossz {total:.2f} s, a várt {args.expect_s:.2f} s")
    streams = probe(args.video)
    # Sydney k1: hangsáv nélkül a hangmérés összeomlott – a hiányt a format_problems jelzi,
    # a hangosság-ellenőrzések pedig kimaradnak
    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    lufs, peak = loudness(args.video) if has_audio else (LUFS_TARGET, MAX_TRUE_PEAK)
    if abs(lufs - LUFS_TARGET) > LUFS_TOL:
        problems.append(f"hangosság {lufs:.1f} LUFS (cél {LUFS_TARGET} ± {LUFS_TOL})")
    if peak > MAX_TRUE_PEAK:
        problems.append(f"valódi csúcs {peak:.1f} dBTP (legfeljebb {MAX_TRUE_PEAK})")
    err = _ffmpeg(["-i", str(args.video), "-map", "0:v",
                   "-vf", f"blackdetect=d={BLACK_MIN_S}:pix_th=0.06,"
                          f"freezedetect=n=0.0005:d={FREEZE_MIN_S}"])
    for a, b in spans(err, "black_start", "black_end", total):
        if a > EDGE_S and b < total - EDGE_S and not (planned(a, fades) and planned(b, fades)):
            problems.append(f"fekete kép {a:.1f}–{b:.1f} s")
    for a, b in spans(err, "lavfi.freezedetect.freeze_start", "lavfi.freezedetect.freeze_end",
                      total):
        if not (a <= 0.05 and b <= args.intro_hold + STILL_TOL_S):  # a nyitó állókép (#121)
            problems.append(f"álló kép {a:.1f}–{b:.1f} s")
    problems += format_problems(streams)
    with tempfile.TemporaryDirectory() as tmp:
        ydif, cuts = frame_diffs(args.video, Path(tmp) / "ydif.txt", hud=hud_rows(args.scene))
        levels = momentary(args.video, Path(tmp) / "m.txt") if has_audio else []
        sats = saturation_curve(args.video, Path(tmp) / "sat.txt")
        motion = motion_seconds(args.video, Path(tmp) / "td.txt")
        strips = band_strips(args.scene) or None  # 2. review CR2-2: az elrendezés csíkjai
        for at in band_times(args.scene, args.band_at):  # G3, FR2-6: a sáv margója a képen
            problems += band_problems(args.video, Path(tmp), at, strips)
        if args.loop or loops(args.scene):  # #323: a körbefutás varrata
            if (seam := seam_diff(args.video, Path(tmp))) > SEAM_DIFF_MAX:
                problems.append(f"körbefutás: az első és az utolsó kocka eltér (képkülönbség "
                                f"{seam:.1f}, legfeljebb {SEAM_DIFF_MAX:g})")
            rows = hud_rows(args.scene) or SEAM_DEFAULT_ROWS  # Codex C3: a HUD-sáv külön
            if (band := seam_band_diff(args.video, Path(tmp), rows)) > SEAM_TILE_MAX:
                problems.append(f"körbefutás: az első és az utolsó kocka HUD-sávja (évszám) "
                                f"eltér (csempe-különbség {band:.1f}, legfeljebb "
                                f"{SEAM_TILE_MAX:g})")
    # a vágás áttűnése (az egész kép sötétül) nem képmozgás: azok a másodpercek kimaradnak
    for a, b, top, lim in motion_spans({s: v for s, v in motion.items()
                                   if EDGE_S < s < total - EDGE_S
                                   and not any(x < s + 1 and s < y for x, y in fades)},
                                  windows=motion_windows(args.scene) if args.scene else ()):
        problems.append(f"túl gyors képmozgás {a}–{b + 1} s (csúcs {top:.1f}, legfeljebb "
                        f"{lim:g})")
    for t, lu in drops(levels):
        if EDGE_S < t < total - EDGE_S:
            problems.append(f"hirtelen elhalkulás {t:.1f} s-nál ({lu:.1f} LU {DROP_S} s alatt)")
    for t, lu in jumps(levels):
        if EDGE_S < t < total - EDGE_S:
            problems.append(f"hirtelen felhangosodás {t:.1f} s-nál ({lu:.1f} LU, "
                            f"{JUMP_S:g} s-os átlagok)")
    for a, b in dips(levels, lufs):
        if EDGE_S < a and b < total - EDGE_S:
            problems.append(f"hosszú mélypont a hangban {a:.1f}–{b:.1f} s (az átlag alatt "
                            f"{DIP_LU:g} LU-val, legfeljebb {DIP_S:g} s)")
    for a, b in spans(_ffmpeg(["-i", str(args.video), "-map", "0:a", "-af",
                               f"silencedetect=n={SILENCE_DB}dB:d={SILENCE_S}"]),
                      "silence_start", "silence_end", total):
        if EDGE_S < a and b < total - EDGE_S:
            problems.append(f"csend {a:.1f}–{b:.1f} s")
    if sats:
        median = sorted(v for _, v in sats)[len(sats) // 2]
        # a záró nagytotál ugyanaz a kocka, mint a nyitó (az epilógus a prológus kockáit
        # játssza), utána szándékos elsötétülés és a forráskártya jön: elég a nyitót mérni
        for name, part in (("nyitó", [v for t, v in sats if t < 2.5]),):
            if part and sum(part) / len(part) < WIDE_SAT_REL * median:
                problems.append(f"fakó {name} kép: telítettség {sum(part) / len(part):.1f}, a "
                                f"film mediánja {median:.1f} (legalább {WIDE_SAT_REL}-szerese)")
    for t, v, median in steps(ydif):
        if EDGE_S < t < total - EDGE_S and not planned(t, fades):
            problems.append(f"villanás / fényességugrás {t:.2f} s-nál (képkülönbség {v:.1f}, "
                            f"körülötte {median:.1f})")
    for t in cuts:
        if EDGE_S < t < total - EDGE_S and not planned(t, fades):
            problems.append(f"váratlan vágás {t:.2f} s-nál")
    secs = measure(args.video, **RHYTHM_OPTS)
    titles = title_windows(args.scene) if args.scene else []
    warnings, rhythm_line = rhythm_report(secs, total=total, titles=titles,
                                          intro_hold=args.intro_hold,
                                          stills=still_windows(args.scene))
    print(f"{args.video}: {total:.2f} s, {lufs:.1f} LUFS, csúcs {peak:.1f} dBTP")
    print(f"  {rhythm_line}" + ("" if args.scene else " (--scene nélkül: címablak nélkül)"))
    stops, warnings = split_stops(warnings)  # #564 (K5): a hirtelen megállás hiba
    problems += stops
    for w in warnings:
        print(f"  FIGYELMEZTETÉS: {w}")
    for p in problems:
        print(f"  HIBA: {p}")
    print("rendben" if not problems else f"{len(problems)} hiba")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
