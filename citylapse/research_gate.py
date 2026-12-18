"""Videó csak a kutatás elfogadása után."""

from __future__ import annotations

import datetime as dt
import re

_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
FIELDS = ("approved", "by", "summary", "_note")


class ResearchGateError(RuntimeError):
    """A város kutatási kapuja nincs elfogadva."""


def _valid_date(value) -> bool:
    """Érvényes naptári nap ÉÉÉÉ-HH-NN alakban (a spec-teszt fogta: a 2024-02-30 is átment)."""
    if not isinstance(value, str) or not _DATE.fullmatch(value):
        return False
    try:
        dt.date.fromisoformat(value)
    except ValueError:
        return False
    return True


def validate(cfg: dict) -> None:
    """A `research_gate` alakja: {"approved": "ÉÉÉÉ-HH-NN", "by": "...", "summary": "docs/..."}."""
    if "research_gate" not in cfg:
        return
    gate = cfg["research_gate"]
    if not isinstance(gate, dict):
        raise ValueError("research_gate: objektum legyen")
    if bad := set(gate) - set(FIELDS):
        raise ValueError(f"research_gate: ismeretlen mező(k): {', '.join(sorted(bad))}")
    if not _valid_date(gate.get("approved")):
        raise ValueError("research_gate.approved: ÉÉÉÉ-HH-NN dátum legyen")
    if not isinstance(gate.get("by"), str) or not gate["by"].strip():
        raise ValueError("research_gate.by: ki fogadta el a kutatást")


def require(cfg: dict) -> None:
    """ResearchGateError, ha a városnak nincs elfogadott kutatási kapuja."""
    validate(cfg)
    if not cfg.get("research_gate"):
        raise ResearchGateError(
            f"{cfg['name']}: előbb mutasd be a kutatást a felhasználónak. "
            "Csak elfogadás után rögzítsd a research_gate mezőt (docs/folyamat.md)."
        )
