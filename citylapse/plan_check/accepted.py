"""`plan_check.limits_accepted` (Szfv k16, rendező 2026-11-21: „Igen, mind”): egy ellenőrzés
határa egy szűk évszakaszon, a tulajdonos döntésével lazítva.

Elem: `check` (ACCEPTED_CHECKS egyike), `from_year` ≤ `to_year` (a mért kocka vagy fejezet éve
ebben a zárt szakaszban), `limit` (a lazított határ: a „max” fajtánál felső, a „min” fajtánál
alsó) és `reason` (ki döntött és miért). A kivétel csak a szakaszán belül hat; ha ott a mérés
az alapértelmezett határt sem lépi túl, a kivétel elavult, és ez hiba (a `meadow_accepted`
mintájára), hogy a kivételek ne maradjanak a konfigban a javításuk után.
"""

from ..config import pc_entries

# ellenőrzés → a határ fajtája („max”: a mért érték legfeljebb, „min”: legalább)
ACCEPTED_CHECKS = {
    "apparent_jerk": "max",  # rántás a kép mozgásában (1/s³, kockánként, a kocka éve)
    "opening_fill": "min",  # a nyitó visszatekerés városkitöltése (rendező 2026-11-22, a kocka éve)
    "pacing": "max",  # fejezet nélküli idő (s, a szakasz első kockájának éve)
    "rewind_cut": "max",  # a visszatekerés levágása (a kocka éve)
    "split_turn": "min",  # a tempóváltás aránya (a fejezet éve)
    "tour_subject": "min",  # a templomtúra témaaránya (a túra első megállójának éve)
}


class Accepted:
    """Egy ellenőrzés kivételei: `limit(év, alap)` a lazított határ (vagy az alap), és a
    `stale()` a nem használt (elavult) kivételek hibaüzenetei."""

    def __init__(self, cfg: dict | None, check: str):
        self.check = check
        self.kind = ACCEPTED_CHECKS[check]
        self.entries = [e for e in pc_entries(cfg, "limits_accepted") if e["check"] == check]
        self.needed: set[int] = set()

    def _index(self, year: float | tuple[float, float]) -> int | None:
        lo, hi = year if isinstance(year, tuple) else (year, year)
        lo, hi = min(lo, hi), max(lo, hi)
        return next((i for i, e in enumerate(self.entries)
                     if e["from_year"] <= lo and hi <= e["to_year"]), None)

    def limit(self, year: float | tuple[float, float], default: float,
              value: float | None = None) -> float:
        """A `year`-re érvényes határ; `year` lehet (év_eleje, év_vége) is (k16 P2: egy
        szakasz mérése – pl. a fejezet nélküli szünet – csak akkor esik a kivétel alá, ha
        mindkét vége a kivétel év-szakaszában van). Ha a `value` (a mért érték) az alapot
        sérti, a kivétel szükséges (nem elavult)."""
        i = self._index(year)
        if i is None:
            return default
        breaks = value is not None and (value > default if self.kind == "max"
                                        else value < default)
        if breaks:
            self.needed.add(i)
        return self.entries[i]["limit"]

    def stale(self) -> list[str]:
        return [f"plan_check.limits_accepted: a(z) {e['check']} {e['from_year']:g}–"
                f"{e['to_year']:g} kivétele elavult (ott a mérés az alap határon belül van, "
                "vagy nincs mérés) – töröld a kivételt"
                for i, e in enumerate(self.entries) if i not in self.needed]
