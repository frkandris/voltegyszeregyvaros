"""Letöltés: OSM-épületek (Overpass API) és Terrarium-domborzatcsempék, gyorsítótárral.

A hálózati hívás (`get`) befecskendezhető, így a viselkedés hálózat nélkül tesztelhető.
"""

import http.client
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from collections.abc import Callable
from dataclasses import asdict, replace
from pathlib import Path

from .fileio import write_atomic
from .photos import PhotoInfo, commons_api_url, parse_commons
from .png import PNG_SIGNATURE
from .scene import tiles_for_bbox

OVERPASS_URL = "https://overpass-api.de/api/interpreter"
TILE_URL = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"
OVERPASS_MIRROR = "https://overpass.kumi.systems/api/interpreter"
USER_AGENT = "voltegyszeregyvaros/0.1 (+https://github.com/frkandris/voltegyszeregyvaros)"

Getter = Callable[..., bytes]


class FetchError(RuntimeError):
    pass


class StaleQueryError(FetchError):
    """Szfv k16 (#558): a meglévő nyers Overpass-fájl más lekérdezéssel (pl. bbox, terepmargó)
    készült. A k14-es próbarender emiatt csendben újratöltötte a land.json-t (az új OSM-mel két
    teszt bukott, és a jelenet megváltozott): a frissítés csak kifejezett kapcsolóval megy."""


def _retryable(exc: BaseException) -> bool:
    if isinstance(exc, urllib.error.HTTPError):  # OSError-alosztály, ezért előbb nézzük
        return exc.code >= 500 or exc.code == 429
    return isinstance(exc, OSError | http.client.HTTPException)


def http_get(url: str, data: bytes | None = None, *, retries: int = 3,
             opener=urllib.request.urlopen, sleep=time.sleep) -> bytes:
    """GET (vagy POST, ha van `data`) újrapróbálással az átmeneti hibákra
    (hálózat, csonka válasz, 5xx, 429); a 4xx azonnal hibát dob."""
    req = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT})
    for attempt in range(1, retries + 1):
        try:
            with opener(req, timeout=120) as resp:
                return resp.read()
        except Exception as exc:
            if attempt == retries or not _retryable(exc):
                raise
            print(f"  hiba ({exc!r}), újrapróbálom…", file=sys.stderr)
            sleep(5 * attempt)
    raise AssertionError("unreachable")


def overpass_query(bbox: dict) -> str:
    b = f"{bbox['south']},{bbox['west']},{bbox['north']},{bbox['east']}"
    return (f'[out:json][timeout:180];(way["building"]({b});'
            f'relation["building"]["type"="multipolygon"]({b}););out geom;')


def _parse_overpass(body: bytes) -> dict:
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise FetchError(f"az Overpass-válasz nem JSON: {body[:120]!r}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("elements"), list):
        raise FetchError("az Overpass-válaszból hiányzik az elements lista")
    # Limit vagy időtúllépés esetén HTTP 200 jön, csonka listával és `remark` mezővel.
    if "remark" in data:
        raise FetchError(f"az Overpass-válasz hiányos (remark: {data['remark']})")
    return data


def land_query(bbox: dict) -> str:
    """Felszínborítás és utak (Latos: mezők, erdők, úthálózat)."""
    b = f"{bbox['south']},{bbox['west']},{bbox['north']},{bbox['east']}"
    return ("[out:json][timeout:180];("
            f'way["landuse"]({b});relation["landuse"]({b});'
            f'way["natural"~"^(wood|scrub|grassland|heath)$"]({b});'
            f'relation["natural"="wood"]({b});way["leisure"~"^(park|garden)$"]({b});'
            f'way["highway"~"^(motorway|trunk|primary|secondary|tertiary|unclassified|'
            f'residential|living_street|service|track)(_link)?$"]({b});'
            f'way["railway"~"^(rail|light_rail)$"]({b});'
            f'way["natural"="water"]({b});relation["natural"="water"]({b});'
            f'way["waterway"="riverbank"]({b});relation["waterway"="riverbank"]({b});'
            f'way["waterway"~"^(stream|river|canal)$"]({b});'
            f'way["place"="square"]({b});way["amenity"="marketplace"]({b});'
            f'way["area:highway"]({b});way["highway"="pedestrian"]["area"="yes"]({b}););'
            'out geom;')


def fetch_osm(bbox: dict, dest: Path, *, get: Getter = http_get,
              force: bool = False, refresh: bool = False) -> int | None:
    """Letölti az épületeket (lásd `fetch_overpass`)."""
    return fetch_overpass(overpass_query(bbox), dest, get=get, force=force, refresh=refresh)


def fetch_land(bbox: dict, dest: Path, *, get: Getter = http_get,
               force: bool = False, refresh: bool = False) -> int | None:
    """Letölti a felszínborítást és az utakat (lásd `fetch_overpass`)."""
    return fetch_overpass(land_query(bbox), dest, get=get, force=force, refresh=refresh)


def fetch_overpass(query: str, dest: Path, *, get: Getter = http_get,
                   force: bool = False, refresh: bool = False) -> int | None:
    """Overpass-lekérdezés gyorsítótárral: a lekérdezést `<dest>.query` fájlban tárolja.
    Hiányzó fájlt letölt; a meglévőt csak `force`-szal (mindig) vagy `refresh`-sel (ha a
    lekérdezés eltér, pl. megváltozott a bbox) tölti újra – különben eltérő vagy hiányzó
    lekérdezésnél StaleQueryError (#558: a render ne frissítse csendben a nyersadatot).
    Visszaad: elemszám, vagy None (gyorsítótár). Hibás válasznál a korábbi, jó fájl megmarad."""
    sidecar = dest.with_name(dest.name + ".query")
    if dest.exists() and not force:
        same = sidecar.exists() and sidecar.read_text() == query
        if same:
            return None
        if not refresh:
            raise StaleQueryError(
                f"{dest}: a meglévő nyersadat más lekérdezéssel készült (pl. bbox vagy "
                "terrain.margin_m változott); nem töltöm újra csendben – ha frissíteni kell, "
                "futtasd tudatosan: scripts/fetch_data.py <konfig> --refresh (utána "
                "prepare_scene, és a nyersadatból generált konfigrészek, pl. rail_lines, "
                "ellenőrzése)")
    payload = urllib.parse.urlencode({"data": query}).encode()
    try:
        body = get(OVERPASS_URL, payload)
    except (OSError, http.client.HTTPException) as exc:
        if not _retryable(exc):
            raise
        print("Az első Overpass-kiszolgáló nem válaszolt. Másik kiszolgálót próbálok.",
              file=sys.stderr)
        body = get(OVERPASS_MIRROR, payload)
    n = len(_parse_overpass(body)["elements"])
    write_atomic(dest, body)
    write_atomic(sidecar, query.encode())
    return n


PHOTO_WIDTH = 1024  # a letöltött fotó szélessége (a kártya ~1/3 képszélességű)
JPEG_SIGNATURE = b"\xff\xd8\xff"


def photo_slug(title: str) -> str:
    """Fájlnévnek biztonságos, stabil név a Commons-címből."""
    name = title.removeprefix("File:").rsplit(".", 1)[0]
    stem = re.sub(r"[^0-9A-Za-z]+", "_", name).strip("_")[:60]
    return f"{stem}_{zlib.crc32(title.encode()):08x}"


def _photo_ext(mime: str) -> str:
    return ".png" if mime == "image/png" else ".jpg"


def fetch_commons_photo(title: str, dest_dir: Path, *, get: Getter = http_get,
                        force: bool = False) -> tuple[Path, PhotoInfo]:
    """Egy Commons-fájl méretezett képe és adatai (szerző, licenc) a `dest_dir`-be,
    gyorsítótárral: <slug>.jpg és <slug>.json."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    slug = photo_slug(title)
    meta = dest_dir / f"{slug}.json"
    if meta.exists() and not force:
        info = PhotoInfo(**json.loads(meta.read_text()))
        image = dest_dir / f"{slug}{_photo_ext(info.mime)}"
        if image.exists() and info.title and info.license_url:  # régi gyorsítótár: újra
            return image, info
    info = parse_commons(get(commons_api_url(title, width=PHOTO_WIDTH)))
    body = get(info.url)
    kind = ("image/jpeg" if body.startswith(JPEG_SIGNATURE)
            else "image/png" if body.startswith(PNG_SIGNATURE) else None)
    if kind is None:
        raise FetchError(f"a {title} se nem JPEG, se nem PNG: {body[:40]!r}")
    info = replace(info, mime=kind)
    image = dest_dir / f"{slug}{_photo_ext(kind)}"
    write_atomic(image, body)
    write_atomic(meta, json.dumps(asdict(info), ensure_ascii=False).encode())
    return image, info


def fetch_file(url: str, dest: Path, *, get: Getter = http_get, force: bool = False) -> Path:
    """Egy fájl letöltése gyorsítótárral (pl. a hangsáv zenéi és hangeffektjei)."""
    if dest.exists() and not force:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    body = get(url)
    if not body:
        raise FetchError(f"üres válasz: {url}")
    write_atomic(dest, body)
    return dest


def fetch_tiles(bbox: dict, zoom: int, dest_dir: Path, *, get: Getter = http_get,
                force: bool = False) -> int:
    """Letölti a hiányzó csempéket; visszaadja, hányat töltött le."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    fetched = 0
    for x, y in sorted(tiles_for_bbox(zoom=zoom, **bbox)):
        path = dest_dir / f"{zoom}_{x}_{y}.png"
        if path.exists() and not force:
            continue
        body = get(TILE_URL.format(z=zoom, x=x, y=y))
        if not body.startswith(PNG_SIGNATURE):
            raise FetchError(f"a {zoom}/{x}/{y} csempe nem PNG: {body[:60]!r}")
        write_atomic(path, body)
        fetched += 1
    return fetched
