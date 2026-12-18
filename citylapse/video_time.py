"""A kész videó ideje (s) a scene.json idővonalából és a post.json `output`-jából: a nyitás
kockái (mint a scripts/compose.py), a fő idővonal kezdete és a fejezetcímek ablaka. Fowler k19-2 #9:
a tools/caption_times.py, year_dwell.py és check_render.py ezt használja, nem a teljes
plan_check-et."""

import json
import math
from pathlib import Path
from typing import TYPE_CHECKING

from .timeline import Caption, Timeline

if TYPE_CHECKING:
    from .post import IntroParts


# a kész videó lezárása a film (és az epilógus) után – a scripts/compose.py és a plan_check közös
# forrása (Codex re-review 2, P3: a videóhossz eddig a fekete lezárás nélkül számolt)
END_SECONDS = 7.0  # a záróképernyő (forrásokkal) hossza (kritika-ej2: 10 s helyett)
BLACK_HOLD_S = 1.0  # elsötétülés után ennyi fekete (kritika-k4 P2-8: több levegő a végén)


def video_tail_s(output: dict) -> float:
    """A film (és az epilógus) utáni rész a kész videóban (s): záróképernyő (`end_card`, alapból
    igen), vagy nélküle az elsötétülés (`fade_out_s`) utáni fekete; a körbefutó TikTokon 0."""
    if output.get("end_card", True):
        return END_SECONDS
    return BLACK_HOLD_S if output.get("fade_out_s") else 0.0


def post_output(scene_dir: Path) -> dict:
    """A scene.json melletti post.json `output` része (a compose.py ebből vág), vagy üres."""
    post = scene_dir / "post.json"
    return json.loads(post.read_text()).get("output", {}) if post.exists() else {}


def intro_frames(tl: Timeline, output: dict) -> "IntroParts":
    """A nyitás (hook, időhámozás, cím) kockái timeline-kockában, mint a compose.py
    (post.intro_plan, post.intro_spec); prológus nélkül a vágott visszapörgetés (a renderelt
    kockák sorszáma lépésköz nélkül, timeline-kockára váltva – Codex k18 2. kör #3).
    k19 (#154): Plan nélkül is (a check_render.py --scene a post.json `output`-jával hívja)."""
    from .post import IntroParts, intro_spec, video_intro

    spec = intro_spec(output.get("intro"))
    if pro := tl.prologue_render_frames():
        # a cím a film első kockáján (frame_start) áll (a compose-ban a renderelt 1. kocka)
        hook, rewind, title = video_intro(count=1, hook_frame=1, step=1, fps=tl.fps,
                                          prologue=pro, **spec)
        return IntroParts(hook, rewind, [tl.frame_start] * len(title))
    count = tl.frame_end - tl.frame_start + 1
    parts = video_intro(count=count, hook_frame=tl.frame_end, step=1, fps=tl.fps, **spec)
    return IntroParts(*([tl.frame_start + k - 1 for k in part] for part in parts))


def video_start_s(tl: Timeline, output: dict, offset: float | None = None) -> float:
    """A fő idővonal első kockája (frame_start) a kész videó idejében, s: a nyitás (prológus,
    hook, időhámozás, cím – intro_frames, a compose.py sorrendje) után. Fowler #10 (k19
    review): a check_render.py, a year_dwell.py és a caption_times.py közös számítása; az
    `offset` csak kézi felülírás (a régi --offset: a prológus után ennyi s-mal)."""
    if offset is not None:
        return tl.prologue_seconds + offset
    return sum(len(part) for part in intro_frames(tl, output)) / tl.fps


def video_title_windows(tl: Timeline, output: dict, offset: float | None = None
                        ) -> list[tuple[float, float, Caption]]:
    """A látható fejezetcímek ablaka (kezdet, vég, cím) a kész videó idejében, s
    (`Timeline.title_window`, a nyitás után: video_start_s). Fowler #10 (k19 review)."""
    base = video_start_s(tl, output, offset)
    first, last = tl.keys[0][1], tl.keys[-1][1]
    return [(base + (s - tl.frame_start) / tl.fps, base + (e - tl.frame_start) / tl.fps, c)
            for c in tl.captions if first <= c.year <= last and c.show
            for s, e in (tl.title_window(c),)]


def video_cut_windows(tl: Timeline, output: dict, margin_s: float = 0.0
                      ) -> list[tuple[float, float]]:
    """A vágások áttűnései (az elsötétülés elejétől a kivilágosodás végéig, ± `margin_s`) a kész
    videó idejében, s (2026-11-09): a check_render ezekben a tervezett elsötétülést nem
    villanásnak, fényességugrásnak, fekete képnek vagy vágásnak méri. Vágás nélkül üres."""
    base = video_start_s(tl, output)
    return [(base + (a - tl.frame_start) / tl.fps - margin_s,
             base + (b - tl.frame_start) / tl.fps + margin_s) for a, b in tl.cut_zones()]


def video_motion_windows(tl: Timeline, output: dict, camera: dict
                         ) -> list[tuple[float, float, float]]:
    """(kezdet, vég, határ) a kész videó idejében, s: a `camera.motion_limits` saját kész
    fájl-határú (`final`) szakaszai (k23, #232: a templomszakasz lazább határa)."""
    from .camera_plan import fast_motion, final_motion_spans

    base = video_start_s(tl, output)
    out = [(base + (tl.frame_at(a) - tl.frame_start) / tl.fps,
            base + (tl.frame_at(b) - tl.frame_start) / tl.fps, final)
           for a, b, final in final_motion_spans(camera)]
    if (fast := fast_motion(camera)) is not None and "final" in fast:
        # Sydney k2 (#350): a gyors utak (camera.fast_spans, kockában) saját határa
        out += [(base + (d - tl.frame_start) / tl.fps, base + (a - tl.frame_start) / tl.fps,
                 float(fast["final"])) for d, a in camera.get("fast_spans", [])]
        if span := camera.get("prologue_fast"):  # Sydney k3: a nyitásban és az epilógusban
            out += [(a, b, float(fast["final"])) for a, b in prologue_windows(tl, output, span)]
    return out


STILL_RUN_S = 0.5  # ennyi ismételt kocka a nyitásban már szándékos állókép


def video_still_windows(tl: Timeline, output: dict) -> list[tuple[float, float]]:
    """A kész videó szándékosan álló szakaszai, s (Szfv k16, #559: a check_render a k14-es
    próbarenderen a nyitás kitartását – `output.intro.rest_s`, 0:22 – és a film utáni zárást –
    4:24 – „hirtelen megállás”-nak jelezte): a nyitás (intro_frames) legalább STILL_RUN_S
    hosszú, ugyanazt a kockát ismétlő futásai (`hold_s`, `rest_s`, hook), és a film (és az
    epilógus) utáni rész a videó végéig (math.inf)."""
    from .post import epilogue_plan

    intro = [f for part in intro_frames(tl, output) for f in part]
    out, run = [], 0
    for i in range(1, len(intro) + 1):
        if i < len(intro) and intro[i] == intro[i - 1]:
            continue
        if i - run >= STILL_RUN_S * tl.fps:
            out.append((run / tl.fps, i / tl.fps))
        run = i
    pro = tl.prologue_render_frames()
    epi = epilogue_plan(pro, fps=tl.fps, **output["epilogue"]) if pro and output.get("epilogue") \
        else []
    film_s = (tl.frame_end - tl.frame_start + 1) / tl.fps + max(float(output.get("rewind_s", 0.0)),
                                                                0.0)
    out.append(((len(intro) + len(epi)) / tl.fps + film_s, math.inf))
    return out


def prologue_windows(tl: Timeline, output: dict, span: list[int]) -> list[tuple[float, float]]:
    """A prológus `span` (timeline-kocka) szakaszának helyei a kész videóban, s: a nyitás
    (intro_frames) és az epilógus (post.epilogue_plan) kockasorában, ahol a kocka a szakaszba
    esik (Fowler k3 #1: a prológus leszállása a kész fájl ellenőrzésében is gyors út)."""
    from .post import epilogue_plan

    d, a = span
    intro = [f for part in intro_frames(tl, output) for f in part]
    pro = tl.prologue_render_frames()
    epi = epilogue_plan(pro, fps=tl.fps, **output["epilogue"]) if pro and output.get("epilogue") \
        else []
    # a film után a compose a visszatekerést (`output.rewind_s`) az epilógus elé fűzi (Codex k3b)
    film_s = (tl.frame_end - tl.frame_start + 1) / tl.fps + max(float(output.get("rewind_s", 0.0)),
                                                                0.0)
    out = []
    for seq, offset in ((intro, 0.0), (epi, len(intro) / tl.fps + film_s)):
        run = None
        for i, f in enumerate([*seq, None]):
            if f is not None and d <= f <= a:
                run = i if run is None else run
            elif run is not None:
                out.append((offset + run / tl.fps, offset + i / tl.fps))
                run = None
    return out
