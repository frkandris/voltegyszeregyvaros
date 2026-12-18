"""A render kockaszámai a KÉSZ jelenetből (data/<név>/scene.json), nem a konfigból: a jelenet
előkészítése (scene.build_scene) a kamera útjához nyújtja az idővonalat (auto_keys `_pad`),
a konfig kulcsai ezt nem tartalmazzák (8. kör: a render.sh a konfigból számolt, és a
6664 kockából csak 5393 renderelődött – a film vége és a prológus kimaradt).

Használat: uv run python scripts/render_counts.py data/<név>/scene.json [lépésköz]
Kimenet (egy sor): fps teljes_kockaszám várt_kockaszám prológus_kockái
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from citylapse.timeline import Timeline  # noqa: E402


def render_counts(scene: dict, step: int = 1) -> tuple[int, int, int, int]:
    """(fps, a film kockáinak száma, a lerenderelendő kockák száma a prológussal, a film utáni
    kockák: prológus + az epilógus saját kockái – k23, #234, csak 1-es lépésközzel)."""
    t = scene["timeline"]
    k = t["keys"]
    # a várt kockaszámba a nyitó időhámozás (prológus) kockái is beletartoznak
    tl = Timeline.from_dict({**t, "labels": [], "highlights": [], "effects": []})
    after = len(tl.after_film_frames(step))
    return (t["fps"], k[-1][0] - k[0][0] + 1, len(tl.render_frames(step)) + after, after)


def main(argv: list[str]) -> None:
    scene = json.loads(Path(argv[1]).read_text())
    print(*render_counts(scene, int(argv[2]) if len(argv) > 2 else 1))


if __name__ == "__main__":
    main(sys.argv)
