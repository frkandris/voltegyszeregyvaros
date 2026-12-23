"""Nyers adat → motorfüggetlen jelenetleírás (scene.json).

Használat:  uv run python scripts/prepare_scene.py cities/budapest/film.json \
                [--raw data/raw] [--out data/budapest/scene.json] [--no-cache]

Inkrementális (#450): a nyers geometria, a jelenet (épületmodell + kamera/idővonal), a távoli
dobozok, a raszterrétegek és a hangmérések tartalom szerint kulcsolt lemezcache-ből jönnek
(citylapse/prepare_cache.py), és csak a megváltozott kimeneti fájl íródik újra. A kimenet a
cache-sel és nélküle bájtra azonos. Kikapcsolás: --no-cache vagy CITYLAPSE_PREPARE_CACHE=0.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from array import array
from functools import cache
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from citylapse.audio import (  # noqa: E402
    LEVELLER,
    Loudness,
    audio_sources,
    crescendo_window,
    cue_dict,
    ebur128,
    modification_note,
    parse_integrated_lufs,
    parse_momentary,
    photo_duck_windows,
    plan_cues,
    sound_onset,
)
from citylapse.boundary import edge_treatment  # noqa: E402
from citylapse.boundary import scene_layer as boundary_layer  # noqa: E402
from citylapse.cards import end_card_lines, hook_card_lines, title_card_lines  # noqa: E402
from citylapse.config import load_config  # noqa: E402
from citylapse.extra_buildings import FILE as EXTRA_FILE  # noqa: E402
from citylapse.far import far_roof_palette, year_points  # noqa: E402
from citylapse.fetch import fetch_commons_photo  # noqa: E402
from citylapse.fileio import write_atomic  # noqa: E402
from citylapse.photos import credits_markdown, resolve_caption_photos  # noqa: E402
from citylapse.png import decode_png  # noqa: E402
from citylapse.post import (  # noqa: E402
    closing_credit_lines,
    closing_window,
    epilogue_cloud_frames,
    epilogue_positions,
    post_cuts,
    with_rebuild_curve,
)
from citylapse.prepare_cache import (  # noqa: E402
    FileSnap,
    Key,
    Store,
    canonical,
    file_digest,
    read_snapshot,
    write_if_changed,
)  # noqa: E402
from citylapse.scene import (  # noqa: E402
    GEOMETRY_CFG_KEYS,
    TileMosaic,
    anchor_station_labels,
    ancient_rule,
    assemble_document,
    base_geometry,
    build_bridges,
    build_landcover,
    clip_route_at,
    dated_water_areas,
    far_input_paths,
    far_layer,
    main_road_lines,
    near_file_path,
    network_lines,
    road_lines,
    scene_input_paths,
    water_areas,
    water_mask,
)
from citylapse.seat_cache import source_digest  # noqa: E402
from citylapse.settlers import (  # noqa: E402
    campfire,
    campfire_smoke,
    settle_homes,
    settler_items,
    settler_lines,
)
from citylapse.style import roof_rgb_of  # noqa: E402
from citylapse.terrain import HeightGrid  # noqa: E402
from citylapse.timeline import Timeline  # noqa: E402


def ancient_road_meta(anc: dict, paths: list) -> dict:
    """A meta.ancient_road blokk: év, vonalak, és ha a konfig megadja, az `until` (#410).

    Az `until` nélkül a plan_check a Szentendrén mért 1690-et használja.
    """
    meta = {"year": anc["year"], "paths": paths}
    if "until" in anc:
        meta["until"] = anc["until"]
    return meta

def load_mosaic(tile_dir: Path, zoom: int, paths: list[Path] | None = None,
                read=Path.read_bytes) -> TileMosaic:
    """A domborzatcsempék; `paths`/`read`: a geometria kulcsának listája és pillanatképe (#450)."""
    tiles = {}
    for path in tile_dir.glob(f"{zoom}_*_*.png") if paths is None else paths:
        _, x, y = path.stem.split("_")
        tiles[(int(x), int(y))] = decode_png(read(path))
    if not tiles:
        sys.exit(f"nincs domborzatcsempe itt: {tile_dir} (futtasd a fetch_data.py-t)")
    return TileMosaic(zoom=zoom, tiles=tiles)


HOOK_EVENTS = {"fire": "TŰZVÉSZ", "flood": "ÁRVÍZ", "army": "HÁBORÚ"}  # a hook-felirat eseményei


@cache
def ffmpeg_identity() -> str:
    """Az ffmpeg azonossága a hangmérés cache-kulcsához (Codex #450 P2): a feloldott futtatható
    fájl valódi útvonala, a tartalmának kivonata és a teljes `ffmpeg -version` kimenet (a
    fordítási beállításokkal és a könyvtárak verzióival). Ha nem futtatható, üres."""
    exe = shutil.which("ffmpeg")
    if exe is None:
        return ""
    real = os.path.realpath(exe)
    try:
        run = subprocess.run([real, "-version"], capture_output=True, text=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        return ""
    digest = file_digest(Path(real))
    return f"{real}\n{digest.hex() if digest else '<?>'}\n{run.stdout}"


def loudness_key(path: Path, level: bool) -> Key:
    """A tartós hangmérési cache kulcsa (#450): a fájl tartalma, a `level`, a mérés paraméterei
    (a kiegyenlítő lánca és a mérő/elemző függvények forrása) és az ffmpeg verziója – a többi kód
    változása nem méri újra a hangokat."""
    return (Key("loudness", code=source_digest(ebur128, parse_integrated_lufs, parse_momentary))
            .file("sound", path).json("level", bool(level)).json("skip", 0.0)
            .part("leveller", LEVELLER.encode()).part("ffmpeg", ffmpeg_identity().encode()))


def measure_sounds(audio: dict, audio_dir: Path,
                   store: Store | None = None) -> tuple[dict, dict]:
    """A hangsáv forrásainak mérése (audio.ebur128), fájlonként egyszer (Fowler k20 review-3
    #14: az effekteket eddig kétszer mérte): (integrált hangosság fájlonként – kiegyenlített
    (`level`) zenénél a kiegyenlítés után, ahogy a keverékbe kerül –, az effektek hallható eleje
    (audio.sound_onset; #186: a tüzérség első 2,7 s-a néma volt)). Hiányzó fájl kimarad. A
    `store`-ral a mérés tartós cache-ből jön (#450: csak a megváltozott hangfájlt méri újra)."""
    measured: dict[tuple[str, bool], Loudness | None] = {}

    def measure(s: dict, level: bool) -> Loudness | None:
        if (key := (s["file"], level)) not in measured:
            path = audio_dir / s["file"]
            if store is None or not path.exists():  # hiányzó fájl: None, nincs mit tárolni
                measured[key] = ebur128(path, level=level)
            else:
                measured[key] = store.get_or_compute(loudness_key(path, level),
                                                     lambda: ebur128(path, level=level))
        return measured[key]
    sounds = audio_sources(audio)
    loudness = {s["file"]: m.integrated for s in sounds
                if (m := measure(s, s.get("level", False))) and m.integrated}
    onsets = {s["file"]: sound_onset(m.momentary, m.integrated)
              for s in audio.get("sfx", []) if (m := measure(s, False))}
    return loudness, onsets


CAPTION_TEXT = ("title", "subtitle", "headline")  # a fejezetcím szövegmezői (#450)


def without_caption_text(timeline: dict) -> dict:
    """Az idővonal a fejezetcímek szövege nélkül (a mezők egy rögzített jelre cserélve, hogy a
    jelenlétük ne változzon): a raszterrétegek ezt kapják, így egy feliratjavítás nem építi újra
    a felszínt (#450). A rétegek a címek szövegét nem olvassák; ezt a bájtazonos kimenet
    igazolja."""
    return {**timeline, "captions": [
        {**c, **{k: "·" for k in CAPTION_TEXT if isinstance(c.get(k), str)}}
        for c in timeline.get("captions", [])]}


# a raszterrétegek (build_landcover) nem olvassák ezeket a konfigkulcsokat; nélkülük adjuk át, így
# a kamera, a hang és az ellenőrzés beállításai nem építik újra a felszínt (#450)
LANDCOVER_SKIP_KEYS = ("camera", "audio", "plan_check", "output")


def landcover_cfg(cfg: dict) -> dict:
    """A build_landcover konfigja: a LANDCOVER_SKIP_KEYS és a legfelső szintű `_note…`
    megjegyzések nélkül, az idővonalból csak a
    `networks` (a vasút évei az útrétegben: _road_years) – a film ütemét a Timeline adja."""
    out = {k: v for k, v in cfg.items()
           if k not in LANDCOVER_SKIP_KEYS and not k.startswith("_note")}
    if "timeline" in cfg:
        out["timeline"] = {k: v for k, v in cfg["timeline"].items() if k == "networks"}
    return out


def grid_bytes(terrain: dict) -> bytes:
    """A scene.json terepének kulcsrésze: a fejléc és a magasságok bináris alakja."""
    head = canonical({k: v for k, v in terrain.items() if k != "z"})
    return head + array("d", terrain["z"]).tobytes()


def geometry_key(cfg: dict, raw: Path, near_path: Path | None,
                 land: "Path | FileSnap | None") -> tuple[Key, list[Path]]:
    """1. nyers geometria: a domborzatcsempék (a lista is), az OSM (+ a közeli zónák:
    near_file_path), a land.json (a vízfelületekhez) és a konfig GEOMETRY_CFG_KEYS része. Más
    fájlt nem olvas; a lépés a visszaadott csempelistát és a kulcs pillanatképét (Key.reread)
    használja."""
    zoom = cfg["terrain"]["zoom"]
    geo_cfg = {k: cfg[k] for k in GEOMETRY_CFG_KEYS if k in cfg}
    key = Key("geometry").json("cfg", geo_cfg).json("zoom", zoom)
    tiles = key.glob("tiles", raw / "tiles", f"{zoom}_*_*.png")
    return key.file("osm", raw / "osm.json").file("near", near_path).file("land", land), tiles


def scene_cfg_of(cfg: dict) -> dict:
    """A jelenet (assemble_document) konfigja: a hang beállításai nélkül (nem olvassa őket)."""
    return {k: v for k, v in cfg.items() if k != "audio"}


def scene_key(geo: Key, cfg: dict, land: "Path | FileSnap | None",
              water_png: bytes | None) -> Key:
    """2. jelenet: a geometria kulcsa (láncolva), a konfig (hang nélkül), a land.json (vízfelület,
    fő utak), a vízmaszk és az assemble_document fájljai (scene_input_paths: a proxy táblái, a
    lebontott házak)."""
    key = Key("scene").chain("geometry", geo).json("cfg", scene_cfg_of(cfg))
    for label, path in scene_input_paths(cfg).items():
        key.file(label, path)
    return (key.file("land", land)
            .part("water_png", water_png if water_png is not None else b"<none>"))


def raster_key(cfg: dict, land: "Path | FileSnap", doc: dict, far_body: bytes,
               water_png: bytes | None) -> Key:
    """4. raszterrétegek: pontosan az, amit a build_landcover kap (a jelenet kész házai és
    terepe, a film üteme feliratszöveg nélkül, a landcover_cfg, a land.json, a távoli dobozok és a
    vízmaszk) – egy kameraváltozás csak akkor építi újra, ha a házak vagy az ütem is változik."""
    lc_cfg = landcover_cfg(cfg)
    return (Key("raster").json("cfg", lc_cfg)
            .json("size", cfg["terrain"].get("landcover_px", 2048))
            .file("land", land).json("buildings", doc["buildings"])
            .json("timeline", Timeline.from_dict(without_caption_text(doc["timeline"])))
            .part("terrain", grid_bytes(doc["terrain"])).part("far", far_body)
            .part("water_png", water_png if water_png is not None else b"<none>"))


# a far_layer konfigkulcsai: csak ezeket kapja, így egy fejezet- vagy kameraváltozás nem építi újra
# a távoli dobozokat (a jelenetből a terepet és az effekteket olvassa)
FAR_CFG_KEYS = ("far_buildings", "center", "terrain", "proxy_years", "core", "bbox", "year_range")


def far_inputs(cfg: dict, doc: dict) -> tuple[dict, dict]:
    """A far_layer bemenete: a FAR_CFG_KEYS konfigrész és a jelenetből a terep és az effektek."""
    return ({k: cfg[k] for k in FAR_CFG_KEYS if k in cfg},
            {"terrain": doc["terrain"],
             "timeline": {"effects": doc["timeline"].get("effects", [])}})


def far_key(cfg: dict, doc: dict) -> Key:
    """3. távoli dobozok: a konfigrész, a fájljai (far_input_paths: a CSV és a proxy táblái), a
    terep és az effektek."""
    far_cfg, far_doc = far_inputs(cfg, doc)
    key = Key("far").json("cfg", far_cfg)
    for label, path in far_input_paths(far_cfg).items():
        key.file(label, path)
    return (key.part("terrain", grid_bytes(far_doc["terrain"]))
            .json("effects", far_doc["timeline"]["effects"]))


def main() -> None:
    t_start = time.perf_counter()
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("config", type=Path)
    ap.add_argument("--raw", type=Path, default=Path("data/raw"))
    ap.add_argument("--out", type=Path)
    ap.add_argument("--no-cache", action="store_true",
                    help="minden lépés újraszámol, a cache-t nem olvassa, nem írja (#450)")
    args = ap.parse_args()

    cfg = load_config(args.config)
    store = Store.from_env(no_cache=args.no_cache)
    raw = args.raw / cfg.get("raw_name", cfg["name"])  # változat: az alap város nyers adatai
    out = args.out or Path("data") / cfg["name"] / "scene.json"
    zoom = cfg["terrain"]["zoom"]
    # a land.json egyetlen pillanatképből: a kulcsok kivonata és a parse ugyanazokból a bájtokból
    # (Codex #450 P2: a korán betöltött bemenet ne változhasson a kulcs és az olvasás között)
    land_snap, land_bytes = read_snapshot(raw / "land.json")
    land = json.loads(land_bytes) if land_bytes is not None else None
    # a vízmaszk egyszer: az árvíz szintgörbéjéhez (#248, a pusztulás előtt) és a
    # felszínborításhoz (Fowler/Google k24 #10)
    mask = water_mask(cfg, land, cfg["terrain"].get("landcover_px", 2048)) if land else None
    water_png = mask.to_png() if mask is not None else None
    # kétszintű LOD (#347): a belvároson kívüli közeli zónák körvonalai az Overture-ből
    # (tools/metro_inputs.py --near-out), ahová az OSM-letöltés nem ér el
    near_path = raw / EXTRA_FILE if cfg.get("extra_buildings") else near_file_path(cfg)
    if cfg.get("extra_buildings") and not near_path.exists():
        raise SystemExit(f"hiányzik a {near_path}: futtasd a scripts/fetch_data.py-t")

    @cache
    def water():
        return water_areas(cfg, land) if land else ()

    # 1. nyers geometria (#450): a domborzatcsempék, az OSM-házak, a vízfelületek és a konfig
    # GEOMETRY_CFG_KEYS része → házak és terep; a csempék dekódolása is csak itt
    geo_cfg = {k: cfg[k] for k in GEOMETRY_CFG_KEYS if k in cfg}
    geo_key, tile_paths = geometry_key(cfg, raw, near_path, land_snap if land else None)

    def geometry():  # a csempék, az OSM és a közeli zónák a kulcs pillanatképéből (Key.reread)
        mosaic = load_mosaic(raw / "tiles", zoom, tile_paths, geo_key.reread)
        osm = json.loads(geo_key.reread(raw / "osm.json"))
        if near_path is not None and near_path.exists():
            osm["elements"] += json.loads(geo_key.reread(near_path))["elements"]
        return base_geometry(geo_cfg, osm, mosaic.elevation, water=water(),
                             dated=dated_water_areas(cfg, land) if land else ())

    # 2. jelenet: épületmodell + kamera/idővonal egy egységben (scene.assemble_document: a
    # lassító körök az idővonalat nyújtják, és azon ütemeződik a kinövés); a hang beállításai
    # nem tartoznak bele
    scene_cfg = scene_cfg_of(cfg)
    sc_key = scene_key(geo_key, cfg, land_snap if land else None, water_png)
    doc, warnings = store.get_or_compute(sc_key, lambda: assemble_document(
        scene_cfg, *store.get_or_compute(geo_key, geometry), water=water(),
        main_roads=main_road_lines(cfg, land) if land else (), water_png=water_png,
        dated_water=dated_water_areas(cfg, land) if land else ()))
    for w in warnings:
        print(f"figyelem: {w}", file=sys.stderr)
    written: list[str] = []

    def put(path: Path, body: bytes) -> None:
        if write_if_changed(path, body, write_atomic):
            written.append(str(path))

    out.parent.mkdir(parents=True, exist_ok=True)
    if land is not None:
        if (anc := cfg.get("ancient_road")) is not None:  # k21 (konkurencia-k21 P2-1, P3-4)
            doc["meta"]["ancient_road"] = ancient_road_meta(
                anc, road_lines(cfg, land, ancient_rule(cfg).contains))
        # k8 (#499): a menetelő telepesek helyén kinövő házak ideje (a raszterrétegek, az udvarok
        # előtt, hogy az udvar is a házzal jöjjön)
        homes_tl = Timeline.from_dict(doc["timeline"])
        homes_paths = doc["meta"].get("ancient_road", {}).get("paths")
        homes_grid = HeightGrid.from_dict(doc["terrain"])
        for e in homes_tl.effects:
            if e.kind == "settlers":
                got = settle_homes(e, settler_lines(e, homes_paths), doc["buildings"], homes_tl,
                                  ground=homes_grid.min_under)
                if got:
                    print(f"telepesházak ({e.year:.0f}): {[b['id'] for b in got]}")
    far_points, far_body = [], b""  # kétszintű LOD (#347): a távoli dobozok az utak évéhez
    if cfg.get("far_buildings") is not None:  # 3. a távoli dobozok (a jelenet után)
        far_out = store.get_or_compute(far_key(cfg, doc),
                                       lambda: far_layer(*far_inputs(cfg, doc)))
    else:
        far_out = None
    if far_out is not None:
        far_body, far_meta = far_out
        far_points = year_points(far_body)
        put(out.parent / "far.bin", far_body)
        doc["meta"]["far"] = {"file": "far.bin", **far_meta,
                              **far_roof_palette(cfg["far_buildings"])}  # Sydney k3
        print(f"távoli dobozok: {far_meta}")
    if land is not None:
        # 4. raszterrétegek: csak a valódi bemenetükkel kulcsolva és csak azt kapva (a házak,
        # a film üteme a feliratszövegek nélkül, a terep, a vízmaszk, a távoli dobozok, a
        # konfig landcover_cfg része, land.json)
        lc_cfg, px = landcover_cfg(cfg), cfg["terrain"].get("landcover_px", 2048)
        lc_tl = Timeline.from_dict(without_caption_text(doc["timeline"]))
        lc_key = raster_key(cfg, land_snap, doc, far_body, water_png)
        layers = store.get_or_compute(lc_key, lambda: build_landcover(
            lc_cfg, land, doc["buildings"], far_points=far_points, far_body=far_body, size=px,
            timeline=lc_tl, terrain=HeightGrid.from_dict(doc["terrain"]), water=mask))
        for name, body in (("landcover.png", layers.base), ("streets.png", layers.streets),
                           ("water.png", layers.water), ("ground.png", layers.ground),
                           ("city_streets.png", layers.city_streets),
                           ("streams.png", layers.streams),
                           ("ground_fine.png", layers.ground_fine),
                           ("ground_steps.png", layers.ground_steps),
                           ("streets_cover.png", layers.streets_cover),
                           ("city_streets_cover.png", layers.city_streets_cover),
                           ("marsh_dry.png", layers.marsh_dry),
                           ("dated_water.png", layers.dated_water)):
            if body:  # a finom kód csak filmidő-kódnál (k24, #253)
                put(out.parent / name, body)
        doc["meta"]["landcover"] = {"file": "landcover.png", "streets": "streets.png",
                                    "water": "water.png", "ground": "ground.png",
                                    "city_streets": "city_streets.png",
                                    "streams": "streams.png",
                                    "extent": layers.extent,
                                    "ground_extent": layers.ground_extent,
                                    **layers.code.to_meta(),  # code, clock_step (clock_fade)
                                    # k24 (#253): az udvarok finom kódja és beúszása
                                    "ground_fine": ("ground_fine.png" if layers.ground_fine
                                                    else None),
                                    "ground_fade": layers.ground_fade,
                                    # k7 (#495): a finom kód képén G a lefedettség, B a kód
                                    # (landuse.soften_ground_edges, terrain.year_layer `cover`)
                                    "ground_cover": bool(layers.ground_fine),
                                    # k10 (#513): az útrétegek élsimított lefedettsége
                                    "streets_cover": ("streets_cover.png"
                                                      if layers.streets_cover else None),
                                    "city_streets_cover": ("city_streets_cover.png"
                                                           if layers.city_streets_cover
                                                           else None),
                                    "core": layers.core,  # az útburkolat kora ettől (#64)
                                    "empty_streets": layers.empty_streets,  # #72
                                    # k20, #187; Fowler k21-1 #5: nevesített mezőkkel
                                    "street_lead": (layers.street_lead._asdict()
                                                    if layers.street_lead else None)}
        # Sydney k3: a városonként felülírt udvarszín (plan_check) és a távoli dobozok udvara;
        # csak beállítva, hogy a többi város scene.json-ja ne változzon
        if layers.yard_rgb is not None:
            doc["meta"]["landcover"]["yard_rgb"] = list(layers.yard_rgb)
        if layers.ground_steps:  # k9 (#505): a lefedettség lépcsőfüggvénye (terrain `cover`)
            doc["meta"]["landcover"]["ground_steps"] = "ground_steps.png"
        if layers.marsh_dry:  # k6 (#484): a mocsár száraz pereme a házak körül
            doc["meta"]["landcover"]["marsh_dry"] = "marsh_dry.png"
        if layers.dated_water:  # k9 (#509): a mesterséges tavak az építési évükkel
            doc["meta"]["landcover"]["dated_water"] = "dated_water.png"
            doc["meta"]["landcover"]["dated_water_year"] = cfg["dated_water"]["year"]
            doc["meta"]["landcover"]["straight_water"] = layers.straight_water or []
        if layers.far_yards is not None:
            doc["meta"]["landcover"]["far_yards"] = layers.far_yards
            print(f"távoli udvarok: {layers.far_yards}")
        # k20 (#189, #191): a várossal változó fák és a szőlőhegyek (a `vegetation` konfiggal)
        if layers.trees is not None:
            put(out.parent / "trees.json",
                         json.dumps({"code": layers.code.name, "points": layers.trees},
                                    separators=(",", ":")).encode())
            doc["meta"]["landcover"]["trees"] = "trees.json"
        if layers.eras is not None:
            put(out.parent / layers.eras.meta["file"], layers.eras.png)
            doc["meta"]["landcover"]["eras"] = layers.eras.meta
        net_warnings: list[str] = []
        doc["networks"] = network_lines(cfg, land, net_warnings)
        for w in net_warnings:
            print(f"figyelem: {w}", file=sys.stderr)
        anchor_station_labels(doc["timeline"]["labels"], doc["networks"],
                              doc["timeline"].get("shots", []))
        for eff in doc["timeline"]["effects"]:  # route: a kiemelt út vonalai (11-es út stb.)
            if eff["kind"] == "route" and eff.get("road"):
                eff["paths"] = road_lines(cfg, land, lambda r, n=eff["road"]: r.name == n)
                if eff.get("until_road"):  # csak a másik útig épült szakasz (issue #15)
                    eff["paths"] = clip_route_at(
                        eff["paths"], road_lines(cfg, land,
                                                 lambda r, n=eff["until_road"]: r.name == n))
                    if not eff["paths"]:
                        print(f"figyelem: {eff['road']}: a(z) {eff['until_road']} a vonal "
                              "elején találkozik vele, nincs kiemelés", file=sys.stderr)
                if not eff["paths"]:
                    print(f"figyelem: nincs ilyen nevű út: {eff['road']}", file=sys.stderr)
        settlers_tl = Timeline.from_dict(doc["timeline"])
        ancient_paths = doc["meta"].get("ancient_road", {}).get("paths")
        for eff, e in zip(doc["timeline"]["effects"], settlers_tl.effects, strict=True):
            if eff["kind"] == "army" and (troops := (eff.get("params") or {}).get("troops")):
                # Szfv k16 (#549): a sereg elemei a jelenetben olvasható listaként
                eff["params"]["units"] = [t if isinstance(t, str) else t.get("kind")
                                          for t in troops]
            if eff["kind"] == "settlers":
                # k5 (#477): a saját útja (`line`), ha van; különben az ősi út. k6 (Codex k5 P2,
                # #486): a saját út ősi út nélkül is elég (settlers.settler_lines)
                eff["items"] = settler_items(e, settler_lines(e, ancient_paths),
                                             doc["buildings"], settlers_tl)
                if not eff["items"]:
                    print("figyelem: a telepeseknek nincs helye az útjukon (line vagy ősi út)",
                          file=sys.stderr)
                if campfire(e):  # Szfv k16 (#552): a füst döntése a jelenetben is olvasható
                    eff.setdefault("params", {})["campfire_smoke"] = campfire_smoke(e)
        doc["bridges"] = build_bridges(cfg, doc["buildings"], HeightGrid.from_dict(doc["terrain"]),
                                       roads=list(layers.town_roads),  # Fowler #17
                                       far_points=far_points)
    captions, copies = resolve_caption_photos(
        doc["timeline"]["captions"], lambda title: fetch_commons_photo(title, raw / "photos"))
    doc["timeline"]["captions"] = captions
    for src, rel in copies:  # a fotók a scene.json mellé (a .blend-be csomagolva kerülnek)
        (out.parent / rel).parent.mkdir(parents=True, exist_ok=True)
        put(out.parent / rel, src.read_bytes())
    if copies:  # a videó leírásába is ez kerül (CC BY-SA: szerző, licenc URL, forrás)
        put(out.parent / "photos" / "CREDITS.md", credits_markdown(captions).encode())
    if audio := cfg.get("audio"):  # a hangsáv cue-i (compose.py --audio) és forrásai
        sounds = audio_sources(audio)
        tl = Timeline.from_dict(doc["timeline"])
        loudness, onsets = measure_sounds(audio, raw / "audio", store)
        cues = plan_cues(audio, tl, loudness=loudness, onsets=onsets)
        put(out.parent / "audio.json", json.dumps(
            {"cues": [cue_dict(c) for c in cues], "audio_dir": str(raw / "audio"),
             "photo_ducks": photo_duck_windows(tl),
             "crescendo": crescendo_window(audio, tl),
             "epilogue_gain_db": audio.get("epilogue_gain_db", 0.0),
             # TikTok-k6 (#316): körbefutó sáv – a keverék két vége nullára fut (compose)
             "loop": bool(audio.get("loop"))},
            ensure_ascii=False, indent=1).encode())
        put(out.parent / "AUDIO-CREDITS.md", ("# Zene és hangok forrása\n\n" + "\n".join(
            f"- {s['credit']}" for s in sounds)
            + f"\n\n{modification_note(cfg.get('language', 'hu'))}\n").encode())
    else:  # a hangsáv kikapcsolva: a korábbi audio.json se kapcsolja be a próbán, renderen
        (out.parent / "audio.json").unlink(missing_ok=True)
    tl_doc = Timeline.from_dict(doc["timeline"])
    fronts = [[round(tl_doc.seconds_at(f), 2) for f in tl_doc.effect_frames(e)]
              for e in tl_doc.effects if e.kind == "army"]
    # a hook-nyitás a záró szürkítés előtti utolsó színes kockán ér véget (compose.py)
    heritage = [c for c in tl_doc.captions if c.heritage]
    hook = (round(tl_doc.caption_window(heritage[0])[0]) - 1) if heritage else tl_doc.frame_end
    output = with_rebuild_curve(cfg.get("output", {}), tl_doc)
    # k23 (#234): az epilógus visszaútja és újraépülése saját kockákat kap (a prológus tört
    # időpontjain, egyenletesen) – a scene.json-ból a Blender, a post.json-ból a compose
    epi = (epilogue_positions(tl_doc.prologue_render_frames(), fps=tl_doc.fps,
                              **output["epilogue"]) if output.get("epilogue") else [])
    doc["timeline"]["epilogue_positions"] = epi
    # a kitartásokon a felhők tovább úsznak: a kitartott kockák száma a szakaszokból (#252,
    # Fowler/Google k24 #9)
    doc["timeline"]["epilogue_cloud_frames"] = (
        epilogue_cloud_frames(tl_doc.prologue_render_frames(), fps=tl_doc.fps,
                              **output["epilogue"]) if output.get("epilogue") else [])
    # Szfv k16 (#547): a záró visszatekerés saját renderelt szakasz (output.rewind_rendered): a
    # hossza az output.rewind_s, a scene.json-ból a Blender, a post.json-ból a compose
    closing_s = (float(output.get("rewind_s", 0.0)) if output.get("rewind_rendered") else 0.0)
    doc["timeline"]["closing_rewind_seconds"] = closing_s
    closing = Timeline.from_dict(doc["timeline"]).closing_frames
    if closing_s and not closing:
        sys.exit("output.rewind_rendered: a saját záró visszatekeréshez prológus kell "
                 "(timeline.prologue_seconds)")
    put(out.parent / "post.json",
                 json.dumps({"desaturate": fronts, "hook_frame": hook,
                             "epilogue_frames": len(epi),
                             # Szfv k16 (#547): a saját záró visszatekerés kockái (compose)
                             "closing_frames": closing,
                             # a film kockaszáma: az előnézet hangja a kész videó szerint
                             # illeszkedik (compose.preview_fit, Codex k19 #3)
                             "film_frames": tl_doc.frame_end - tl_doc.frame_start + 1,
                             # a fejezetek megállásai (s): ekkor sötétül a kép széle (issue #16)
                             "spotlights": [[round(tl_doc.seconds_at(f), 2)
                                             for f in tl_doc.caption_window(c)]
                                            for c in tl_doc.captions if c.show],
                             "prologue_frames": tl_doc.prologue_frames,
                             # a záró kihúzás (az utolsó cím vége – a film vége, s): a források;
                             # rendező #546 (2026-11-21) óta minden városra alapból nincs: a
                             # források a YouTube-leírásba mennek (2026-11-22: a Sydney
                             # post.json-ja a régi alap igaz értékkel kreditablakot kapott)
                             "credits_window": closing_window(
                                 tl_doc, cfg.get("output", {}).get("closing_credits", False)),
                             "output": output,
                             # Szfv k16 (#547): a záró visszatekerés év/s-a egyenletes
                             # (output.rewind_even_years; compose._append_rewind)
                             **({"rewind_keys": [list(k) for k in tl_doc.keys
                                                 if k[0] <= tl_doc.frame_end]}
                                if output.get("rewind_even_years") else {}),
                             # 2026-11-09: a vágások áttűnése kockában (a fekete első kockája
                             # a film elejétől, elsötétülés, fekete, kivilágosodás; compose.py,
                             # post.cut_fade_filter)
                             **({"cuts": post_cuts(tl_doc)} if tl_doc.cuts else {})}
                            ).encode())
    events = [HOOK_EVENTS[k] for k in dict.fromkeys(e.kind for e in tl_doc.effects)
              if k in HOOK_EVENTS]
    put(out.parent / "cards.json", json.dumps(  # nyitó- és záróképernyő szövegei
        {"format": cfg.get("format", "horizontal"),
         "hook": hook_card_lines(cfg, events), "title": title_card_lines(
             cfg, events if not cfg.get("output", {}).get("intro", {}).get("hook_s", 1) else []),
         "end": end_card_lines(cfg, doc["timeline"]["captions"]),
         # a források a záró kihúzás alatt (issue #36)
         "credits": [[line, "credit"] for line in closing_credit_lines(
             music=cfg.get("audio", {}).get("music", []),  # {credit, author?} (#43)
             sounds=[s.get("credit", "") for s in cfg.get("audio", {}).get("sfx", [])],
             photos=[c["photo"] for c in doc["timeline"]["captions"] if c.get("photo")])]},
        ensure_ascii=False, indent=1).encode())
    # a városhatár (citylapse.boundary; Sydney k4, Szfv k16 #553): csak a konfig
    # `city_boundary`-jével, a többi város scene.json-ja nem változik
    if (cb := boundary_layer(cfg, doc, far_body, mask)) is not None:
        cb_png, doc["meta"]["city_boundary"] = cb
        put(out.parent / doc["meta"]["city_boundary"]["file"], cb_png)
        doc["meta"]["city_edge"] = edge_treatment(doc["meta"]["city_boundary"])  # #553
        print(f"városhatár: {doc['meta']['city_boundary']['size']} cella")
    for b in doc["buildings"]:  # Szfv k16 (#545): a tetőszín Blender nélkül is ellenőrizhető
        if b.get("roof_shape") is not None:  # (csak a `roof_forms` kapcsolóval, Sydney változatlan)
            b["roof_color"] = [round(v, 4) for v in roof_rgb_of(b)]
    put(out, json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode())
    s, z = doc["stats"], doc["terrain"]["z"]
    print(f"{out}: {s['buildings']} épület ({s['osm_years']} forrásolt évszámmal, "
          f"{s['proxy_years']} becsülttel), rács {doc['terrain']['nx']}×{doc['terrain']['ny']}, "
          f"magasság {min(z):.0f}–{max(z):.0f} m")
    for problem in store.problems:  # Codex #450 P1: nem deklarált vagy közben változott bemenet
        print(f"prepare-cache figyelem: {problem}", file=sys.stderr)
    print(f"prepare-cache: {store.summary() or 'nincs lépés'}; újraírt fájl: {len(written)}; "
          f"összesen {time.perf_counter() - t_start:.1f} s", file=sys.stderr)


if __name__ == "__main__":
    main()
