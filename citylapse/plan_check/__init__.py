"""Render előtti ellenőrzés a kész renderelési terven (7. kör, a tulajdonos: „írsz teszteket,
amik ellenőrzik, hogy a render előtt teljesül-e pár dolog … pl. kamera nem ugrik stb.”).

Bemenet a scene.json (a prepare_scene.py kimenete) és a konfiguráció; ebből ugyanaz a
kamerapálya (citylapse.camera_plan), idővonal, vonatmenetrend és hangterv számolódik, mint a
Blenderben és a compose.py-ban – csak render nélkül. Minden ellenőrzés hibaszövegek listáját
adja (üres: rendben); a tests/test_render_plan.py és a tools/plan_check.py ezt futtatja, a
scripts/render.sh pedig render előtt leáll, ha nem üres.

Amit NEM tud: a kész képet (szín, olvashatóság, takarás a házak közt) és a kész hangot
(true peak a kódolás után) – az a tools/check_render.py dolga a kész fájlon.

A csomag felépítése (#447, wiki/decisions/2026-11-18-plancontext-es-plan-check-bontas.md):
- `core`: a terv (Plan, PlanContext, LazyPlan, load_plan), a vetítés, az óra, a szakaszolás, a
  felszín- és képmozgás-gyorsítótár és a családok közös segédjei;
- `frames`: a közös, lustán épülő képkocka-tábla (kamera, nézet, vetítés kockánként);
- ellenőrzéscsaládok: `camera_checks`, `label_checks`, `event_checks`, `growth_checks`,
  `surface_checks`, `release_checks`, `audio_checks`, `spectacle_checks` (robbanás, menetoszlop,
  kiemelt szerkezet), `tempo_checks` (és a vágásos filmé, citylapse.shot_checks);
- `registry`: a `check_all` (a név, a sorrend és a kimenet a régi) és az ellenőrzések deklarált
  függőségei (NEEDS: konfig, idővonal, geometria, pálya, raszter, hang).

A régi, egyfájlos modul minden neve innen is elérhető (újraexportálás), és a
`monkeypatch.setattr(plan_check, név, …)` a családmodulokra is hat (_Package).
"""

import sys
import types

from . import (
    audio_checks,
    camera_checks,
    core,
    event_checks,
    frames,
    growth_checks,
    label_checks,
    registry,
    release_checks,
    spectacle_checks,
    surface_checks,
    tempo_checks,
)

_MODULES = (core, frames, camera_checks, label_checks, event_checks, growth_checks,
            surface_checks, release_checks, audio_checks, spectacle_checks, tempo_checks,
            registry)
for _m in _MODULES:
    globals().update({k: v for k, v in vars(_m).items()
                      if not (k.startswith("__") and k.endswith("__"))})
del _m

# a régi modul névterének azon nevei, amelyeket egyik családmodul sem használ: a határok innen is
# importálhatók (review F5)
from ..config import (  # noqa: E402, F401
    REST_MIN_S,
    TITLE_LEAD_YEARS,
    TITLE_OVERLAP_S,
    TITLE_TAIL_MAX_S,
)

_MISSING = object()


class _Package(types.ModuleType):
    """A csomag modulja: a név felülírása (a tesztek `monkeypatch.setattr(pc, …)`-ja, a
    mérőeszközök időzítő burkolói) minden családmodulban is megtörténik, ahol a név ugyanarra az
    objektumra mutat – a régi, egyfájlos modulban a függvények egy névtérből olvastak."""

    def __setattr__(self, name: str, value) -> None:
        old = self.__dict__.get(name, _MISSING)
        if old is not _MISSING and not name.startswith("__"):
            for m in _MODULES:
                if m.__dict__.get(name, _MISSING) is old:
                    setattr(m, name, value)
        super().__setattr__(name, value)


sys.modules[__name__].__class__ = _Package
