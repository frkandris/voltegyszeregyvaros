"""Egy TrueType-betű függőleges metrikája Blender és külső csomag nélkül (TikTok-k7 review,
Fowler P2-6, Google G3): a `head` (unitsPerEm), a `hhea` (ascender, descender), az `OS/2`
(sCapHeight) tábla és a karakterek `glyf`-befoglalója (a `cmap` 4-es formátumú alt táblájából).
A blender_contract betűállandóit (FONT_ASCENT, FONT_DESCENT, FONT_CAP_H, FONT_ACCENT_H) a teszt
ezzel veti össze a csomagolt Barlow Condenseddel (assets/fonts)."""

import struct
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class FontMetrics:
    units: int  # unitsPerEm
    ascender: int  # hhea
    descender: int  # hhea (negatív: a talpvonal alatt)
    cap_height: int  # OS/2 sCapHeight
    tops: dict[str, int]  # karakter → a glifa teteje (yMax), egység


def _tables(data: bytes) -> dict[str, tuple[int, int]]:
    count = struct.unpack_from(">H", data, 4)[0]
    out = {}
    for i in range(count):
        tag, _sum, off, length = struct.unpack_from(">4sIII", data, 12 + 16 * i)
        out[tag.decode("latin-1")] = (off, length)
    return out


def _cmap4(data: bytes, cmap_off: int) -> dict[int, int]:
    """Unicode (BMP) → glifaindex a 4-es formátumú (3, 1) vagy (0, x) alt táblából."""
    n = struct.unpack_from(">H", data, cmap_off + 2)[0]
    for i in range(n):
        pid, eid, off = struct.unpack_from(">HHI", data, cmap_off + 4 + 8 * i)
        sub = cmap_off + off
        if struct.unpack_from(">H", data, sub)[0] == 4 and (pid, eid) in ((3, 1), (0, 3), (0, 4)):
            break
    else:
        raise ValueError("nincs 4-es formátumú Unicode cmap")
    seg2 = struct.unpack_from(">H", data, sub + 6)[0]
    ends = sub + 14
    starts = ends + seg2 + 2
    deltas, ranges = starts + seg2, starts + 2 * seg2
    out: dict[int, int] = {}
    for s in range(seg2 // 2):
        end, start = (struct.unpack_from(">H", data, ends + 2 * s)[0],
                      struct.unpack_from(">H", data, starts + 2 * s)[0])
        delta = struct.unpack_from(">h", data, deltas + 2 * s)[0]
        roff = struct.unpack_from(">H", data, ranges + 2 * s)[0]
        for c in range(start, min(end, 0xFFFE) + 1):
            if roff == 0:
                g = (c + delta) & 0xFFFF
            else:
                at = ranges + 2 * s + roff + 2 * (c - start)
                g = struct.unpack_from(">H", data, at)[0]
                g = (g + delta) & 0xFFFF if g else 0
            out[c] = g
    return out


def read_metrics(path: Path, chars: str) -> FontMetrics:
    """A betű metrikája és a `chars` karaktereinek teteje (egységben)."""
    data = Path(path).read_bytes()
    t = _tables(data)
    head = t["head"][0]
    units = struct.unpack_from(">H", data, head + 18)[0]
    long_loca = struct.unpack_from(">h", data, head + 50)[0] == 1
    hhea = t["hhea"][0]
    asc, desc = struct.unpack_from(">hh", data, hhea + 4)
    cap = struct.unpack_from(">h", data, t["OS/2"][0] + 88)[0]
    cmap = _cmap4(data, t["cmap"][0])
    loca, glyf = t["loca"][0], t["glyf"][0]

    def glyph_top(g: int) -> int:
        if long_loca:
            a, b = struct.unpack_from(">II", data, loca + 4 * g)
        else:
            a, b = (2 * v for v in struct.unpack_from(">HH", data, loca + 2 * g))
        if a == b:  # üres glifa (szóköz)
            return 0
        return struct.unpack_from(">h", data, glyf + a + 8)[0]  # yMax
    return FontMetrics(units, asc, desc, cap, {c: glyph_top(cmap.get(ord(c), 0)) for c in chars})
