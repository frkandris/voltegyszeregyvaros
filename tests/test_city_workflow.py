import json
import subprocess
from pathlib import Path

import pytest

from citylapse import research_gate
from citylapse.config import load_config
from scripts.new_city import TABLES, create
from tools.research import spec


def test_city_from_scratch(tmp_path, monkeypatch):
    monkeypatch.setattr(spec, "CITIES_DIR", tmp_path)
    args = ("proba", "Próba", [47, 19, 47.05, 19.05], [1800, 2020], 95, tmp_path)
    city = create(*args)
    assert spec.load("proba")["name"] == "Próba"
    assert all((city / f"research/{name}.csv").exists() for name in TABLES)
    assert (city / "story/plan.md").exists()
    assert (city / "reviews/feedback.md").exists()
    cfg = load_config(city / "film.json")
    assert cfg["name"] == city.name
    assert cfg["timeline"]["captions"] == []
    with pytest.raises(research_gate.ResearchGateError):
        research_gate.require(cfg)
    with pytest.raises(FileExistsError):
        create(*args)
    cfg["research_gate"] = {"approved": "2026-02-28", "by": "szerkesztő"}
    research_gate.require(cfg)


def test_growth_starts_from_the_old_town(tmp_path):
    area = ("Próba", [47, 19, 47.05, 19.05], [1800, 2020], 95, tmp_path)
    cfg = load_config(create("proba", *area, core=[47.02, 19.01]) / "film.json")
    assert cfg["core"] == {"lat": 47.02, "lon": 19.01} != cfg["center"]
    with pytest.raises(ValueError, match="--core"):
        create("masik", *area, core=[48, 19.01])


@pytest.mark.parametrize("slug", ["../x", "raw", "", "Név", "a/b"])
def test_invalid_slug(slug, tmp_path):
    with pytest.raises(ValueError):
        create(slug, "Próba", [47, 19, 47.05, 19.05], [1800, 2020], 95, tmp_path)


def test_reference_and_layout():
    for path in Path("cities").glob("*/film.json"):
        assert load_config(path)["name"] == path.parent.name
        assert spec.load(path.parent.name)["slug"] == path.parent.name
    assert "research_gate" not in json.loads(Path("cities/budapest/film.json").read_text())


@pytest.mark.parametrize("script", ["preview", "render"])
def test_render_stops_before_network_or_blender(script, tmp_path):
    # Az elutasítást egy új, jóváhagyás nélküli várossal próbáljuk.
    city = create("proba", "Próba", [47, 19, 47.01, 19.01], [1880, 2025], 98, tmp_path)
    r = subprocess.run(
        [
            "bash",
            f"scripts/{script}.sh",
            city / "film.json",
            "1900" if script == "preview" else "25",
        ],
        capture_output=True,
        text=True,
    )
    assert r.returncode != 0 and "ResearchGateError" in r.stderr


def test_guide_links():
    import re

    for page in [
        *Path(".").glob("*.md"),
        *Path("docs").rglob("*.md"),
        *Path("cities").rglob("*.md"),
    ]:
        for link in re.findall(r"\]\(([^)]+)\)", page.read_text()):
            if "://" not in link and not link.startswith("mailto:"):
                assert (page.parent / link.split("#")[0]).exists(), (page, link)
