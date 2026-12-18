"""Minimális PNG-dekóder 8 bites RGB/RGBA, nem váltottsoros képekhez.

A Terrarium-domborzatcsempékhez elég, és nem kell hozzá Pillow, így Blender
Pythonjában és a rendszer-Pythonban is ugyanígy fut.
"""

import struct
import zlib
from dataclasses import dataclass

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_CHANNELS = {2: 3, 6: 4}  # színtípus → csatornaszám


class PngError(ValueError):
    pass


@dataclass(frozen=True)
class Image:
    width: int
    height: int
    channels: int
    data: bytes  # sorfolytonos, szűrő nélküli pixelbájtok

    def pixel(self, x: int, y: int) -> tuple[int, int, int]:
        i = (y * self.width + x) * self.channels
        return (self.data[i], self.data[i + 1], self.data[i + 2])


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c


def _unfilter(raw: bytes, width: int, height: int, bpp: int) -> bytes:
    stride = width * bpp
    out = bytearray(stride * height)
    prev = bytearray(stride)
    pos = 0
    for y in range(height):
        ftype = raw[pos]
        line = bytearray(raw[pos + 1 : pos + 1 + stride])
        pos += 1 + stride
        if ftype == 1:
            for i in range(bpp, stride):
                line[i] = (line[i] + line[i - bpp]) & 0xFF
        elif ftype == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 0xFF
        elif ftype == 3:
            for i in range(stride):
                left = line[i - bpp] if i >= bpp else 0
                line[i] = (line[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:
            for i in range(stride):
                left = line[i - bpp] if i >= bpp else 0
                upleft = prev[i - bpp] if i >= bpp else 0
                line[i] = (line[i] + _paeth(left, prev[i], upleft)) & 0xFF
        elif ftype != 0:
            raise PngError(f"ismeretlen szűrőtípus: {ftype}")
        out[y * stride : (y + 1) * stride] = line
        prev = line
    return bytes(out)


def decode_png(data: bytes) -> Image:
    if not data.startswith(PNG_SIGNATURE):
        raise PngError("nem PNG")
    pos = len(PNG_SIGNATURE)
    header = None
    idat = bytearray()
    while pos + 8 <= len(data):
        (length,) = struct.unpack(">I", data[pos : pos + 4])
        kind = data[pos + 4 : pos + 8]
        body = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if kind == b"IHDR":
            header = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            idat += body
        elif kind == b"IEND":
            break
    if header is None:
        raise PngError("hiányzó IHDR")
    width, height, depth, color_type, _, _, interlace = header
    if depth != 8 or color_type not in _CHANNELS or interlace != 0:
        raise PngError(f"nem támogatott formátum (mélység={depth}, színtípus={color_type})")
    channels = _CHANNELS[color_type]
    try:
        raw = zlib.decompress(bytes(idat))
    except zlib.error as exc:
        raise PngError(f"sérült IDAT: {exc}") from exc
    if len(raw) != height * (1 + width * channels):
        raise PngError("az IDAT mérete nem egyezik a fejléccel")
    return Image(width, height, channels, _unfilter(raw, width, height, channels))


def _chunk(kind: bytes, body: bytes) -> bytes:
    return (struct.pack(">I", len(body)) + kind + body
            + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF))


def encode_png(width: int, height: int, rgba: bytes) -> bytes:
    """8 bites RGBA PNG (szűrő nélküli sorokkal); a felszínborítási textúrához."""
    stride = width * 4
    if len(rgba) != stride * height:
        raise PngError(f"a pixeladat hossza {len(rgba)}, várt {stride * height}")
    raw = b"".join(b"\x00" + rgba[y * stride:(y + 1) * stride] for y in range(height))
    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (PNG_SIGNATURE + _chunk(b"IHDR", header) + _chunk(b"IDAT", zlib.compress(raw, 6))
            + _chunk(b"IEND", b""))


def decode_png16(data: bytes) -> tuple[int, int, list[int]]:
    """16 bites RGBA PNG (citylapse.boundary.encode_field) → (szélesség, magasság, a minták
    sorfolytonosan, csatornánként 0–65535)."""
    if not data.startswith(PNG_SIGNATURE):
        raise PngError("nem PNG")
    pos, header, idat = len(PNG_SIGNATURE), None, bytearray()
    while pos + 8 <= len(data):
        (length,) = struct.unpack(">I", data[pos:pos + 4])
        kind, body = data[pos + 4:pos + 8], data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if kind == b"IHDR":
            header = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            idat += body
        elif kind == b"IEND":
            break
    if header is None:
        raise PngError("hiányzó IHDR")
    width, height, depth, color_type, _, _, interlace = header
    if depth != 16 or color_type != 6 or interlace != 0:
        raise PngError(f"nem 16 bites RGBA (mélység={depth}, színtípus={color_type})")
    raw = _unfilter(zlib.decompress(bytes(idat)), width, height, 8)
    return width, height, list(struct.unpack(f">{width * height * 4}H", raw))
