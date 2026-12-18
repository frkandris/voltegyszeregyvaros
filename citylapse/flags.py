"""Egyszerű sávos zászlók (Latos: zászló az államnév előtt). A zászló oszlopok listája,
minden oszlop felülről lefelé vízszintes sávok listája (hex színek). Pl. Habsburg:
[["#000000", "#FFDA00"]]; az Osztrák–Magyar Monarchia osztott zászlaja két oszlop."""

Rect = tuple[float, float, float, float, tuple[float, float, float]]


def hex_rgb(code: str) -> tuple[float, float, float]:
    code = code.lstrip("#")
    return tuple(int(code[i:i + 2], 16) / 255 for i in (0, 2, 4))


def flag_rects(flag: list[list[str]]) -> list[Rect]:
    """Téglalapok az egységnégyzetben: (x0, y0, x1, y1, rgb), y felfelé nő."""
    if not flag or not all(flag):
        raise ValueError("a zászlóban legalább egy oszlop és sáv kell")
    rects = []
    w = 1 / len(flag)
    for ci, column in enumerate(flag):
        h = 1 / len(column)
        for si, color in enumerate(column):
            top = 1 - si * h
            rects.append((ci * w, top - h, (ci + 1) * w, top, hex_rgb(color)))
    return rects
