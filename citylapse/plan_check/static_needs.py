"""Az ellenőrzések függőségei a forrásból (#447, Codex-review P3): minden ág uniója.

A `registry.NEEDS` mért része (tools/plan_check_needs.py) csak azt látja, amit az ellenőrzés a
mért városokon tényleg felépített: a korán kilépő ellenőrzés (falu, gát, tábor nélkül) ott
kevesebbet kér, mint egy új városon. Ez a modul a forrásból, futtatás nélkül adja meg, mit
olvashat egy ellenőrzés bármelyik ágon: a `check_all` lambdájából hívott függvények és az általuk
`plan`-nel hívott csomagbeli segédek (tranzitívan) mely tervrészt érik el közvetlenül –
`plan.grid` / `plan.buildings` / `plan_surfaces(…)` → geometry, `plan.track` / „raw_track” →
track (a pálya a geometriára épül). Felülbecslés lehet (holt ág), alulbecslés nem, amíg a terv a
`plan` nevű paraméterben jár; a tests/test_plan_check_context.py elbukik, ha a NEEDS ennél
kevesebbet deklarál. Csak fejlesztői ellenőrzés: a futó plan_check nem importálja.
"""

import ast
import inspect
from functools import cache
from pathlib import Path

_ATTR_PART = {"grid": "geometry", "buildings": "geometry", "track": "track"}
_SOURCES = (*sorted(Path(__file__).parent.glob("*.py")),
            Path(__file__).parent.parent / "shot_checks.py")


@cache
def _defs() -> dict[str, list[ast.FunctionDef]]:
    """Felső szintű függvények név szerint (névütközésnél mind: az unió biztonságos)."""
    out: dict[str, list[ast.FunctionDef]] = {}
    for path in _SOURCES:
        for node in ast.parse(path.read_text()).body:
            if isinstance(node, ast.FunctionDef):
                out.setdefault(node.name, []).append(node)
    return out


def _passes_plan(call: ast.Call) -> bool:
    return any(isinstance(a, ast.Name) and a.id == "plan"
               for a in (*call.args, *(k.value for k in call.keywords)))


def _direct(fn: ast.FunctionDef) -> tuple[set[str], set[str]]:
    """(a függvény törzsében közvetlenül olvasott részek, a `plan`-nel hívott csomagfüggvények)."""
    parts, calls, defs = set(), set(), _defs()
    for n in ast.walk(fn):
        if (isinstance(n, ast.Attribute) and n.attr in _ATTR_PART
                and isinstance(n.value, ast.Name) and n.value.id == "plan"):
            parts.add(_ATTR_PART[n.attr])
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Name):
            if n.func.id == "plan_surfaces":
                parts.add("geometry")
            elif n.func.id in defs and _passes_plan(n):
                calls.add(n.func.id)
        elif isinstance(n, ast.Constant) and n.value == "raw_track":
            parts.add("track")
    return parts, calls


def _reach(name: str, memo: dict, stack: tuple = ()) -> set[str]:
    if name in memo:
        return memo[name]
    if name in stack:
        return set()
    parts: set[str] = set()
    for fn in _defs()[name]:
        got, calls = _direct(fn)
        parts |= got
        for c in calls:
            parts |= _reach(c, memo, (*stack, name))
    memo[name] = parts
    return parts


def static_needs() -> dict[str, frozenset[str]]:
    """Ellenőrzés neve → a forrásból elérhető tervrészek (geometry, track; a track mellé a
    geometry is). A config, a timeline, a raster és az audio a mérésből jön."""
    from .registry import check_all

    defs, memo, out = _defs(), {}, {}
    for node in ast.walk(ast.parse(inspect.getsource(check_all))):
        if not isinstance(node, ast.Dict):
            continue
        for k, v in zip(node.keys, node.values, strict=True):
            if not (isinstance(k, ast.Constant) and isinstance(v, ast.Lambda)):
                continue
            parts: set[str] = set()
            for c in ast.walk(v.body):
                if isinstance(c, ast.Call) and isinstance(c.func, ast.Name) and c.func.id in defs:
                    parts |= _reach(c.func.id, memo)
            if "track" in parts:
                parts.add("geometry")
            out[k.value] = frozenset(parts)
    return out
