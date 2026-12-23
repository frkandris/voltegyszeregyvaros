"""Nyers adat letöltése egy város-konfigurációhoz: OSM-épületek + Terrarium-domborzatcsempék.

Használat:  uv run python scripts/fetch_data.py cities/budapest/film.json [--out data/raw]
            [--refresh] [--force]
Hálózat kell hozzá (overpass-api.de, s3.amazonaws.com). A meglévő fájlokat nem tölti le
újra. Ha az OSM-lekérdezés (pl. a bbox vagy a terepmargó) megváltozott, hibával kilép: a
frissítés csak `--refresh`-sel megy (Szfv k16, #558: a render.sh hívja, és a k14-es
próbarender csendben újratöltötte a land.json-t). A `--force` mindent újratölt.
"""

import argparse
import http.client
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from citylapse.config import load_config, terrain_bbox  # noqa: E402
from citylapse.extra_buildings import FILE, fetch_extra, few_houses_hint  # noqa: E402
from citylapse.fetch import (  # noqa: E402
    FetchError,
    fetch_commons_photo,
    fetch_file,
    fetch_land,
    fetch_osm,
    fetch_tiles,
)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("config", type=Path)
    ap.add_argument("--out", type=Path, default=Path("data/raw"))
    ap.add_argument("--force", action="store_true", help="minden fájl újratöltése")
    ap.add_argument("--refresh", action="store_true",
                    help="az OSM-fájlok újratöltése, ha a lekérdezésük megváltozott (#558)")
    args = ap.parse_args()

    cfg = load_config(args.config)
    base = args.out / cfg.get("raw_name", cfg["name"])  # változat: közös nyers adatok
    base.mkdir(parents=True, exist_ok=True)
    try:
        # kétszintű LOD (#347): a részletes OSM-házak csak a közeli zónák téglalapjára
        osm_bbox = cfg.get("far_buildings", {}).get("osm_bbox", cfg["bbox"])
        n = fetch_osm(osm_bbox, base / "osm.json", force=args.force, refresh=args.refresh)
        print("OSM: gyorsítótárból" if n is None else f"OSM: {n} elem letöltve")
        houses = len(json.loads((base / "osm.json").read_bytes())["elements"])
        if cfg.get("extra_buildings"):
            added = fetch_extra(cfg["bbox"], base, force=args.force)
            count = len(json.loads((base / FILE).read_bytes())["elements"])
            print(f"Pótolt házak: {count}" + (" (gyorsítótárból)" if added is None else ""))
            houses += count
        if hint := few_houses_hint(houses, cfg["timeline"].get("population")):
            print(f"FIGYELEM: {hint}", file=sys.stderr)
        t = fetch_tiles(terrain_bbox(cfg), cfg["terrain"]["zoom"], base / "tiles",
                        force=args.force)
        if cfg.get("land_source") == "overture":  # nagyváros: az Overpass ekkora területre nem bír
            if not (base / "land.json").exists():
                raise SystemExit(f"hiányzik a {base / 'land.json'}: tools/metro_inputs.py "
                                 "--land-out (tools/README.md)")
            print("Felszínborítás: Overture (tools/metro_inputs.py)")
        else:
            n = fetch_land(terrain_bbox(cfg), base / "land.json", force=args.force,
                           refresh=args.refresh)
            print("Felszínborítás: gyorsítótárból" if n is None else f"Felszínborítás: {n} elem")
        print(f"Domborzat: {t} új csempe")
        photos = [c["photo"]["commons"] for c in cfg["timeline"].get("captions", [])
                  if c.get("photo")]
        for title in photos:
            fetch_commons_photo(title, base / "photos", force=args.force)
        if photos:
            print(f"Fotók: {len(photos)} (Wikimedia Commons)")
        audio = cfg.get("audio", {})
        sounds = [*audio.get("music", []), *audio.get("sfx", []),
                  *([audio["ambience"]] if audio.get("ambience") else [])]
        for s in sounds:
            fetch_file(s["url"], base / "audio" / s["file"], force=args.force)
        if sounds:
            print(f"Hangok: {len(sounds)}")
    except (FetchError, OSError, http.client.HTTPException) as exc:
        sys.exit(f"letöltési hiba: {exc}")


if __name__ == "__main__":
    main()
