"""Vázlatnéző (#574): a teljes film a kamera szeméből egy böngészőben megnyíló oldalon, Blender és
felhő nélkül – a forgatókönyv (kamera, idő, feliratok, események) render előtt átnézhető, és
megjegyzések írhatók hozzá.

Bemenet: a prepare_scene scene.json-ja, és a mellette lévő post.json, far.bin, térképrétegek és
fotók. Kimenet: egyetlen önálló HTML (internet és szerver nélkül, dupla kattintással megnyílik; a
three.js a tools/vendor-ból beágyazva). A kamera, az év és minden áttetszőség a terv saját
függvényeiből, kockánként kész számként kerül bele (citylapse/vazlat.py).

Futtatás a projekt gyökeréből
    uv run python tools/vazlat.py data/budapest/scene.json out/budapest/v01.html
"""

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from citylapse import vazlat  # noqa: E402
from citylapse.webview import write_page  # noqa: E402

THREE_JS = Path(__file__).parent / "vendor" / "three.r128.min.js"
FONTS = {"300": "Light", "400": "Regular", "500": "Medium"}


def build_page(scenes: list[Path], labels: list[str], out: Path, assets: list[Path | None]) -> int:
    """Az oldal megírása; a mérete bájtban."""
    plans = [vazlat.load(s, a) for s, a in zip(scenes, assets, strict=True)]
    data, blocks = vazlat.page_data(plans, labels, plans[0].meta["title"])
    fonts = vazlat.Blocks(blocks)
    data["betuk"] = {weight: fonts.add((ROOT / f"assets/fonts/BarlowCondensed-{name}.ttf")
                                       .read_bytes()) for weight, name in FONTS.items()}
    tags = "\n".join(f'<script type="text/plain" id="t-{k}">{v}</script>'
                     for k, v in blocks.items())
    write_page(Path(__file__).with_name("vazlat.html"), out, data, three=THREE_JS.read_text(),
               tombok=f"-->\n{tags}\n<!--")
    return out.stat().st_size


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("scene", type=Path, help="a jelenet scene.json-ja")
    ap.add_argument("out", type=Path, help="a kimeneti HTML")
    ap.add_argument("--masodik", type=Path, help="egy második scene.json, az első mellé")
    ap.add_argument("--cimkek", nargs="+", help="a változatok neve (alapból a fájlnév)")
    ap.add_argument("--adatok", type=Path, help="az első jelenethez tartozó fájlok mappája, ha nem "
                                                "a scene.json mellett vannak")
    ap.add_argument("--masodik-adatok", type=Path, help="ugyanez a második jelenethez")
    a = ap.parse_args()
    scenes = [a.scene, *([a.masodik] if a.masodik else [])]
    labels = a.cimkek or [s.stem if s.stem != "scene" else s.parent.name for s in scenes]
    if len(labels) != len(scenes):
        ap.error(f"{len(scenes)} jelenethez {len(scenes)} címke kell (kapott: {len(labels)})")
    assets = [a.adatok, a.masodik_adatok][:len(scenes)]
    for scene, folder in zip(scenes, assets, strict=True):
        if not ((folder or scene.parent) / "post.json").exists():
            ap.error(f"{scene}: nincs mellette post.json – add meg a hozzá tartozó fájlok mappáját "
                     "(--adatok, --masodik-adatok), különben a nyitás és a zárás hossza téves")
    start = time.time()
    size = build_page(scenes, labels, a.out, assets)
    print(f"{a.out}: {size / 1e6:.1f} MB, {time.time() - start:.1f} s alatt")


if __name__ == "__main__":
    main()
