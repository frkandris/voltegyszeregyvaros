"""A kamera tempója (#572, Szfv k17): a nézés pózai, a fordulások és az „új képek” a kész videó
kockasorrendjében. Közös a mérőeszközzel (tools/camera_tempo.py) és a tempóőrökkel
(plan_check/tempo_checks.py); háttér: docs/kutatas-szekesfehervar-k17-tempo.md.

Póz: (heading °, pitch °, távolság m, célpont)."""

import math
from dataclasses import dataclass

Pose = tuple[float, float, float, tuple[float, float, float]]

TURN_DEG_S = 0.5  # ennél gyorsabb (1 s-ra simított) elfordulás fordulás
TURN_MERGE_S = 0.5  # ennél rövidebb szünet két azonos irányú fordulás közt összevonva
NEW_DEG, NEW_RATIO, NEW_SHIFT = 25.0, 1.4, 0.4  # új kép: fordulás, távolságarány, célpont-út


def pose(key) -> Pose:
    """(heading °, pitch °, távolság m, célpont) egy CameraKey-ből (0° = észak felé néz)."""
    (lx, ly, lz), (tx, ty, tz) = key.location, key.target
    dx, dy, dz = tx - lx, ty - ly, tz - lz
    horiz = math.hypot(dx, dy)
    heading = math.degrees(math.atan2(dx, dy)) % 360.0
    pitch = math.degrees(math.atan2(-dz, horiz))
    return heading, pitch, math.sqrt(dx * dx + dy * dy + dz * dz), (tx, ty, tz)


def smooth(values: list[float], n: int) -> list[float]:
    """Mozgóátlag n kockán (a széleken csonka ablak)."""
    if n <= 1:
        return values[:]
    half, out = n // 2, []
    for i in range(len(values)):
        w = values[max(0, i - half): i + half + 1]
        out.append(sum(w) / len(w))
    return out


def heading_delta(a: Pose, b: Pose) -> float:
    """Előjeles elfordulás `a`-ból `b`-be (°, −180…180)."""
    return (b[0] - a[0] + 180.0) % 360.0 - 180.0


@dataclass(frozen=True)
class Turn:
    start: int  # első és utolsó kocka (a pózlista sorszáma)
    end: int
    degrees: float  # a teljes elfordulás (abszolút érték)
    peak: float  # a legnagyobb simított sebesség (°/s)

    def seconds(self, fps: float) -> float:
        return (self.end - self.start + 1) / fps


def turns(poses: list[Pose], fps: float, merge_s: float = TURN_MERGE_S) -> list[Turn]:
    """Az egy irányba (azonos előjellel) legalább TURN_DEG_S-sel forgó szakaszok. Az 1 s-os simítás
    csak keresi őket (a `merge_s`-nél rövidebb szünet összevonva); a végeik a nyers sebességből
    jönnek, mert a simítás az álló részekre is átnyúlik (a 4 s-os fordulás 4,9 s-nak látszott)."""
    signed = [0.0] + [heading_delta(a, b) * fps for a, b in zip(poses, poses[1:], strict=False)]
    sig, n = smooth(signed, max(1, round(fps))), len(poses)
    spans, i = [], 0
    while i < n:
        if abs(sig[i]) <= TURN_DEG_S:
            i += 1
            continue
        sgn, j = sig[i] > 0, i
        while j < n and abs(sig[j]) > TURN_DEG_S and (sig[j] > 0) == sgn:
            j += 1
        if spans and spans[-1][2] == sgn and i - spans[-1][1] <= merge_s * fps:
            spans[-1][1] = j - 1
        else:
            spans.append([i, j - 1, sgn])
        i = j
    for span in spans:
        a, b, sgn = span
        raw = [k for k in range(a, b + 1) if abs(signed[k]) > TURN_DEG_S and (signed[k] > 0) == sgn]
        if raw:  # signed[k] a k−1 → k kocka útja
            span[:2] = max(raw[0] - 1, 0), raw[-1]
    return [Turn(a, b, abs(sum(signed[a + 1: b + 1])) / fps, max(abs(v) for v in sig[a: b + 1]))
            for a, b, _sgn in spans]


def new_images(poses: list[Pose], *, deg: float = NEW_DEG, ratio: float = NEW_RATIO,
               shift: float = NEW_SHIFT) -> list[int]:
    """Az „új képek” kockái: az előző új kép (először a nyitókép) óta `deg` fok fordulás,
    `ratio`-szoros távolság vagy a célpont `shift` távolságnyi útja."""
    out, anchor = [], 0
    for i in range(1, len(poses)):
        a, b = poses[anchor], poses[i]
        near, far = sorted((a[2], b[2]))
        if (abs(heading_delta(a, b)) >= deg or far / near >= ratio
                or math.dist(a[3][:2], b[3][:2]) / near >= shift):
            out.append(i)
            anchor = i
    return out
