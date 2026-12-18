"""A robbanás tűz nélkül (Szfv k17 Ú1, #570): a bazilika `params.blast` évének rövid látványa.

A fejezet kockája után BLAST_DELAY_S csend, aztán BLAST_S alatt villanás, a talajon szétfutó
porgyűrű, gyorsan oszló porpamacsok és röpülő kődarabok; közben a délnyugati torony csonkig leomlik
és a tetők beszakadnak (structures.basilica `blast`, structures.key_frame). Tűz, láng nincs.

Minden a robbanás óta eltelt másodperc tiszta függvénye (`state`), a torony talpához mérve
(méter); a Blender (blender/scenekit/blast.py), a vázlatnéző és a plan_check ugyanezt használja."""

import math
from typing import NamedTuple

from .hashing import unit_hash

BLAST_DELAY_S = 1.0  # a fejezet kockája után ennyi csend: a néző előbb lássa a még álló tornyot
BLAST_S = 2.5  # a látvány teljes hossza (docs/szekesfehervar-k17-forgatokonyvek.md: 2–3 s)
FALL_S = 0.9  # a torony és a tetők ennyi alatt esnek le
COLLAPSE_YEARS = 0.1  # a leomlás a blast évének ennyi (jelképes) része; key_frame teszi filmidőre
FLASH_S = 0.4
FLASH_PEAK_S = 0.08
FLASH_M = 45.0  # a villanás gömbjének sugara a csúcsán
RING_M = 190.0  # a porgyűrű végső sugara
PUFFS, PUFF_M = 14, 30.0  # a porpamacsok száma és végső sugara
STONES, STONE_M = 16, 4.5  # a kődarabok száma és mérete
GRAVITY = 30.0  # m/s²: a 9,81-nél gyorsabb, hogy a kövek a látványon belül földet érjenek


class Ring(NamedTuple):
    radius: float
    alpha: float


class Puff(NamedTuple):
    x: float
    y: float
    z: float
    radius: float
    alpha: float


class Stone(NamedTuple):
    x: float
    y: float
    z: float


class State(NamedTuple):
    flash: float
    ring: Ring
    puffs: list[Puff]
    stones: list[Stone]


class Blast(NamedTuple):
    index: int  # az effekt sorszáma
    effect: object
    frame: float  # a robbanás kockája


def blast_year(effect) -> float | None:
    """A szerkezet robbanásának éve (`params.blast`), vagy None."""
    if effect.kind != "structure":
        return None
    return (effect.params or {}).get("blast")


def blast_frame(timeline, year: float) -> float:
    return timeline.chapter_frame(year) + BLAST_DELAY_S * timeline.fps


def scene_blasts(timeline) -> list[Blast]:
    """Az idővonalra eső robbanások."""
    return [Blast(i, e, blast_frame(timeline, y)) for i, e in enumerate(timeline.effects)
            if _in_film(timeline, y := blast_year(e))]


def _in_film(timeline, y0: float | None) -> bool:
    return y0 is not None and timeline.keys[0][1] <= y0 <= timeline.keys[-1][1]


def collapse_frame(timeline, y0: float | None, year: float) -> float | None:
    """A leomlás jelképes évének (a robbanás `y0` éve … + COLLAPSE_YEARS) kockája, gyorsulva esve;
    más évre, vagy ha az `y0` nincs a filmben, None."""
    if not _in_film(timeline, y0) or not y0 <= year <= y0 + COLLAPSE_YEARS + 1e-9:
        return None
    share = min((year - y0) / COLLAPSE_YEARS, 1.0)
    return blast_frame(timeline, y0) + FALL_S * timeline.fps * math.sqrt(share)


def stone_spin(k: int) -> tuple[float, float]:
    """A k. kődarab forgása a levegőben (rad/s, x és y körül)."""
    return 2 + k % 3, 3 - k % 2


def state(t: float) -> State:
    """A látvány a robbanás után `t` másodperccel, a torony talpához mérve (m)."""
    live = 0.0 <= t < BLAST_S
    u = min(max(t / BLAST_S, 0.0), 1.0)
    out = 1.0 - (1.0 - u) ** 3  # a lökés: gyors indulás, lassuló terjedés
    flash = 0.0
    if live and t < FLASH_S:
        flash = (t / FLASH_PEAK_S if t < FLASH_PEAK_S
                 else (FLASH_S - t) / (FLASH_S - FLASH_PEAK_S))
    fade = (1.0 - u) ** 1.5 if live else 0.0
    puffs = []
    for k in range(PUFFS):
        ang = 2 * math.pi * (k + 0.6 * unit_hash("blast-puff-a", k)) / PUFFS
        reach = 15.0 + 55.0 * unit_hash("blast-puff-r", k)
        rise = 10.0 + 45.0 * unit_hash("blast-puff-z", k)
        size = PUFF_M * (0.6 + 0.4 * unit_hash("blast-puff-s", k))
        puffs.append(Puff(math.cos(ang) * reach * out, math.sin(ang) * reach * out,
                          6.0 + rise * out, size * (0.25 + 0.75 * out), 0.85 * fade))
    stones = []
    for k in range(STONES):
        ang = 2 * math.pi * (k + 0.8 * unit_hash("blast-stone-a", k)) / STONES
        speed = 30.0 + 45.0 * unit_hash("blast-stone-v", k)
        up = 22.0 + 12.0 * unit_hash("blast-stone-u", k)
        z0 = 8.0 + 30.0 * unit_hash("blast-stone-z", k)
        land = (up + math.sqrt(up * up + 2 * GRAVITY * z0)) / GRAVITY
        s = min(max(t, 0.0), land)  # földet érés után fekve marad
        stones.append(Stone(math.cos(ang) * speed * s, math.sin(ang) * speed * s,
                            max(z0 + up * s - GRAVITY * s * s / 2, 0.0)))
    return State(flash, Ring(RING_M * out, 0.8 * fade), puffs, stones)
