"""A Fő téri pestiskereszt (1763) részletes modellje (8. kör, a tulajdonos: „keresd meg, hogy
néz ki, és a mintázata legyen részletesebb”; docs/kutatas-k8-pestiskereszt.md): hatszögű
kovácsoltvas kerítés kőoszlopokkal, két lépcsőfok, háromoldalú posztamens volutákkal és
párkánnyal, felfelé keskenyedő háromoldalú pillér oldalanként 4 festett ikonnal, pillérfő,
kovácsoltvas korona, aranyozott kereszt. A méretek méterben, a fotók arányaiból becsülve
(teljes magasság ~9,5 m).

Tiszta Python: (fajta, sokszög-lapok) listája helyi koordinátában (a talppont 0, 0, 0); a
Blender (blender/scenekit/effects.build_monument) színezi és nagyítja.
"""

import math

Point3 = tuple[float, float, float]

# sRGB 0–255 (a kutatás fotóiból)
COLORS = {"marble": (205, 168, 150), "pedestal": (185, 148, 128), "iron": (38, 38, 42),
          "gold": (201, 162, 74), "icon": (232, 226, 210), "frame": (32, 40, 58)}
ICON_PROUD = 0.03  # az ikonok a pillér síkja előtt (ne villogjanak)


def _truncated_triangle(side: float, cut: float, rot: float = 0.0) -> list[tuple[float, float]]:
    """Levágott sarkú egyenlő oldalú háromszög (hatszög hosszú és rövid oldalakkal)."""
    r = side / math.sqrt(3)  # a csúcsok távolsága a középponttól
    corners = [(r * math.cos(rot + math.pi / 2 + 2 * math.pi * k / 3),
                r * math.sin(rot + math.pi / 2 + 2 * math.pi * k / 3)) for k in range(3)]
    out = []
    for k in range(3):
        a, b, c = corners[k - 1], corners[k], corners[(k + 1) % 3]
        t = cut / side
        out += [(b[0] + (a[0] - b[0]) * t, b[1] + (a[1] - b[1]) * t),
                (b[0] + (c[0] - b[0]) * t, b[1] + (c[1] - b[1]) * t)]
    return out


def _regular(n: int, r: float, rot: float = 0.0) -> list[tuple[float, float]]:
    return [(r * math.cos(rot + 2 * math.pi * k / n), r * math.sin(rot + 2 * math.pi * k / n))
            for k in range(n)]


def _prism(ring_lo, ring_hi, z0: float, z1: float, *, cap: bool = True) -> list[list[Point3]]:
    """Oldallapok két (azonos pontszámú) gyűrű között, és fedlap."""
    n = len(ring_lo)
    faces = [[(*ring_lo[k], z0), (*ring_lo[(k + 1) % n], z0), (*ring_hi[(k + 1) % n], z1),
              (*ring_hi[k], z1)] for k in range(n)]
    if cap:
        faces.append([(x, y, z1) for x, y in ring_hi])
    return faces


def _box(cx: float, cy: float, z0: float, w: float, d: float, h: float) -> list[list[Point3]]:
    ring = [(cx - w / 2, cy - d / 2), (cx + w / 2, cy - d / 2), (cx + w / 2, cy + d / 2),
            (cx - w / 2, cy + d / 2)]
    return _prism(ring, ring, z0, z0 + h)


# a ~9,5 m-es kereszt nagyítva a közelképhez (3,0-nál a házak fölé nőtt). k20 (kritika-k20 P2-6,
# #183: 1,5-nél a 300 m-es képen a látható része 10–15 px-es folt volt): 1,5 → 2,4
MONUMENT_SCALE = 2.4


def monument_height() -> float:
    """A (nagyított) kereszt teljes magassága a talppontjától (m): a Blender építése és a render
    előtti ellenőrzés közös mértéke."""
    return MONUMENT_SCALE * max(z for _kind, faces in plague_cross() for face in faces
                                for _x, _y, z in face)


def plague_cross() -> list[tuple[str, list[list[Point3]]]]:
    """(fajta, lapok) részek, alulról felfelé."""
    parts: list[tuple[str, list[list[Point3]]]] = []
    # kerítés: hatszögű, alacsony kovácsoltvas sáv, a sarkain kőoszlopok
    fence = _regular(6, 3.0)
    for k in range(6):
        (ax, ay), (bx, by) = fence[k], fence[(k + 1) % 6]
        mx, my = (ax + bx) / 2, (ay + by) / 2
        length = math.dist((ax, ay), (bx, by))
        ang = math.atan2(by - ay, bx - ax)
        ux, uy = math.cos(ang) * length / 2, math.sin(ang) * length / 2
        nx, ny = -math.sin(ang) * 0.04, math.cos(ang) * 0.04
        ring = [(mx - ux - nx, my - uy - ny), (mx + ux - nx, my + uy - ny),
                (mx + ux + nx, my + uy + ny), (mx - ux + nx, my - uy + ny)]
        parts.append(("iron", _prism(ring, ring, 0.25, 1.2)))
        parts.append(("pedestal", _box(ax, ay, 0.0, 0.3, 0.3, 1.3)))
    # két lépcsőfok és a posztamens (levágott sarkú háromszög)
    parts.append(("pedestal", _prism(_truncated_triangle(2.6, 0.5), _truncated_triangle(2.6, 0.5),
                                     0.0, 0.4)))
    parts.append(("pedestal", _prism(_truncated_triangle(2.3, 0.45), _truncated_triangle(2.3, 0.45),
                                     0.4, 0.8)))
    body = _truncated_triangle(2.2, 0.55)
    parts.append(("pedestal", _prism(body, body, 0.8, 2.6)))
    for x, y in _regular(3, 2.2 / math.sqrt(3) * 0.78, math.pi / 2):  # voluták a sarkokon
        parts.append(("marble", _box(x, y, 1.9, 0.5, 0.5, 0.7)))
    slab = _truncated_triangle(2.4, 0.6)
    parts.append(("marble", _prism(slab, slab, 2.6, 2.9)))
    foot = _truncated_triangle(1.1, 0.15)
    parts.append(("pedestal", _prism(foot, foot, 2.9, 3.25)))
    # a háromoldalú, keskenyedő pillér
    lo, hi = _regular(3, 0.95 / math.sqrt(3), math.pi / 2), _regular(3, 0.68 / math.sqrt(3),
                                                                    math.pi / 2)
    parts.append(("marble", _prism(lo, hi, 3.25, 6.75)))
    parts += _icons(lo, hi, 3.25, 6.75)
    cap = _regular(3, 0.8 / math.sqrt(3) * 1.2, math.pi / 2)
    parts.append(("marble", _prism(cap, cap, 6.75, 7.0)))
    # kovácsoltvas korona: nyitott, kifelé dőlő karéj
    parts.append(("iron", _prism(_regular(6, 0.4), _regular(6, 0.65), 7.0, 7.85, cap=False)))
    # aranyozott kereszt: szár és kar
    parts.append(("gold", _box(0.0, 0.0, 7.85, 0.14, 0.14, 1.65)))
    parts.append(("gold", _box(0.0, 0.0, 8.85, 1.1, 0.12, 0.14)))
    return parts


def _icons(lo, hi, z0: float, z1: float) -> list[tuple[str, list[list[Point3]]]]:
    """Oldalanként 4 festett ikon (sötét keret, világos mező), alulról felfelé kisebbedve."""
    out = []
    for k in range(3):
        a0, b0, a1, b1 = lo[k], lo[(k + 1) % 3], hi[k], hi[(k + 1) % 3]
        for j in range(4):
            t0, t1 = (j + 0.15) / 4, (j + 0.85) / 4
            z_lo, z_hi = z0 + (z1 - z0) * t0, z0 + (z1 - z0) * t1

            def edge(t, a=a0, b=b0, c=a1, d=b1):
                return ((a[0] + (c[0] - a[0]) * t, a[1] + (c[1] - a[1]) * t),
                        (b[0] + (d[0] - b[0]) * t, b[1] + (d[1] - b[1]) * t))
            (pa, pb), (qa, qb) = edge(t0), edge(t1)
            mx, my = (pa[0] + pb[0] + qa[0] + qb[0]) / 4, (pa[1] + pb[1] + qa[1] + qb[1]) / 4
            nx, ny = mx / (math.hypot(mx, my) or 1.0), my / (math.hypot(mx, my) or 1.0)
            for kind, shrink, proud in (("frame", 0.72, ICON_PROUD), ("icon", 0.56,
                                                                      ICON_PROUD * 2)):
                def at(p, z, s=shrink, pr=proud, cx=mx, cy=my, ux=nx, uy=ny):
                    return (cx + (p[0] - cx) * s + ux * pr, cy + (p[1] - cy) * s + uy * pr, z)
                zm = (z_lo + z_hi) / 2
                zl, zh = zm - (zm - z_lo) * shrink * 1.2, zm + (z_hi - zm) * shrink * 1.2
                out.append((kind, [[at(pa, zl), at(pb, zl), at(qb, zh), at(qa, zh)]]))
    return out


def height(parts) -> float:
    return max(z for _, faces in parts for face in faces for _, _, z in face)


RISE_SHARE = 0.35  # az effekt (a fejezet) idejének első ennyi része alatt nő ki; utána a fotó (k14:
# 0,5-nél a kinövés vége és a fotó beúszása kb. egyszerre volt – a tulajdonos, #54)


def rise_frames(timeline, effect) -> tuple[float, float]:
    """A kereszt kinövésének első és utolsó kockája (a Blender ugyanezt kulcsolja)."""
    start, end = timeline.effect_frames(effect)
    return start, start + RISE_SHARE * (end - start)


def rise_level(timeline, effect, frame: float) -> float:
    """A kereszt magasság-szorzója (0: nincs meg, 1: áll) a kockán. A filmben a kinövés kockái
    szerint (rise_frames); a prológus (a nyitó visszatekerés, a záró epilógus) kockáin az évszám
    szerint – 2026-11-02, a tulajdonos: „az elején az idő visszatekerésnél kint maradt a
    pestiskereszt” (addig a film végén álló kereszt a prológusban végig állt)."""
    start, grown = rise_frames(timeline, effect)
    if frame <= timeline.frame_end:
        return min(max((frame - start) / max(grown - start, 1e-6), 0.0), 1.0)
    y0, y1 = timeline.year_at(start), timeline.year_at(grown)
    return min(max((timeline.year_at(frame) - y0) / max(y1 - y0, 1e-6), 0.0), 1.0)


def rise_keys(timeline, effect) -> list[tuple[int, float, bool]]:
    """(kocka, szint, látszik) a kereszt kulcsaihoz (Fowler/Google k23 #16): a filmben a
    kinövés két végén; a prológusban csak ott, ahol a szint változik (az évszám szerint
    eltűnik, rise_level). A kinövés első kockáján 0-s szinttel is látszik (onnan nő)."""
    start, grown = rise_frames(timeline, effect)
    keys = [(timeline.frame_start, 0.0, False), (round(start), 0.0, True),
            (round(grown), 1.0, True)]
    pro = timeline.prologue_render_frames()
    levels = [rise_level(timeline, effect, f) for f in pro]
    for k, (f, lv) in enumerate(zip(pro, levels, strict=True)):
        prev = levels[k - 1] if k else 1.0
        nxt = levels[k + 1] if k + 1 < len(levels) else lv
        if lv != prev or lv != nxt:  # a változás két szélén és közben
            keys.append((f, lv, lv > 0.0))
    return keys
