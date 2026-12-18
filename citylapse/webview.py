"""A böngészős nézőoldalak (tools/camera_map.py, tools/vazlat.py) közös, tiszta része: a kamera
érzékelője, a színek sRGB-be váltása, a ház teteje és a sablon kitöltése. Blender nélkül."""

import json
from pathlib import Path

from .style import RGB, building_style

LENS_SENSOR_MM = 36.0  # a film kamerájának érzékelője a hosszabb képoldalon
DATA_MARK = "/*DATA*/null"


def linear_to_srgb(rgb) -> tuple[float, ...]:
    return tuple(12.92 * c if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055 for c in rgb)


def hex_color(rgb) -> str:
    return "#" + "".join(f"{max(0, min(255, round(c * 255))):02x}" for c in rgb)


def landmark_roof(b: dict) -> RGB:
    """A tető színe: a műemléké a sajátja, a többié a sorsolt (style.building_style)."""
    lm = b.get("landmark") or {}
    return lm.get("roof") or building_style(b["id"], b["year"], b.get("kind", ""))[0]


def script_json(data) -> str:
    """JSON, amely `<script>` közé tehető: a `</` nem zárhatja le a blokkot (egy fejezetcím vagy
    épületnév szövege sem)."""
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")


def write_page(template: Path, out: Path, data, **parts: str) -> None:
    """A sablon kitöltése: az adat a DATA_MARK helyére, a `parts` szövegei a `/*NEV*/` jelek
    helyére; hiányzó jel hiba (különben üres oldal készülne)."""
    text = template.read_text()
    marks = {DATA_MARK: script_json(data), **{f"/*{k.upper()}*/": v for k, v in parts.items()}}
    for mark in marks:
        if text.count(mark) != 1:
            raise ValueError(f"{template.name}: a(z) {mark} jel {text.count(mark)}-szer szerepel "
                             "(pontosan egyszer kell)")
    for mark, value in marks.items():
        text = text.replace(mark, value)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text)
