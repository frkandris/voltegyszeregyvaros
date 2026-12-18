"""A közös kutató-parancscsalád belépője: ``python3 -I tools/city_research.py <parancs> --city <város>``.

Parancsok (a városi paraméterek a ``cities/<város>/research/spec.json`` specifikációból jönnek):

- ``maps-catalog``   történeti térképek nyers katalógusa (Commons + Hungaricana)
- ``maps-download``  kiválasztott térképek letöltése (spec-lista vagy katalógus-CSV)
- ``gazetteer``      városrész-nevek/koordináták az OSM-ből (Overpass)
- ``maps-build``     beépülés-idősor és katalógus-CSV a megnézett térképekből (városi adapter)
- ``rail``           a konfig ``rail_lines`` mezője (OSM ``ref`` vagy kézi táblázat)
- ``landmarks``      műemlék-referenciák (collect/fill/render/…; városi adapter)
- ``wiki``           Wikipédia-szócikkek sima szövege; ``wiki-grep``; ``wikitext``
- ``web-text``       weboldalak sima szöveggé alakítása
- ``osm``            határ / épületek / vizek (boundary|buildings|water)
- ``osm-places``     helynevek a határon belül (JSON + CSV)
- ``osm-features``   névre/``historic``/``memorial`` címkére keresett objektumok

A városi szabályok (katalógusok, történeti szabályok, évbecslések) a spec-ben vagy a spec
``adapters`` kulcsában megnevezett városi szkriptben maradnak.
"""

# ruff: noqa: E501 – hosszú magyar docstring-sorok

from __future__ import annotations

import argparse
import importlib
import json
import pathlib
import sys

from . import catalog, download, gazetteer, osm, rail, wiki, wikipedia
from . import spec as specmod


def _adapter(spec: dict, command: str, rest: list[str]) -> int:
    name = spec.get("adapters", {}).get(command)
    if not name:
        raise SystemExit(f"{spec['slug']}: nincs '{command}' adapter a specifikációban")
    sys.path.insert(0, str(specmod.TOOLS_DIR))
    mod = importlib.import_module(name)
    sys.argv = [f"tools/{name}.py", *rest]
    mod.main()
    return 0


# --- argumentum-ellenőrzés városonként és módonként -------------------------------------------------
# Minden ellenőrző (spec, a, error) alakú; az `error` a parancs saját `parser.error`-ja, amely
# érthető üzenettel, 2-es kilépési kóddal áll le (nem később TypeError/AttributeError).


def _check_maps_catalog(spec, a, error):
    if "catalog" not in spec:
        error(f"{spec['slug']}: nincs katalógus-szakasz a specifikációban (városi adapter kell)")


def _check_maps_download(spec, a, error):
    if a.catalog:
        missing = [n for n, v in (("--meta", a.meta), ("--dest", a.dest), ("--ids", a.ids)) if not v]
        if missing:
            error("a --catalog módhoz kell: " + ", ".join(missing))
        if a.out or a.only:
            error("a --catalog mód nem fogad kimeneti mappát és --only-t")
    else:
        if not a.out:
            error("kell a kimeneti mappa (vagy a --catalog mód a --meta, --dest, --ids mellett)")
        if "selection" not in spec.get("download", {}):
            error(f"{spec['slug']}: nincs download.selection; használd a --catalog módot")
        if a.meta or a.dest or a.ids or a.region:
            error("a --meta/--dest/--ids/--region csak a --catalog móddal együtt értelmes")


def _check_gazetteer(spec, a, error):
    if "gazetteer" not in spec:
        error(f"{spec['slug']}: nincs gazetteer-szakasz a specifikációban")
    out = a.out or a.out_pos
    if not out:
        error("kell a kimeneti JSON (pozíció vagy --out)")
    if a.out and a.out_pos and a.out != a.out_pos:
        error("a pozíciós kimenet és a --out különbözik")
    mode = spec["gazetteer"]["mode"]
    if mode == "bbox_places" and a.gap is not None:
        error("a --gap csak az area_report módban (határon belüli gazetteer) értelmes")
    if mode == "area_report" and a.bbox:
        error("a --bbox csak a bbox_places módban értelmes")


def _check_rail(spec, a, error):
    cfg = spec.get("rail")
    if not cfg:
        error(f"{spec['slug']}: nincs rail-szakasz a specifikációban")
    if cfg["method"] == "osm_ref" and not a.config:
        error("az osm_ref módszerhez kell a --config (a nyers adat neve belőle jön)")
    if a.write and not a.config:
        error("a --write-hoz kell a --config (ezt írja át)")
    if cfg["method"] == "table" and (a.raw or a.step_m is not None):
        error("a --raw és a --step-m csak az osm_ref módszerhez való")


def _check_wiki(spec, a, error):
    layout = a.layout or spec.get("wiki", {}).get("layout", "prefixed")
    if layout == "coords_json" and any(i.startswith("search:") for i in a.items):
        error("a search: tétel csak a prefixed elrendezésben működik")


def _check_osm(spec, a, error):
    if "area_name" not in spec.get("osm", {}):
        error(f"{spec['slug']}: nincs osm.area_name a specifikációban")
    if a.step != "boundary" and a.name:
        error("a --name csak a boundary lépéshez való")


def _check_osm_places(spec, a, error):
    if "osm_places" not in spec or "osm" not in spec:
        error(f"{spec['slug']}: nincs osm/osm_places szakasz a specifikációban")
    if a.from_json and a.json:
        error("a --from-json mellett a --json (nyers válasz mentése) értelmetlen")
    if a.from_json and a.area:
        error("a --from-json mellett az --area értelmetlen")


def _check_osm_features(spec, a, error):
    if "osm_features" not in spec:
        error(f"{spec['slug']}: nincs osm_features-szakasz a specifikációban")


def _check_adapter(spec, a, error):
    error(f"{spec['slug']}: nincs ilyen adapter a specifikációban (adapters)")


def _main_maps_catalog(spec, a):
    catalog.collect(spec, a.out, with_records=not a.no_records)


def _main_maps_download(spec, a):
    if a.catalog:
        download.download_catalog(
            a.catalog, a.meta, a.dest, a.ids, a.max_px, a.region
        )
    else:
        download.download_selection(spec, a.out, set(filter(None, a.only.split(","))))


def _main_gazetteer(spec, a):
    gz = spec["gazetteer"]
    out = a.out or a.out_pos
    if gz["mode"] == "bbox_places":
        rows = gazetteer.fetch_bbox_places(gz, a.bbox)
        with open(out, "w", encoding="utf-8") as f:
            json.dump(rows, f, ensure_ascii=False, indent=0)
        print(f"{len(rows)} hely -> {out}")
    else:
        report, s = gazetteer.fetch_area_report(spec, a.gap)
        gazetteer.write_json(pathlib.Path(out), report, indent=1)
        print(
            f"helyek {s['places']}, nevesített területek {s['landuse']}, társasház "
            f"{s['apartments']} → {s['clusters']} tömb; határ {s['bounds']}"
        )


def _main_rail(spec, a):
    rail.run(
        spec,
        pathlib.Path(a.input),
        pathlib.Path(a.config) if a.config else None,
        a.write,
        pathlib.Path(a.raw) if a.raw else None,
        a.step_m,
    )


def _main_wiki(spec, a):
    w = spec.get("wiki", {})
    wiki.fetch_extracts(a.out, a.lang or w.get("lang", "en"), a.items,
                        layout=a.layout or w.get("layout", "prefixed"))


def _main_wiki_grep(spec, a):
    for line in wikipedia.grep_texts(a.out, a.part, a.regex, a.max):
        print(line)


def _main_wikitext(spec, a):
    path, n = wiki.fetch_wikitext(a.title, a.lang or spec.get("wiki", {}).get("lang", "hu"), a.out)
    print(path, n)


def _main_web_text(spec, a):
    wiki.fetch_web_text(a.out, a.pairs)


def _main_osm(spec, a):
    o = spec["osm"]
    raw = pathlib.Path(a.raw)
    raw.mkdir(parents=True, exist_ok=True)
    name = a.name or o["area_name"]
    if a.step == "boundary":
        info = osm.boundary(raw, name, o.get("admin_level", 8))
        print(json.dumps({k: v for k, v in info.items() if k != "tags"}, ensure_ascii=False))
    elif a.step == "buildings":
        print("letöltve", osm.buildings(raw), "épület")
    else:
        print("letöltve", osm.water(raw), "vízobjektum")


def _main_osm_places(spec, a):
    osm.places(spec, a.json, a.from_json, a.csv, area=a.area)


def _main_osm_features(spec, a):
    for line in osm.features(spec, a.out, a.filter):
        print(line)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--city", required=True, help="város (cities/<város>/research/spec.json)")
    sub = ap.add_subparsers(dest="command", required=True)

    def cmd(name, fn, check=None):
        p = sub.add_parser(name)
        p.set_defaults(fn=fn, check=check, parser=p)
        return p

    p = cmd("maps-catalog", _main_maps_catalog, _check_maps_catalog)
    p.add_argument("out", type=pathlib.Path)
    p.add_argument("--no-records", action="store_true")

    p = cmd("maps-download", _main_maps_download, _check_maps_download)
    p.add_argument("out", nargs="?", type=pathlib.Path)
    p.add_argument("--only", default="")
    p.add_argument("--catalog")
    p.add_argument("--meta")
    p.add_argument("--dest")
    p.add_argument("--ids", nargs="+")
    p.add_argument("--max-px", type=int, default=3000)
    p.add_argument("--region")

    p = cmd("gazetteer", _main_gazetteer, _check_gazetteer)
    p.add_argument("out_pos", nargs="?")
    p.add_argument("--out")
    p.add_argument("--gap", type=float, default=None)
    p.add_argument("--bbox")

    for name in ("maps-build", "landmarks"):  # a városi adapter saját argumentumokkal; lásd main()
        p = cmd(name, lambda spec, a, n=name: _adapter(spec, n, a.rest), _check_adapter)
        p.add_argument("rest", nargs=argparse.REMAINDER)

    p = cmd("rail", _main_rail, _check_rail)
    p.add_argument("--input", required=True, help="vonal-CSV (osm_ref) vagy településlista (table)")
    p.add_argument("--config")
    p.add_argument("--raw")
    p.add_argument("--step-m", type=float, default=None)
    p.add_argument("--write", action="store_true")

    p = cmd("wiki", _main_wiki, _check_wiki)
    p.add_argument("out")
    p.add_argument("items", nargs="+")
    p.add_argument("--lang")
    p.add_argument("--layout", choices=["prefixed", "coords_json"])

    p = cmd("wiki-grep", _main_wiki_grep)
    p.add_argument("out")
    p.add_argument("part")
    p.add_argument("regex")
    p.add_argument("max", nargs="?", type=int, default=8)

    p = cmd("wikitext", _main_wikitext)
    p.add_argument("title")
    p.add_argument("--lang")
    p.add_argument("--out", default=".")

    p = cmd("web-text", _main_web_text)
    p.add_argument("out")
    p.add_argument("pairs", nargs="+", help="név=URL")

    p = cmd("osm", _main_osm, _check_osm)
    p.add_argument("step", choices=["boundary", "buildings", "water"])
    p.add_argument("--raw", required=True)
    p.add_argument("--name")

    p = cmd("osm-places", _main_osm_places, _check_osm_places)
    p.add_argument("--area")
    p.add_argument("--json")
    p.add_argument("--from-json")
    p.add_argument("--csv")

    p = cmd("osm-features", _main_osm_features, _check_osm_features)
    p.add_argument("--out")
    p.add_argument("--filter", default="")
    return ap


ADAPTER_COMMANDS = ("maps-catalog", "maps-build", "landmarks")


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--city")
    known, rest = pre.parse_known_args(argv)
    command = next((t for t in rest if not t.startswith("-")), None)
    if known.city and command in ADAPTER_COMMANDS:
        spec = specmod.load(known.city)
        if command in spec.get("adapters", {}):
            rest.remove(command)  # a városi adapter a maga argumentumait kapja
            return _adapter(spec, command, rest)
    a = build_parser().parse_args(argv)
    spec = specmod.load(a.city)
    if a.check:
        a.check(spec, a, a.parser.error)
    a.fn(spec, a)
    return 0
