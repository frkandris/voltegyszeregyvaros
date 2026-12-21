"""A terepre ültetés (terrain.seat_buildings) verziózott lemezcache-e (#446).

Csak stdlib: a Blender-építés (blender/build_scene.py) is ezt használja.

Egy fájl egy (nagyított terep, vízszint, nagyítás, algoritmusverzió) kulcshoz tartozik; benne
házanként a lábnyom és az *eredeti* talpmagasság kivonata → a két *származtatott* szám (az ültetett
talp és a lejtő esése). A ház többi mezője (magasság, lábazat) mindig a bemenetből számolódik,
így az eredeti és a származtatott érték nem keveredhet, és semmi nem nagyít kétszer.

Érvénytelenítés: a fájlnévben és a fájlban is a teljes kulcs; ha bármi nem egyezik, a fájl
sérült vagy nem olvasható, a hívó mindent újraszámol és újraírja (`load` → None).
Kikapcsolás: CITYLAPSE_SEAT_CACHE=0. Hely: CITYLAPSE_CACHE_DIR, alapból <projekt>/.cache/citylapse.
"""

import gzip
import hashlib
import inspect
import json
import math
import os
import tempfile
import zlib
from array import array
from contextlib import contextmanager
from pathlib import Path

# a terepre ültetés algoritmusának verziója: kézzel emelendő, ha a számítás jelentése változik
# (a forrás kivonata – source_digest – a kódváltozást magától is észreveszi)
SEAT_CACHE_VERSION = 1
FORMAT = "citylapse-seat-cache"


def cache_dir() -> Path | None:
    """A cache könyvtára, vagy None, ha ki van kapcsolva (CITYLAPSE_SEAT_CACHE=0)."""
    if os.environ.get("CITYLAPSE_SEAT_CACHE", "1").strip().lower() in ("0", "false", "no", "off"):
        return None
    if root := os.environ.get("CITYLAPSE_CACHE_DIR"):
        return Path(root)
    return Path(__file__).resolve().parent.parent / ".cache" / "citylapse"


def source_digest(*objs) -> str:
    """Az ültetést számoló függvények forrásának kivonata: kódváltozásnál új kulcs. Ha a forrás
    nem olvasható (pl. csak .pyc), a nevük – ekkor a SEAT_CACHE_VERSION véd."""
    h = hashlib.blake2b(digest_size=8)
    for obj in objs:
        try:
            h.update(inspect.getsource(obj).encode())
        except (OSError, TypeError):
            h.update(getattr(obj, "__qualname__", repr(obj)).encode())
    return h.hexdigest()


def grid_key(grid, water: float, factor: float, *, step: float, algo: str) -> str:
    """A cache kulcsa: a (nagyított) terep minden pontja és fejléce, a vízszint, a nagyítás, a
    mintavételi lépés és az algoritmusverzió."""
    h = hashlib.blake2b(digest_size=16)
    h.update(f"{FORMAT}|{SEAT_CACHE_VERSION}|{algo}|{grid.x0!r}|{grid.y0!r}|{grid.step!r}|"
             f"{grid.nx}|{grid.ny}|{water!r}|{factor!r}|{step!r}|".encode())
    h.update(array("d", grid.z).tobytes())
    return h.hexdigest()


def building_key(b: dict) -> str:
    """A ház ültetésének bemenete: a lábnyom és az eredeti talpmagasság (repr: az egész és a
    tört szám külön kulcs, mert a kimenet típusa is más lehet)."""
    return hashlib.blake2b(f"{b['footprint']!r}|{b['base_z']!r}".encode(),
                           digest_size=12).hexdigest()


def path_for(root: Path, key: str) -> Path:
    return root / f"seat-{key}.json.gz"


def load(path: Path, key: str) -> dict[str, tuple[float, float]] | None:
    """A cache bejegyzései, vagy None, ha nincs, sérült vagy más kulcsú (→ teljes újraszámolás)."""
    try:
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            doc = json.load(fh)
        if not (isinstance(doc, dict) and doc.get("format") == FORMAT
                and doc.get("version") == SEAT_CACHE_VERSION and doc.get("key") == key
                and isinstance(entries := doc.get("entries"), dict)):
            return None
        out = {}
        for k, v in entries.items():
            if not (isinstance(v, list) and len(v) == 2
                    and all(isinstance(x, (int, float)) and not isinstance(x, bool)
                            and math.isfinite(x) for x in v)):
                return None
            out[k] = (v[0], v[1])
        return out
    except (OSError, EOFError, ValueError, UnicodeDecodeError, gzip.BadGzipFile, zlib.error):
        # zlib.error: ép gzip-fejléc mögött sérült DEFLATE-törzs (Codex #446 review P2)
        return None


@contextmanager
def _locked(path: Path):
    """Kulcsonkénti folyamatközi zár egy mellékes lockfájlon (fcntl.flock: macOS, Linux, a
    Blender Pythonja is). Ha a zár nem érhető el (nincs fcntl, írhatatlan könyvtár), zár nélkül
    fut: a legrosszabb eset egy elveszett bővítés, vagyis újraszámolás, nem hibás adat."""
    try:
        import fcntl
    except ImportError:  # pragma: no cover – Windows
        yield
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(path.with_name(path.name + ".lock"), "a+b")  # noqa: SIM115
    except OSError:
        yield
        return
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        finally:
            fh.close()


def merge_save(path: Path, key: str, new: dict[str, tuple[float, float]]) -> None:
    """Az új bejegyzések hozzáfésülése a fájlhoz: a kulcs zárja alatt újraolvas, összefésül,
    és csak utána ír – a párhuzamos bővítések nem írják felül egymást (Codex #446 review P3).
    A sérült vagy más kulcsú fájl helyett csak az új bejegyzések maradnak."""
    with _locked(path):
        entries = load(path, key) or {}
        entries.update(new)
        save(path, key, entries)


def save(path: Path, key: str, entries: dict[str, tuple[float, float]]) -> None:
    """Atomikus írás (ideiglenes fájl + csere); írási hiba csak a cache elvesztése. Bővítéshez a
    `merge_save` (zárral) való."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb",
                                                           compresslevel=5, mtime=0) as fh:
                fh.write(json.dumps({"format": FORMAT, "version": SEAT_CACHE_VERSION,
                                     "key": key, "entries": {k: list(v) for k, v in
                                                             entries.items()}},
                                    separators=(",", ":")).encode())
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except OSError:
        pass
