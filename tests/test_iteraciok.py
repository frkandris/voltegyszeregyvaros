import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "iteraciok", Path(__file__).resolve().parent.parent / "tools" / "iteraciok.py"
)
iteraciok = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(iteraciok)


def test_iteracionezo_listazza_a_valtozatokat(tmp_path):
    for v in ("v01", "v02", "v10"):
        d = tmp_path / "out" / "proba" / v
        d.mkdir(parents=True)
        (d / "index.html").write_text("x")
    (tmp_path / "out" / "proba" / "v10" / "film.mp4").write_bytes(b"")
    (tmp_path / "out" / "proba" / "v02" / "notes.md").write_text("A templom <kész>.")
    rev = tmp_path / "cities" / "proba" / "reviews"
    rev.mkdir(parents=True)
    (rev / "feedback.md").write_text("Maradjunk tovább a templomnál.")

    oldal = iteraciok.epit("proba", root=tmp_path).read_text(encoding="utf-8")

    assert oldal.index("id='v10'") < oldal.index("id='v02'") < oldal.index("id='v01'")
    assert "v10/film.mp4" in oldal
    assert "A templom &lt;kész&gt;." in oldal
    assert "Maradjunk tovább a templomnál." in oldal
