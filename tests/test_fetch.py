import http.client
import io
import json
import urllib.error

import pytest

from citylapse.fetch import FetchError, fetch_osm, fetch_tiles, http_get

BBOX = {"south": 47.655, "west": 19.058, "north": 47.656, "east": 19.059}
PNG = b"\x89PNG\r\n\x1a\n" + b"rest"


def _osm(elements=1, **extra):
    return json.dumps({"elements": [{"type": "way", "id": i} for i in range(elements)],
                       **extra}).encode()


def test_fetch_osm_writes_and_caches(tmp_path):
    calls = []
    dest = tmp_path / "osm.json"

    def get(url, data=None):
        calls.append(url)
        return _osm(3)

    assert fetch_osm(BBOX, dest, get=get) == 3
    assert fetch_osm(BBOX, dest, get=get) is None  # gyorsítótárból
    assert len(calls) == 1


def test_fetch_osm_refetches_changed_query_only_with_refresh(tmp_path):
    """#558 (Szfv k16: a k14-es próbarender render.sh-ja csendben újratöltötte a land.json-t, mert
    a terepmargó nőtt): eltérő lekérdezésnél a meglévő fájl marad és hiba jön; frissítés csak
    `refresh`-sel (fetch_data.py --refresh)."""
    from citylapse.fetch import StaleQueryError

    dest = tmp_path / "osm.json"
    fetch_osm(BBOX, dest, get=lambda u, d=None: _osm(1))
    calls = []

    def get(url, data=None):
        calls.append(url)
        return _osm(5)

    with pytest.raises(StaleQueryError, match="--refresh"):
        fetch_osm({**BBOX, "east": 19.06}, dest, get=get)
    assert calls == [] and len(json.loads(dest.read_bytes())["elements"]) == 1
    # a lekérdezés nélküli (régi) fájl sem frissül csendben
    dest.with_name("osm.json.query").unlink()
    with pytest.raises(StaleQueryError):
        fetch_osm(BBOX, dest, get=get)
    assert calls == []
    assert fetch_osm({**BBOX, "east": 19.06}, dest, get=get, refresh=True) == 5
    assert fetch_osm({**BBOX, "east": 19.06}, dest, get=get) is None


def test_fetch_data_script_has_no_silent_refresh():
    """#558: a fetch_data.py a meglévő OSM-fájlt csak a --refresh kapcsolóval frissíti (a render.sh
    kapcsoló nélkül hívja)."""
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    script = (root / "scripts" / "fetch_data.py").read_text()
    assert "refresh=args.refresh" in script and '"--refresh"' in script
    render = (root / "scripts" / "render.sh").read_text()
    assert "fetch_data.py \"$config\"\n" in render and "--refresh\"" not in render


def test_fetch_osm_rejects_remark_and_keeps_previous_cache(tmp_path):
    dest = tmp_path / "osm.json"
    fetch_osm(BBOX, dest, get=lambda u, d=None: _osm(2))
    bad = _osm(1, remark="runtime error: Query timed out")
    with pytest.raises(FetchError, match="remark"):
        fetch_osm(BBOX, dest, get=lambda u, d=None: bad, force=True)
    assert len(json.loads(dest.read_bytes())["elements"]) == 2


def test_fetch_osm_rejects_non_json(tmp_path):
    with pytest.raises(FetchError):
        fetch_osm(BBOX, tmp_path / "osm.json", get=lambda u, d=None: b"<html>")


def test_fetch_tiles_rejects_non_png(tmp_path):
    with pytest.raises(FetchError, match="PNG"):
        fetch_tiles(BBOX, 15, tmp_path, get=lambda u, d=None: b"<html>error</html>")
    assert list(tmp_path.glob("*.png")) == []


def test_fetch_tiles_skips_existing(tmp_path):
    calls = []

    def get(url, data=None):
        calls.append(url)
        return PNG

    n = fetch_tiles(BBOX, 15, tmp_path, get=get)
    assert n == len(calls) > 0
    assert fetch_tiles(BBOX, 15, tmp_path, get=get) == 0


class _FakeOpener:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    def __call__(self, req, timeout):
        self.calls += 1
        out = self.outcomes.pop(0)
        if isinstance(out, BaseException):
            raise out
        return io.BytesIO(out)


def _http_error(code):
    return urllib.error.HTTPError("u", code, "x", {}, None)


def test_http_get_retries_transient_errors():
    opener = _FakeOpener([http.client.IncompleteRead(b""), _http_error(503), b"ok"])
    assert http_get("http://x", opener=opener, sleep=lambda s: None) == b"ok"
    assert opener.calls == 3


def test_http_get_does_not_retry_client_errors():
    opener = _FakeOpener([_http_error(400), b"ok"])
    with pytest.raises(urllib.error.HTTPError):
        http_get("http://x", opener=opener, sleep=lambda s: None)
    assert opener.calls == 1


def test_fetch_land_uses_own_query_and_cache(tmp_path):
    from citylapse.fetch import fetch_land, land_query

    seen = []

    def get(url, data=None):
        seen.append(data)
        return _osm(4)

    dest = tmp_path / "land.json"
    assert fetch_land(BBOX, dest, get=get) == 4
    assert fetch_land(BBOX, dest, get=get) is None
    assert b"landuse" in seen[0] and b"highway" in seen[0]
    assert "landuse" in land_query(BBOX)


def test_fetch_commons_photo_downloads_image_and_metadata_once(tmp_path):
    import json

    from citylapse.fetch import fetch_commons_photo

    api = json.dumps({"query": {"pages": {"1": {"title": "File:A b.jpg", "imageinfo": [{
        "thumburl": "https://upload.wikimedia.org/a.jpg", "mime": "image/jpeg",
        "descriptionurl": "https://commons.wikimedia.org/wiki/File:A.jpg",
        "extmetadata": {"Artist": {"value": "X"}, "LicenseShortName": {"value": "CC0"},
                        "LicenseUrl": {"value": "https://cc0"}}}]}}}})
    calls = []

    def get(url, data=None):
        calls.append(url)
        return api.encode() if "api.php" in url else b"\xff\xd8\xffJPEG"
    image, info = fetch_commons_photo("File:A b.jpg", tmp_path, get=get)
    assert image.read_bytes().startswith(b"\xff\xd8") and info.artist == "X"
    assert image.parent == tmp_path and image.suffix == ".jpg"
    again, _ = fetch_commons_photo("File:A b.jpg", tmp_path, get=get)
    assert again == image and len(calls) == 2  # gyorsítótárból


def test_fetch_file_downloads_once(tmp_path):
    from citylapse.fetch import fetch_file

    calls = []

    def get(url, data=None):
        calls.append(url)
        return b"OggS..."
    path = fetch_file("https://x/a.ogg", tmp_path / "a.ogg", get=get)
    fetch_file("https://x/a.ogg", tmp_path / "a.ogg", get=get)
    assert path.read_bytes() == b"OggS..." and len(calls) == 1


def test_mirror_after_gateway_failure(tmp_path):
    from citylapse.fetch import OVERPASS_MIRROR, OVERPASS_URL

    urls = []

    def get(url, data):
        urls.append(url)
        if url == OVERPASS_URL:
            raise urllib.error.HTTPError(url, 502, "Bad Gateway", {}, None)
        return _osm(2)

    assert fetch_osm(BBOX, tmp_path / "osm.json", get=get) == 2
    assert urls == [OVERPASS_URL, OVERPASS_MIRROR]
