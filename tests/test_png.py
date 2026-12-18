import struct
import zlib

import pytest

from citylapse.png import PngError, decode_png


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def _png(width, height, color_type, raw_rows):
    """raw_rows: a szűrőbájttal kezdődő nyers sorok listája."""
    ihdr = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    idat = zlib.compress(b"".join(raw_rows))
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(
        b"IEND", b""
    )


def test_decodes_unfiltered_rgb():
    data = _png(2, 1, 2, [bytes([0, 1, 2, 3, 4, 5, 6])])
    img = decode_png(data)
    assert (img.width, img.height) == (2, 1)
    assert img.pixel(0, 0) == (1, 2, 3)
    assert img.pixel(1, 0) == (4, 5, 6)


def test_decodes_rgba_and_drops_alpha():
    data = _png(1, 1, 6, [bytes([0, 10, 20, 30, 255])])
    assert decode_png(data).pixel(0, 0) == (10, 20, 30)


def test_sub_filter():
    # Sub (1): minden bájthoz hozzáadódik a balra lévő pixel azonos csatornája.
    data = _png(2, 1, 2, [bytes([1, 10, 20, 30, 1, 1, 1])])
    assert decode_png(data).pixel(1, 0) == (11, 21, 31)


def test_up_filter():
    rows = [bytes([0, 10, 20, 30]), bytes([2, 5, 5, 5])]
    assert decode_png(_png(1, 2, 2, rows)).pixel(0, 1) == (15, 25, 35)


def test_average_filter():
    rows = [bytes([0, 10, 20, 30, 0, 0, 0]), bytes([3, 0, 0, 0, 0, 0, 0])]
    img = decode_png(_png(2, 2, 2, rows))
    # első pixel: (bal=0 + fent) // 2
    assert img.pixel(0, 1) == (5, 10, 15)


def test_paeth_filter():
    rows = [bytes([0, 10, 20, 30, 40, 50, 60]), bytes([4, 1, 1, 1, 1, 1, 1])]
    img = decode_png(_png(2, 2, 2, rows))
    # első pixel: a=0, b=fent, c=0 → Paeth = b
    assert img.pixel(0, 1) == (11, 21, 31)


def test_rejects_non_png():
    with pytest.raises(PngError):
        decode_png(b"not a png")


def test_rejects_palette_images():
    data = _png(1, 1, 3, [bytes([0, 0])])
    with pytest.raises(PngError):
        decode_png(data)


def test_encode_decode_roundtrip_rgba():
    from citylapse.png import encode_png

    data = bytes([10, 20, 30, 40, 50, 60, 70, 80, 90, 100, 110, 120, 130, 140, 150, 160])
    img = decode_png(encode_png(2, 2, data))
    assert (img.width, img.height, img.channels) == (2, 2, 4)
    assert img.data == data
