"""A kész videó képváltozása és ritmusa (stdlib + ffmpeg, numpy nélkül).

Fowler #9 (k19 review): a tools/change_density.py-ból kiemelve; a tools/check_render.py és a
tesztek normál importtal használják (előtte importlib-gel, többször töltötték be az eszközt).

A „változás”: a videó `fps` sűrűségű, kis szürke kockáin (a HUD sávjai levágva) a kocka és az
egy másodperccel korábbi kocka pixelenkénti abszolút fényességkülönbségének átlaga (0–255),
másodpercenként átlagolva. A kameramozgást és a tartalom változását együtt méri.
"""

import math
import statistics
import subprocess
from dataclasses import dataclass
from pathlib import Path

DEAD, MOVING = 1.5, 5.0  # ez alatt „halott”, ettől „mozgó” a másodperc (0–255)


def mmss(t: float) -> str:
    """Időpont mm:ss,t alakban (Fowler #10: a change_density, a year_dwell, a caption_times és
    a plan_check közös óraformázója)."""
    return f"{int(t // 60)}:{t % 60:04.1f}"


def runs(flags: list[bool]) -> list[tuple[int, int]]:
    """Az igaz elemek összefüggő futamai [i, j) alakban."""
    out, start = [], None
    for i, flag in enumerate(flags):
        if flag and start is None:
            start = i
        elif not flag and start is not None:
            out.append((start, i))
            start = None
    if start is not None:
        out.append((start, len(flags)))
    return out


def frames(video: Path, fps: float, w: int, h: int, start: float, end: float) -> list[bytes]:
    cmd = ["ffmpeg", "-v", "error", "-ss", str(start), "-i", str(video)]
    if end > start:
        cmd += ["-t", str(end - start)]
    cmd += ["-vf", f"fps={fps},scale={w}:{h}:flags=area,format=gray", "-f", "rawvideo", "-"]
    raw = subprocess.run(cmd, capture_output=True, check=True).stdout
    n = w * h
    return [raw[i:i + n] for i in range(0, len(raw) - n + 1, n)]


def crop(frame: bytes, w: int, h: int, top: float, bottom: float, right: float) -> bytes:
    r0, r1 = int(h * top), int(h * (1 - bottom))
    c1 = int(w * (1 - right))
    return b"".join(frame[r * w:r * w + c1] for r in range(r0, r1))


def mad(a: bytes, b: bytes) -> float:
    return sum(abs(x - y) for x, y in zip(a, b, strict=False)) / max(1, len(a))


def _moments(f: bytes) -> tuple[float, float]:
    n = max(1, len(f))
    mean = sum(f) / n
    return mean, math.sqrt(sum((v - mean) ** 2 for v in f) / n)


def mad_normalized(a: bytes, b: bytes) -> float:
    """A `mad` a teljes kép fény- és kontrasztváltozása nélkül: a `b` kockát az `a` átlagára és
    szórására igazítja (TikTok-k4, #296, kritika-tiktok-k3 P3-1: a templomkiemelés végén
    visszatérő színek 0,5 s alatt 9,2-es „változást” adtak, és utána hamis „hirtelen megállást”;
    a címsötétítés be- és kiúszása ugyanígy). A kép tartalmának mozgása megmarad."""
    ma, sa = _moments(a)
    mb, sb = _moments(b)
    k = sa / sb if sb > 0 else 1.0
    return sum(abs(x - ((y - mb) * k + ma)) for x, y in zip(a, b, strict=False)) / max(1, len(a))


def change_seconds(fr: list[bytes], fps: float, normalize: bool = False) -> list[float]:
    """Másodpercenként egy érték: a másodperc kockáinak átlagos 1 s-os változása (a levágott
    kockákon); az i. érték az (i + 1). másodperc végére vonatkozik. `normalize`: a teljes kép
    fény-/kontrasztváltozása nélkül (mad_normalized; a check_render.py ritmusmérése)."""
    lag = max(1, round(fps))
    diff = mad_normalized if normalize else mad
    per_frame = [diff(fr[i], fr[i - lag]) for i in range(lag, len(fr))]
    secs: list[float] = []
    for s in range(len(per_frame) // lag):
        chunk = per_frame[s * lag:(s + 1) * lag]
        secs.append(sum(chunk) / len(chunk))
    return secs


def measure(video: Path, *, fps: float = 4.0, size: str = "96x54", top: float = 0.12,
            bottom: float = 0.22, right: float = 0.0, start: float = 0.0,
            end: float = 0.0, normalize: bool = False) -> list[float]:
    """A videó másodpercenkénti változássora (ffmpeg); k19 (#154): a check_render.py is
    ezt hívja (TikTok-k4, #296: `normalize`-zal)."""
    w, h = (int(v) for v in size.split("x"))
    raw = frames(video, fps, w, h, start, end)
    return change_seconds([crop(f, w, h, top, bottom, right) for f in raw], fps, normalize)


@dataclass
class Rhythm:
    """A változássor ritmusa (k19, #154, konkurencia-k18 P3-4): az indexek a sor elemei."""
    dead: list[tuple[int, int]]  # halott (< dead) szakaszok [i, j)
    stops: list[int]  # hirtelen megállás: az első halott másodperc (lásd `stop_from`)
    starts: list[int]  # hirtelen indulás: halott után mozgó
    diff_median: float  # a szomszédos másodpercek |Δ|-mediánja
    jumps: int  # háromszoros ugrások száma


def stop_from(secs: list[float], j: int, moving: float = MOVING) -> int:
    """A `j`-nél halottá váló hirtelen megállás utolsó mozgó másodperce (j − 1 vagy j − 2)."""
    return j - 1 if secs[j - 1] >= moving else j - 2


def _is_stop(secs: list[float], j: int, dead: float, moving: float) -> bool:
    """Codex k19 #6: a `j`. másodperc halott, és előtte egy másodperccel mozgó volt – vagy két
    másodperccel, egy nem halott köztes vödörrel. Az 1 s-os összevetés a hirtelen megállást két
    szomszédos vödörre keni el: ha a megállás a másodpercen belül nem középre esik, a sor
    8 → 3 → 0 (a köztes vödör a fázistól függően 0–4 vagy 4–8), és a közvetlen ≥ moving →
    < dead átmenet nem jelzett. A 2 s-nál lassabb fékezés így sem megállás."""
    if secs[j] >= dead or j < 1:
        return False
    if secs[j - 1] >= moving:
        return True
    return j >= 2 and secs[j - 2] >= moving and dead <= secs[j - 1] < moving


def rhythm(secs: list[float], dead: float = DEAD, moving: float = MOVING) -> Rhythm:
    pairs = list(zip(secs, secs[1:], strict=False))
    diffs = [abs(y - x) for x, y in pairs]
    return Rhythm(
        dead=runs([v < dead for v in secs]),
        stops=[j for j in range(1, len(secs)) if _is_stop(secs, j, dead, moving)],
        starts=[i + 1 for i, (x, y) in enumerate(pairs) if x < dead and y >= moving],
        diff_median=statistics.median(diffs) if diffs else 0.0,
        jumps=sum(1 for x, y in pairs if max(x, y) >= 3 and max(x, y) / max(min(x, y), 0.3) >= 3))
