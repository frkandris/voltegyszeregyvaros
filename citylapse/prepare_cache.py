"""A prepare_scene lépéseinek tartalom szerint kulcsolt lemezcache-e (#450).

Egy lépés egy tiszta függvény: a kulcsa a *teljes* bemenetének tartalmi kivonata (a deklarált
fájlbemenetek bájtjai, a konfig érintett része JSON-ként – a szótárak sorrendjével, mert a kimenet
is megőrzi –, az előző lépés kulcsa), a lépés algoritmusverziója (`STEP_VERSIONS`), a csomag
forráskódjának kivonata (`code_digest`: bármely citylapse/**/*.py vagy a prepare_scene.py változása
minden lépést érvénytelenít) és a Python-verzió. A lépés csak azt kapja, amit a kulcsa lefed – így a
cache-sel és nélküle futó prepare kimenete azonos.

Fájlbemenet csak deklarálva (Key.file / Key.glob, az olvasóval közös feloldó függvénnyel) kerülhet
egy lépésbe; ez az elsődleges biztosíték. A deklarált bemenet pillanatképe (tartalom, linklánc,
valódi útvonal, könyvtárlista) közzététel előtt újra felvevődik, a láncolt lépéseké is; ha eltér,
az eredmény nem kerül a cache-be. Biztonsági hálóként a számolás alatt megnyitott fájlokat is
figyeli (sys.addaudithook: open, os.open, mmap, alfolyamat-argumentumok): a nem deklarált olvasás
sem kerül a cache-be, és a prepare figyelmeztet (Codex #450 P1, P2). A háló nem teljes: a natív
kód belső megnyitásait és a könyvtárlistázást nem látja.

Tárolás: `<cache>/prepare/<lépés>-<kulcs>.pkl` – egy JSON-fejlécsor (formátum, lépés, verzió,
kulcs, a törzs blake2b-kivonata) és a pickle-törzs. Ha bármi nem egyezik, vagy a fájl csonka,
sérült, olvashatatlan, a lépés újraszámolódik, és a fájl atomikusan újraíródik (ideiglenes fájl +
os.replace). Egy lépés-kulcs párt egyszerre egy folyamat számol (fcntl-zár a kulcson, mint a
seat_cache.merge_save-ben): a második a zár után már a kész fájlt olvassa. Lépésenként a
legutóbbi KEEP_PER_STEP bejegyzés marad; a lockfájlok nem törlődnek.

Kikapcsolás: CITYLAPSE_PREPARE_CACHE=0 vagy `prepare_scene.py --no-cache`. Hely:
CITYLAPSE_CACHE_DIR, alapból <projekt>/.cache/citylapse (a seat_cache-sel közös gyökér).
"""

import hashlib
import json
import os
import pickle
import sys
import tempfile
import time
from collections.abc import Callable, Iterable
from contextlib import contextmanager
from dataclasses import asdict, dataclass, is_dataclass
from functools import cache
from pathlib import Path
from typing import TypeVar

from .seat_cache import _locked
from .seat_cache import cache_dir as seat_cache_dir

FORMAT = "citylapse-prepare-cache"
# lépésenkénti algoritmusverzió: kézzel emelendő, ha egy lépés jelentése a kódváltozás nélkül is
# változik (pl. külső eszköz viselkedése); a kódváltozást a code_digest magától észreveszi
STEP_VERSIONS = {"geometry": 3, "scene": 3, "far": 4, "raster": 3, "loudness": 3}
KEEP_PER_STEP = 6  # ennyi régebbi bejegyzés marad lépésenként (több város, változat)
KEEP_LOUDNESS = 512  # a hangmérés fájlonként egy bejegyzés: egy város összes hangja elférjen
PACKAGE = Path(__file__).resolve().parent
REPO = PACKAGE.parent

T = TypeVar("T")


def disabled_by_env() -> bool:
    return os.environ.get("CITYLAPSE_PREPARE_CACHE", "1").strip().lower() in (
        "0", "false", "no", "off")


def cache_root() -> Path:
    if root := os.environ.get("CITYLAPSE_CACHE_DIR"):
        return Path(root) / "prepare"
    return REPO / ".cache" / "citylapse" / "prepare"


@cache
def code_digest(extra: tuple[Path, ...] = (REPO / "scripts" / "prepare_scene.py",)) -> str:
    """A csomag minden .py forrásának (és a prepare_scene.py-nak) kivonata: a lépések tranzitív
    kódfüggőségét nem listázzuk, minden kódváltozás új kulcs (konzervatív, de mindig helyes)."""
    h = hashlib.blake2b(digest_size=16)
    for path in sorted(PACKAGE.rglob("*.py")) + list(extra):
        h.update(str(path.relative_to(REPO)).encode() + b"\0")
        try:
            h.update(path.read_bytes())
        except OSError:
            h.update(b"<missing>")
        h.update(b"\0")
    return h.hexdigest()


def _json_default(obj):
    if is_dataclass(obj) and not isinstance(obj, type):
        return {"__dataclass__": type(obj).__qualname__, **asdict(obj)}
    if isinstance(obj, (set, frozenset)):
        return sorted(obj, key=repr)
    if isinstance(obj, (bytes, bytearray)):
        return hashlib.blake2b(obj, digest_size=16).hexdigest()
    return repr(obj)


def canonical(obj) -> bytes:
    """Kulcs-JSON a szótárak *beszúrási sorrendjével*: a kimeneti JSON is a konfig sorrendjét
    őrzi, ezért egy átrendezés más kimenet és más kulcs (Codex #450 P2); pontos float-repr (az 1
    és az 1.0 különbözik)."""
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"),
                      default=_json_default).encode()


def file_digest(path: Path) -> bytes | None:
    """A fájl tartalmának kivonata, vagy None, ha nem olvasható (hiányzik)."""
    try:
        h = hashlib.blake2b(digest_size=16)
        with open(path, "rb") as fh:
            while chunk := fh.read(1 << 20):
                h.update(chunk)
        return h.digest()
    except OSError:
        return None


def _real(path) -> str:
    return os.path.realpath(os.fspath(path))


def link_chain(path: str) -> tuple[tuple[str, str], ...]:
    """Az útvonal szimbolikus linkjei (link, cél) sorrendben: a könyvtártagoké a megadott
    útvonalon, majd a fájlé, hopponként (Codex #450 P2: egy átirányított link akkor is változás,
    ha az új cél tartalma ugyanaz)."""
    hops: list[tuple[str, str]] = []
    parts = Path(path).parts
    for i in range(2, len(parts)):  # a könyvtártagok (a gyökér nem link)
        prefix = os.path.join(*parts[:i])
        if os.path.islink(prefix):
            hops.append((prefix, os.readlink(prefix)))
    p = path
    for _ in range(40):  # a fájl linkláncának hoppjai (a ciklikus lánc itt véget ér)
        try:
            target = os.readlink(p)
        except OSError:  # nem link, vagy nincs
            break
        hops.append((p, target))
        p = os.path.join(os.path.dirname(p), target)
    return tuple(hops)


@dataclass(frozen=True)
class FileSnap:
    """Egy fájlbemenet pillanatképe: a megadott útvonal, az abszolút alakja, a linklánca, a
    valódi útvonala és a tartalom kivonata (None: nem olvasható). A közzététel előtti
    újraellenőrzés ugyanezt veszi fel újra, és mezőnként veti össze."""

    given: str
    path: str
    links: tuple[tuple[str, str], ...]
    real: str
    digest: bytes | None

    def same(self, other: "FileSnap | None") -> bool:
        """Ugyanaz az állapot (a megadott útvonal írásmódjától függetlenül)."""
        return other is not None and (self.path, self.links, self.real, self.digest) == (
            other.path, other.links, other.real, other.digest)


def _absolute(path: str) -> str:
    """Abszolút útvonal `os.path.abspath` nélkül: a `..`-t nem vonja össze lexikálisan, mert az a
    linkek mentén másik fájlra mutathat."""
    return path if os.path.isabs(path) else os.path.join(os.getcwd(), path)


def _snap(path, keep: bool) -> tuple[FileSnap, bytes | None]:
    given = os.fspath(path)
    # abszolút, de lexikális normalizálás nélkül: a `..` a linkek feloldása UTÁN számít
    # (/work/raw -> /datasets/current/raw esetén a /work/raw/../osm.json a
    # /datasets/current/osm.json; Codex #450 3. review P2)
    p = _absolute(given)
    links, real = link_chain(p), os.path.realpath(p)
    data = None
    try:
        h = hashlib.blake2b(digest_size=16)
        chunks = []
        with open(real, "rb") as fh:  # a valódi útvonalat: a kivonat ehhez a célhoz tartozik
            while chunk := fh.read(1 << 20):
                h.update(chunk)
                if keep:
                    chunks.append(chunk)
        digest: bytes | None = h.digest()
        data = b"".join(chunks) if keep else None
    except OSError:
        digest = None
    return FileSnap(given, p, links, real, digest), data


def snapshot(path) -> FileSnap:
    return _snap(path, keep=False)[0]


def read_snapshot(path) -> tuple[FileSnap, bytes | None]:
    """Egyetlen olvasás: a pillanatkép és pontosan azok a bájtok, amelyekből a kivonat készült
    (Codex #450 P2: a korán betöltött bemenet, pl. a land.json, ezekből parse-olandó)."""
    return _snap(path, keep=True)


class Key:
    """Egy lépés kulcsának összerakása: címkézett részekből, sorrendben. A `file`/`files`/`glob`
    részek a lépés *deklarált* fájlbemenetei: a Store a számolás alatt ezekhez veti a ténylegesen
    megnyitott fájlokat, és közzététel előtt újra felveszi a pillanatképüket (a láncolt lépésekét
    is). A deklaráció az elsődleges biztosíték; a megnyitások figyelése csak biztonsági háló."""

    def __init__(self, step: str, *, code: str | None = None):
        """`code`: a lépés kódjának saját kivonata (pl. a hangmérésé); alapból a code_digest."""
        self.step = step
        self._h = hashlib.blake2b(digest_size=16)
        self.files_read: dict[str, FileSnap] = {}  # abszolút útvonal → pillanatkép
        self.listings: dict[tuple[str, str], tuple[str, ...]] = {}  # (könyvtár, minta) → nevek
        self.chained: list[Key] = []  # a láncolt (előző) lépések kulcsai
        self.tainted: set[str] = set()  # számolás közben a pillanatképtől eltérően olvasott
        self.part("format", f"{FORMAT}|{step}|{STEP_VERSIONS[step]}|{code or code_digest()}|"
                            f"{sys.version_info[0]}.{sys.version_info[1]}".encode())

    def part(self, label: str, data: bytes) -> "Key":
        self._h.update(label.encode() + b"\0" + len(data).to_bytes(8, "big"))
        self._h.update(data)
        return self

    def json(self, label: str, obj) -> "Key":
        return self.part(label, canonical(obj))

    def file(self, label: str, src: "Path | FileSnap | None") -> "Key":
        """Egy deklarált fájlbemenet útvonala és bájtjai (hiányzó fájl: külön jel; None: nincs
        ilyen bemenet). `src` lehet kész pillanatkép is (read_snapshot): ekkor a kulcs pontosan
        azokból a bájtokból készül, amelyeket a hívó parse-olt."""
        if src is None:
            return self.part(label, b"<none>")
        snap = src if isinstance(src, FileSnap) else snapshot(src)
        self.files_read[snap.path] = snap
        self.part(label + ":path", snap.given.encode())
        return self.part(label, b"<missing>" if snap.digest is None else b"file:" + snap.digest)

    def files(self, label: str, paths: Iterable[Path]) -> "Key":
        for p in sorted(paths, key=lambda p: str(p)):
            self.file(label, p)
        return self

    def glob(self, label: str, directory: Path, pattern: str) -> list[Path]:
        """Egy könyvtár mintára illő fájljai deklarált bemenetként, a lista is a pillanatkép
        része (új vagy eltűnt fájl is változás); a lépés ezt a listát használja, nem globol újra."""
        paths = sorted(Path(directory).glob(pattern), key=str)
        self.listings[(_absolute(os.fspath(directory)), pattern)] = tuple(p.name for p in paths)
        self.json(label + ":names", [p.name for p in paths])
        self.files(label, paths)
        return paths

    def reread(self, path: Path) -> bytes:
        """A számolásban: a deklarált fájl bájtjai egyetlen olvasással; ha nem a kulcsolt
        pillanatkép (közben változott), a lépés nem publikál (a kimenet az olvasott bájtokból
        készül, mint cache nélkül)."""
        snap, data = read_snapshot(path)
        if not snap.same(self.files_read.get(snap.path)) or data is None:
            self.tainted.add(snap.path)
            if data is None:
                raise FileNotFoundError(path)
        return data

    def chain(self, label: str, inner: "Key") -> "Key":
        """Egy előző lépés kulcsa: annak fájljai (a pillanatképükkel) ennek a lépésnek is
        deklarált és újraellenőrzött bemenetei."""
        self.chained.append(inner)
        return self.part(label, inner.hexdigest().encode())

    def _all(self) -> list["Key"]:
        out, todo = [], [self]
        while todo:
            k = todo.pop()
            out.append(k)
            todo.extend(k.chained)
        return out

    def declared(self) -> set[str]:
        out: set[str] = set()
        for k in self._all():
            for s in k.files_read.values():
                out |= {s.path, s.real}
        return out

    def changed_files(self) -> list[str]:
        """A kulcsolás óta megváltozott deklarált bemenetek: más tartalom, linklánc vagy valódi
        útvonal, más könyvtárlista, vagy a számolásban eltérően olvasott fájl – a láncolt
        lépéseké is."""
        changed: set[str] = set()
        for k in self._all():
            changed |= k.tainted
            changed |= {p for p, s in k.files_read.items() if not snapshot(p).same(s)}
            for (d, pattern), names in k.listings.items():
                if sorted(p.name for p in Path(d).glob(pattern)) != sorted(names):
                    changed.add(os.path.join(d, pattern))
        return sorted(changed)

    def hexdigest(self) -> str:
        return self._h.hexdigest()


# --- a számolás alatt megnyitott fájlok: biztonsági háló (Codex #450 P1, P2) ----------------------
# Látja: a Python `open`/`io.open`/`os.open` olvasásait (az `r+`/`O_RDWR` is olvasás), az `mmap`-et
# és az alfolyamatok (pl. ffmpeg) argumentumai közt álló létező fájlokat. Nem látja: a natív kód
# (C-kiterjesztés, alfolyamat) által belül megnyitott, argumentumban nem szereplő fájlokat és a
# könyvtárlistázást. Ezért az elsődleges biztosíték az explicit deklaráció (Key.file, Key.glob).

_TRACKERS: list[set[str]] = []
_HOOKED = False


def _reads_existing(mode, flags) -> bool:
    """A megnyitás olvashatja-e a fájl meglévő tartalmát."""
    if isinstance(mode, str):
        return "r" in mode or ("a" in mode and "+" in mode)
    if isinstance(flags, int):
        if flags & os.O_ACCMODE == os.O_WRONLY:
            return False
        return not flags & (os.O_TRUNC | os.O_EXCL)
    return True


def _fd_path(fd: int) -> str | None:
    """Egy nyitott fájlleíró útvonala (macOS: F_GETPATH, Linux: /proc)."""
    try:
        import fcntl
        if hasattr(fcntl, "F_GETPATH"):
            return os.fsdecode(fcntl.fcntl(fd, fcntl.F_GETPATH, bytes(1024)).rstrip(b"\0"))
        return os.readlink(f"/proc/self/fd/{fd}")
    except (OSError, ImportError, ValueError):
        return None


def _note(path) -> None:
    real = _real(os.fsdecode(path))
    for tracker in _TRACKERS:
        tracker.add(real)


def _audit(event: str, args) -> None:
    if not _TRACKERS:
        return
    if event == "open":
        path, mode, flags = (tuple(args) + (None, None, None))[:3]
        if isinstance(path, (str, bytes, os.PathLike)) and _reads_existing(mode, flags):
            _note(path)
    elif event == "mmap.__new__":
        fd = args[0] if args else -1
        if isinstance(fd, int) and fd >= 0 and (path := _fd_path(fd)):
            _note(path)
    elif event == "subprocess.Popen":
        _executable, argv, cwd, _env = (tuple(args) + (None,) * 4)[:4]
        if isinstance(argv, (str, bytes, os.PathLike)):
            argv = [argv]
        base = os.fsdecode(cwd) if cwd is not None else os.getcwd()
        for a in list(argv or [])[1:]:  # a program maga nem bemenet (a kulcsa külön, pl. ffmpeg)
            if isinstance(a, (str, bytes, os.PathLike)):
                p = os.path.join(base, os.fsdecode(a))
                if os.path.isfile(p):
                    _note(p)


@contextmanager
def track_reads():
    """A blokkban olvasásra megnyitott fájlok halmaza (sys.addaudithook, egyszer telepítve)."""
    global _HOOKED
    if not _HOOKED:
        sys.addaudithook(_audit)
        _HOOKED = True
    seen: set[str] = set()
    _TRACKERS.append(seen)
    try:
        yield seen
    finally:
        # azonosság szerint: egymásba ágyazott lépéseknél a halmazok egyenlők lehetnek
        del _TRACKERS[next(i for i, t in enumerate(_TRACKERS) if t is seen)]


_IGNORED_SUFFIXES = (".py", ".pyc", ".so", ".dylib", ".pth", ".lock")


def _ignored_roots() -> tuple[str, ...]:
    """Ezek alatt a megnyitás nem bemenet: a Python és a rendszer, a prepare és a seat_cache
    saját (tartalom szerint kulcsolt) cache-e."""
    roots = [sys.prefix, sys.base_prefix, sys.exec_prefix, str(cache_root()), os.devnull]
    if (seat := seat_cache_dir()) is not None:
        roots.append(str(seat))
    return tuple(_real(r) + os.sep for r in roots if r)


def undeclared_reads(seen: set[str], key: Key) -> list[str]:
    """A megnyitott, de a kulcsban (vagy a láncolt kulcsokban) nem deklarált bemeneti fájlok."""
    ignored, declared = _ignored_roots(), key.declared()
    return sorted(p for p in seen if p not in declared and not p.startswith(ignored)
                  and not p.endswith(_IGNORED_SUFFIXES) and os.path.isfile(p))


class Store:
    """A lépések cache-e egy futásra; `root=None`: kikapcsolva (minden lépés számol; a
    fájlfigyelés ekkor is fut, és jelez). A `log` lépésenként (lépés, állapot, másodperc), a
    `problems` a nem deklarált olvasások és a számolás közben megváltozott bemenetek."""

    def __init__(self, root: Path | None):
        self.root = root
        self.log: list[tuple[str, str, float]] = []
        self.problems: list[str] = []

    @classmethod
    def from_env(cls, *, no_cache: bool = False) -> "Store":
        return cls(None if no_cache or disabled_by_env() else cache_root())

    def path_for(self, step: str, key: str) -> Path:
        assert self.root is not None
        return self.root / f"{step}-{key}.pkl"

    def _compute(self, key: Key, compute: Callable[[], T]) -> tuple[T, bool]:
        """Számolás fájlfigyeléssel: (érték, közzétehető-e)."""
        with track_reads() as seen:
            value = compute()
        ok = True
        if extra := undeclared_reads(seen, key):
            ok = False
            self.problems.append(f"{key.step}: nem deklarált bemeneti fájl: {', '.join(extra)}")
        if changed := key.changed_files():
            ok = False
            self.problems.append(f"{key.step}: a bemenet a számolás közben változott: "
                                 f"{', '.join(changed)}")
        return value, ok

    def get_or_compute(self, key: Key, compute: Callable[[], T]) -> T:
        step, digest = key.step, key.hexdigest()
        t0 = time.perf_counter()
        if self.root is None:
            value, _ = self._compute(key, compute)
            self.log.append((step, "off", time.perf_counter() - t0))
            return value
        path = self.path_for(step, digest)
        found, value = load(path, step, digest)
        if found:
            self.log.append((step, "hit", time.perf_counter() - t0))
            return value
        published = False
        with _locked(path):  # egy kulcsot egy folyamat számol; a többi a kész fájlt olvassa
            found, value = load(path, step, digest)
            if not found:
                value, published = self._compute(key, compute)
                if published:  # a nem deklarált vagy közben változott bemenet nem kerül be
                    save(path, step, digest, value)
        state = "hit" if found else ("miss" if published else "miss, nem mentve")
        self.log.append((step, state, time.perf_counter() - t0))
        if published:
            prune(self.root, step, current=path,
                  keep=KEEP_LOUDNESS if step == "loudness" else KEEP_PER_STEP)
        return value

    def summary(self) -> str:
        return ", ".join(f"{step} {state} {secs:.1f} s" for step, state, secs in self.log)


def load(path: Path, step: str, key: str) -> tuple[bool, object]:
    """(True, érték), vagy (False, None), ha nincs, sérült, más formátumú, verziójú vagy kulcsú."""
    try:
        with open(path, "rb") as fh:
            header = json.loads(fh.readline())
            body = fh.read()
        if not (isinstance(header, dict) and header.get("format") == FORMAT
                and header.get("step") == step and header.get("version") == STEP_VERSIONS[step]
                and header.get("key") == key and header.get("size") == len(body)
                and header.get("digest") == hashlib.blake2b(body, digest_size=16).hexdigest()):
            return False, None
        return True, pickle.loads(body)
    except Exception:  # noqa: BLE001 – bármilyen olvasási vagy unpickle-hiba: újraszámolás
        return False, None


def save(path: Path, step: str, key: str, value) -> None:
    """Atomikus írás; írási hiba csak a cache elvesztése, nem a prepare hibája."""
    try:
        body = pickle.dumps(value, protocol=pickle.HIGHEST_PROTOCOL)
        header = canonical({"format": FORMAT, "step": step, "version": STEP_VERSIONS[step],
                            "key": key, "size": len(body),
                            "digest": hashlib.blake2b(body, digest_size=16).hexdigest()})
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(header + b"\n")
                fh.write(body)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except (OSError, pickle.PicklingError, TypeError, AttributeError):
        pass


def prune(root: Path, step: str, *, keep: int, current: Path) -> None:
    """A lépés legrégebbi bejegyzései (a `keep` legutóbbin túl) törlődnek, mindegyik a saját
    kulcsának zárja alatt. A lockfájlok maradnak (néhány bájt): a törölt lockfájl helyére egy
    másik folyamat új inode-ot hozna létre, és két „kizárólagos” zár futhatna egyszerre ugyanarra
    a kulcsra (Codex #450 P2)."""
    try:
        entries = sorted((p for p in root.glob(f"{step}-*.pkl") if p != current),
                         key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return
    for p in entries[max(keep - 1, 0):]:
        try:
            with _locked(p):
                p.unlink(missing_ok=True)
        except OSError:
            pass


def write_if_changed(path: Path, body: bytes, write: Callable[[Path, bytes], None]) -> bool:
    """Csak a megváltozott kimenet íródik újra (a változatlan fájl mtime-ja is marad)."""
    try:
        if path.stat().st_size == len(body) and path.read_bytes() == body:
            return False
    except OSError:
        pass
    write(path, body)
    return True
