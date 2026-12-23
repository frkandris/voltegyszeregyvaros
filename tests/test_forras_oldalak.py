import importlib.util
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location(
    "forras_oldalak", ROOT / "tools" / "forras_oldalak.py"
)
fo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fo)


@pytest.mark.parametrize("slug", sorted(fo.cities()))
def test_page_is_current_and_links_resolve(slug):
    page = fo.render(slug, fo.cities()[slug], json.loads(fo.CACHE.read_text()))
    assert (fo.DIR / slug / "index.html").read_text() == page, (
        "futtasd: uv run python tools/forras_oldalak.py"
    )
    ids = re.findall(r'\bid="([^"]+)"', page)
    assert len(ids) == len(set(ids))
    assert set(re.findall(r'href="#([^"]+)"', page)) <= set(ids)


def test_every_film_with_source_link_has_a_page():
    for f in json.loads((fo.SITE / "filmek.json").read_text())["filmek"]:
        if f.get("reszletek"):
            assert (fo.SITE / f["reszletek"] / "index.html").exists()


def test_claim_without_source_is_rejected():
    d = {"varos": "X", "szovegek": {}, "allitasok": [{"hu": "a", "forras": []}]}
    with pytest.raises(SystemExit):
        fo.number_sources(d)


@pytest.mark.parametrize("field", ["keszito", "ai_hu", "ai_en"])
def test_page_without_maker_or_ai_is_rejected(field):
    d = {**fo.cities()["szentendre"], field: ""}
    with pytest.raises(SystemExit, match=field):
        fo.render("szentendre", d, json.loads(fo.CACHE.read_text()))
