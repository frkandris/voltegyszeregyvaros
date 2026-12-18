"""A külön renderelt háttér- (world/) és feliratréteg (overlay/) összefűzése ffmpeg-gel,
színkorrekcióval és vignettával (citylapse.post).

Használat:
  uv run python scripts/compose.py video <frames-dir> <out.mp4> --fps 24 --total-frames 300
  uv run python scripts/compose.py stills <stills-dir> <out-dir>
"""

import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from citylapse.audio import (  # noqa: E402,F401 (a Cue-t a tools/audio_check.py is innen veszi)
    END_FADE_S,
    Cue,
    duck_windows,
    extend_tail,
    ffmpeg_audio_graph,
    fit_to_video,
    preview_window,
    shift_for_intro,
)  # noqa: E402
from citylapse.post import (  # noqa: E402
    OPEN_FADE_S,
    RENDERED_FILM_HEAD,
    FrameError,
    check_frame_pairs,
    cut_fade_filter,
    epilogue_plan,
    epilogue_rebuild_at,
    hold_zoom_filter,
    intro_spec,
    preview_rate,
    rendered_closing,
    rendered_tail,
    require_hook_card,
    rewind_frames,
    spotlight_angle,
    spotlight_vignette,
    teaser_filter,
    video_filter,
    video_hold_windows,
    video_intro,
)  # noqa: E402
from citylapse.video_time import BLACK_HOLD_S, END_SECONDS  # noqa: E402
from citylapse.war import WAR_DESAT_DEPTH, desaturation_expr  # noqa: E402

FFMPEG = ["ffmpeg", "-loglevel", "error", "-y"]


def _names(d: Path) -> list[str]:
    return [p.name for p in d.glob("*.png")]


def compose_video(frames: Path, out: Path, fps: int, total_frames: int,
                  expected: int | None = None, rewind_seconds: float = 0.0,
                  audio: Path | None = None, audio_offset: float = 0.0,
                  cards: Path | None = None, post: Path | None = None, step: int = 1) -> None:
    """A lerenderelt (esetleg lépésközzel ritkított) kockákból a teljes idővonal hosszú
    videó készül; hiányzó vagy elcsúszott kockánál hibával áll le, mielőtt bármit cserélne."""
    total_count = check_frame_pairs(_names(frames / "world"), _names(frames / "overlay"),
                                    expected)
    opts = _output(post)  # a változat kimeneti beállításai (config "output"), pl. TikTok
    # a fő kockák után a nyitó időhámozás (prológus) kockái jönnek: azokból a nyitás lesz
    # (kártyák nélkül is: a fő film sosem tartalmazza őket; Codex iter1 #3)
    # k20: az előnézetben nincs prológus; k23 (#234): utána az epilógus saját kockái, ha a
    # render elkészítette
    # Szfv k16 (#547): a lerenderelt kockák végén a saját záró visszatekerés (post.closing_frames)
    own_closing = _post(post).get("closing_frames", 0)
    n_close = rendered_closing(total_count=total_count, total_frames=total_frames, step=step,
                               n_pro=_prologue_frames(post), n_close=own_closing)
    n_pro, n_epi = rendered_tail(total_count=total_count - n_close, total_frames=total_frames,
                                 step=step, n_pro=_prologue_frames(post),
                                 n_epi=_post(post).get("epilogue_frames", 0))
    count = total_count - n_pro - n_epi - n_close
    prologue = list(range(count + 1, count + n_pro + 1)) if n_pro and cards is not None else None
    smooth_from = count + n_pro + 1 if n_epi and prologue else None
    rewind_seconds = opts.get("rewind_s", rewind_seconds)
    if own_closing:  # a saját zárás hossza a lerenderelt kockáié (előnézetben nincs)
        rewind_seconds = n_close / fps
    end_card = opts.get("end_card", True)
    rate = preview_rate(count, total_frames, fps)
    tmp = out.with_name(out.stem + ".tmp" + out.suffix)
    extra, credits = [], None
    window = _post(post).get("credits_window", [])
    if cards is not None and (cards / "credits.png").exists() and window:
        a, b = (t - audio_offset for t in window)  # a források a záró kihúzás alatt (#36)
        if b > 0:
            extra, credits = ["-loop", "1", "-i", str(cards / "credits.png")], (max(a, 0.0), b)
    graph = video_filter(saturation=_saturation(post, audio_offset),
                         vignette=_vignette(post, audio_offset), credits=credits,
                         fades=cut_fade_filter(_post(post).get("cuts", []), fps, audio_offset))
    subprocess.run([
        *FFMPEG,
        "-framerate", rate, "-i", str(frames / "world" / "%04d.png"),
        "-framerate", rate, "-i", str(frames / "overlay" / "%04d.png"),
        *extra,
        "-filter_complex", graph,
        "-map", "[out]", "-frames:v", str(count),  # a prológus-kockák (nyitás) nem kellenek
        "-c:v", "libx264", "-crf", "18", "-movflags", "+faststart", str(tmp),
    ], check=True)
    if own_closing:
        # Szfv k16 (#547, P1-1): a zárás saját renderelt szakasz (a nagytotálból, felirat, tűz
        # és éjszaka nélkül), nem a film kockáinak visszajátszása
        first = count + n_pro + n_epi + 1
        _append_frames(frames, tmp, list(range(first, first + n_close)), fps)
    elif rewind_seconds > 0:
        # Szfv k16 (#547): az évek egyenletesen fogynak (post.json `rewind_keys`, ha kérik)
        _append_rewind(frames, tmp, count, fps, rewind_seconds,
                       keys=_post(post).get("rewind_keys"))
    intro = 0.0
    if cards is not None:  # hook és cím elöl, záróképernyő a forrásokkal a végén
        intro = _add_cards(frames, tmp, cards, count, fps, _hook_frame(post), step,
                           intro=opts.get("intro", {}), end_card=end_card, prologue=prologue,
                           fade_out_s=opts.get("fade_out_s", 0.0),
                           main_s=total_frames / fps + max(rewind_seconds, 0.0),  # + visszatekerés
                           epilogue=opts.get("epilogue"), smooth_from=smooth_from)
    if audio is not None:
        lay = audio_layout(fps, total_frames, post, cards, audio, rewind_seconds, step)
        _mux_audio(tmp, audio, start=audio_offset, length=total_frames / fps, tail=lay["tail"],
                   intro=intro, swell=lay["swell"], end_fade_s=lay["end_fade"],
                   fit=None if cards is not None else preview_fit(fps, post, out, audio))
    tmp.replace(out)
    # a ténylegesen elé tett szakasz hossza: a YouTube-fejezetjelek ehhez igazodnak
    out.with_suffix(".meta.json").write_text(json.dumps({"intro_seconds": intro}))


def _epilogue_swell(prologue, fps, spec, *, start: float, cards: bool,
                    audio: Path) -> tuple[float, float] | None:
    """(a hangsáv idejében, a hook/cím nélkül) az újraépülés kezdete és a `gain_db`."""
    db = json.loads(audio.read_text()).get("epilogue_gain_db", 0.0)
    if not (spec and cards and prologue and db):
        return None
    return start + epilogue_rebuild_at(prologue, fps=fps, **spec), db


def epilogue_seconds(prologue: list[int] | None, fps: int, spec: dict | None) -> float:
    return len(epilogue_plan(prologue or [], fps=fps, **spec)) / fps if spec else 0.0


def _post(post: Path | None) -> dict:
    """A prepare_scene utófeldolgozási adatai (post.json), egyszer beolvasva (#43, k13 Fowler
    P3: négyszer olvasta be); hiányzó fájlnál üres."""
    if post is None or not post.exists():
        return {}
    key = (str(post), post.stat().st_mtime_ns)
    if key not in _POST_CACHE:
        _POST_CACHE[key] = json.loads(post.read_text())
    return _POST_CACHE[key]


_POST_CACHE: dict[tuple[str, int], dict] = {}


def _prologue_frames(post: Path | None) -> int:
    """A prológus (nyitó időhámozás) kockáinak száma (prepare → post.json)."""
    return _post(post).get("prologue_frames", 0)


def _output(post: Path | None) -> dict:
    """A config "output" része (prepare → post.json): nyitáshosszak, visszatekerés, zárókép."""
    return _post(post).get("output", {})


def _hook_frame(post: Path | None) -> int | None:
    """A hook utolsó timeline-kockája (prepare → post.json hook_frame)."""
    return _post(post).get("hook_frame")


def _saturation(post: Path | None, offset: float) -> float | str:
    """A színkorrekció telítettsége: a front idejére deszaturálva (prepare → post.json);
    próbánál a szakasz elejéhez tolva."""
    windows = [(a - offset, b - offset) for a, b in _post(post).get("desaturate", [])]
    if not windows:
        return SATURATION
    # kritika-k7 P2-7: 0,65-nél a front vörös nyila lazacszínűre fakult
    return desaturation_expr(base=SATURATION, depth=WAR_DESAT_DEPTH, windows=windows)


def _vignette(post: Path | None, offset: float) -> bool | str:
    """A vignetta: a fejezetek megállásai alatt erősebb (issue #16, post.json `spotlights`);
    próbánál a szakasz elejéhez tolva."""
    if not (data := _post(post)):
        return True
    windows = [(a - offset, b - offset) for a, b in data.get("spotlights", [])]
    # Sydney k3 P3-4: városonként enyhébb megállási vignetta (`output.vignette.spotlight_angle`)
    return spotlight_vignette(windows, spot=spotlight_angle(data.get("output")))


SATURATION = 0.98  # visszafogott, természetes (kritika: 1,12 túl élénk)
CARD_FADE = 0.5
# a záróképernyő és a fekete lezárás hossza a citylapse.video_time-ban (a plan_check videóhossza is
# onnan; Codex re-review 2)
REWIND_HOLD_SECONDS = 2.5  # a visszatekerés előtt a mai városon áll meg a kép


def _link_frames(frames: Path, order: list[int], dest: Path, layers=("world", "overlay")) -> None:
    for layer in layers:
        (dest / layer).mkdir(parents=True)
        for i, src in enumerate(order, start=1):
            (dest / layer / f"{i:04d}.png").symlink_to((frames / layer / f"{src:04d}.png")
                                                       .resolve())


def _card_segment(frames: Path, order: list[int], card: Path, out: Path, fps: int, *,
                  fade_in: bool, fade_out: bool) -> None:
    """A háttérréteg kockái (`order`) egy átlátszó kártyával (hook / cím) a tetején."""
    with tempfile.TemporaryDirectory(dir=out.parent) as tmpdir:
        tmp = Path(tmpdir)
        _link_frames(frames, order, tmp, layers=("world",))
        subprocess.run([
            *FFMPEG, "-framerate", str(fps), "-i", str(tmp / "world" / "%04d.png"),
            "-loop", "1", "-i", str(card), "-filter_complex",
            teaser_filter(n=len(order), card_fade=CARD_FADE, seconds=len(order) / fps,
                          fade_in=fade_in, fade_out=fade_out),
            "-map", "[out]", "-frames:v", str(len(order)), "-r", str(fps), "-c:v", "libx264",
            "-crf", "18", str(out)], check=True)


def _layered_segment(frames: Path, order: list[int], out: Path, fps: int) -> None:
    """A kockák (`order`) mindkét réteggel: a visszapörgetésnél az évszám is visszaszámol."""
    with tempfile.TemporaryDirectory(dir=out.parent) as tmpdir:
        tmp = Path(tmpdir)
        _link_frames(frames, order, tmp)
        subprocess.run([
            *FFMPEG, "-framerate", str(fps), "-i", str(tmp / "world" / "%04d.png"),
            "-framerate", str(fps), "-i", str(tmp / "overlay" / "%04d.png"),
            "-filter_complex", video_filter(), "-map", "[out]", "-c:v", "libx264",
            "-crf", "18", str(out)], check=True)


def _add_cards(frames: Path, video: Path, cards: Path, count: int, fps: int,
               hook_frame: int | None = None, step: int = 1, intro: dict | None = None,
               end_card: bool = True, prologue: list[int] | None = None,
               fade_out_s: float = 0.0, main_s: float | None = None,
               epilogue: dict | None = None, smooth_from: int | None = None) -> float:
    """Elé a nyitás (konkurencia-kritika 2.): hook – a mai város a „SZENTENDRE MA” felirattal
    (cards/hook.png), gyors visszapörgetés 1690-ig, majd a cím az üres tájon; mögé a
    záróképernyő. Hook-kártya nélkül csak a cím. Visszaadja az elé tett szakasz hosszát (a
    hang ennyivel csúszik)."""
    hook_png = cards / "hook.png"
    opening_parts = video_intro(hook_card=require_hook_card(cards, intro), count=count,
                                hook_frame=hook_frame or (count - 1) * step + 1, step=step,
                                fps=fps, prologue=prologue, **intro_spec(intro))
    hook, rewind, title = opening_parts
    with tempfile.TemporaryDirectory(dir=video.parent) as tmpdir:
        tmp = Path(tmpdir)
        parts = []
        if hook:  # hook_s = 0: a film rögtön az időhámozással indul (kritika-ej2)
            parts.append(tmp / "hook.mp4")
            # TikTokon az első kocka azonnal látszik, a loop is ide ugrik: ott nincs beúszás
            _card_segment(frames, hook, hook_png, parts[-1], fps,
                          fade_in=(intro or {}).get("fade_in", True), fade_out=False)
        if rewind:
            parts.append(tmp / "rewind.mp4")
            _layered_segment(frames, rewind, parts[-1], fps)
        if title:  # a TikTok-vágásban nincs külön cím (title_s = 0)
            parts.append(tmp / "title.mp4")
            _card_segment(frames, title, cards / "title.png", parts[-1], fps,
                          fade_in=not (hook or rewind), fade_out=True)
        end, joined = tmp / "end.mp4", tmp / "joined.mp4"
        if end_card:
            subprocess.run([
                *FFMPEG, "-loop", "1", "-framerate", str(fps), "-i", str(cards / "end.png"),
                "-vf", f"fade=t=in:d={CARD_FADE},fade=t=out:st={END_SECONDS - CARD_FADE}:"
                       f"d={CARD_FADE},format=yuv420p",
                "-frames:v", str(round(END_SECONDS * fps)), "-r", str(fps), "-c:v", "libx264",
                "-crf", "18", str(end)], check=True)
        after = []
        epi = (epilogue_plan(prologue or [], fps=fps, smooth_from=smooth_from, **epilogue)
               if epilogue else [])
        if epi:  # a végén: vissza a kezdetekig, áll, majd gyorsan újra kiépül (5. kör)
            after.append(tmp / "epilogue.mp4")
            _layered_segment(frames, epi, after[-1], fps)
        inputs = [*parts, video, *after, *([end] if end_card else [])]
        streams = "".join(f"[{i}:v]" for i in range(len(inputs)))
        # záróképernyő nélkül elsötétülés a végén (Constantinople KZ1); a TikTok körbefut
        n_intro = len(opening_parts.order)
        film = main_s if main_s is not None else count / fps  # lépésközzel is a teljes hossz
        main = film + len(epi) / fps
        fade = (f",fade=t=out:st={n_intro / fps + main - fade_out_s:.3f}:d={fade_out_s}"
                f",tpad=stop_mode=add:stop_duration={BLACK_HOLD_S}:color=black"
                if fade_out_s > 0 and not end_card else "")
        # #190 (konkurencia-k20 P2-2): az ismételt kockával tartott szakaszok (nyitó tartás, a
        # tábor kitartása, az epilógus tartásai) lassan közelítenek; az idő a kockaszámból, ezért
        # előtte egyenletes kockasebesség (lépésközös rendernél a film ritkább)
        # a film a renderelt 1. kockával indul: a cím tartása abba is átnyúlik (Codex k20 review-3)
        zoom = hold_zoom_filter(video_hold_windows(opening_parts.order, film, epi, fps,
                                                   film_head=RENDERED_FILM_HEAD), fps)
        zoom = f",fps={fps},{zoom}" if zoom else ""
        # a film eleje feketéből úszik elő (#190); a kártyás nyitás (hook, cím) maga úszik be
        opening = (f",fade=t=in:d={OPEN_FADE_S}"
                   if rewind and not hook and (intro or {}).get("fade_in", True) else "")
        subprocess.run([
            *FFMPEG, *(a for p in inputs for a in ("-i", str(p))), "-filter_complex",
            f"{streams}concat=n={len(inputs)}:v=1[v0];[v0]scale=trunc(iw/2)*2:trunc(ih/2)*2"
            f"{zoom}{opening}{fade}[out]",
            "-map", "[out]", "-c:v", "libx264", "-crf", "18", "-movflags", "+faststart",
            str(joined)], check=True)
        joined.replace(video)
    return len(opening_parts.order) / fps


def video_windows(windows, *, start: float, length: float, intro: float
                  ) -> list[tuple[float, float]]:
    """A film idejében adott ablakok (pl. a fotókártyák zenehalkítása, konkurencia-k10 P2-5) a
    videó idejében: a [start, start+length) szakaszba eső vagy belelógó ablakok, a nyitással
    eltolva."""
    return [(a - start + intro, b - start + intro) for a, b in windows
            if b > start and a < start + length]


def preview_fit(fps: int, post: Path | None, out: Path,
                audio: Path) -> tuple[float, float, float] | None:
    """Előnézetnél (kártyák nélkül) a kész videó (film hossza, nyitás, film utáni rész) szerinti
    zeneillesztés (Codex k19 #3): a film kockaszáma a post.json-ból, a kártyák a render.sh
    helyén (out/<név>/cards); ezek nélkül None (a régi, a szakaszhoz illesztett mód)."""
    film = _post(post).get("film_frames")
    cards = out.parent / "cards"
    if not film or not cards.is_dir():
        return None
    lay = audio_layout(fps, film, post, cards, audio)
    return film / fps, lay["intro"], lay["tail"]


def audio_graph(spec: Path, *, start: float, length: float, tail: float, intro: float = 0.0,
                swell: tuple[float, float] | None = None, end_fade_s: float = 0.0,
                fit: tuple[float, float, float] | None = None) -> tuple[list[str], str] | None:
    """A hangsáv (prepare_scene.py → audio.json) ffmpeg-bemenetei és szűrőgráfja ([aout]): a
    [start, start+length) szakasz cue-i (próbánál a próba szakasza), a visszatekerés alatt a
    zene kicseng. A videótól független: a render előtti hangellenőrzés (tools/audio_check.py)
    ugyanezt keveri le (9. kör, a tulajdonos: „hangot tudsz render nélkül is tesztelni”)."""
    data = json.loads(spec.read_text())
    cues = [Cue(**c) for c in data["cues"]]
    if fit is not None:  # előnézet: a zene tempója és helye a kész videó szerint
        film_len, fit_intro, fit_tail = fit
        cues = [fit_to_video(c, film_len=film_len, intro=fit_intro, tail=fit_tail) for c in cues]
    cues = preview_window(cues, start, start + length)
    if tail:  # a visszatekerés alatt a végig szóló sávok (zene, alapzaj) tovább szólnak
        cues = extend_tail(cues, length, tail)
    if not cues:
        return None
    if intro:  # a teaser alatt csak az alapzaj szól; minden más ennyivel később indul
        cues = [shift_for_intro(c, intro) for c in cues]
    photos = video_windows(data.get("photo_ducks", []), start=start, length=length, intro=intro)
    crescendo = data.get("crescendo")  # a film idejében: a próba elejéhez és a nyitáshoz tolva
    # a teljes videó hangja (nem próbaklip, nem előnézet): csak ez fut körbe (review Fowler P3-3)
    full_video = fit is None and not start
    return ffmpeg_audio_graph(cues, total=intro + length + tail,
                              ducks=sorted(duck_windows(cues) + photos),
                              audio_dir=Path(data["audio_dir"]),
                              swell=(swell[0] + intro, swell[1]) if swell else None,
                              crescendo=(crescendo[0] - start + intro, crescendo[1] - start + intro,
                                         *crescendo[2:]) if crescendo else None,
                              end_fade_s=end_fade_s,
                              loop=bool(data.get("loop")) and full_video)


DEFAULT_REWIND_S = 4.0  # a render.sh ennyit ad át (`--rewind-seconds`), ha a változat nem ír mást


def audio_layout(fps: int, total_frames: int, post: Path | None, cards: Path | None,
                 audio: Path, rewind_seconds: float = DEFAULT_REWIND_S, step: int = 1) -> dict:
    """A hangsáv elrendezése a kész videóban: a nyitás hossza (`intro`, a `_add_cards`-szal azonos
    `post.video_intro`, hook.png nélkül csak a cím), a film utáni rész (`tail`) és az epilógus
    hangcsúcsa (`swell`). A `compose_video` és a render előtti hangellenőrzés is ezt használja."""
    opts = _output(post)
    n_pro = _prologue_frames(post)
    count = -(-total_frames // step)  # a lerenderelt film-kockák (lépésközzel)
    prologue = list(range(count + 1, count + n_pro + 1)) if n_pro and cards else None
    rewind_seconds = opts.get("rewind_s", rewind_seconds)
    end_card = opts.get("end_card", True)
    intro = 0.0
    if cards:
        intro = len(video_intro(hook_card=require_hook_card(cards, opts.get("intro")),
                                count=count,
                                hook_frame=_hook_frame(post) or (count - 1) * step + 1,
                                step=step, fps=fps, prologue=prologue,
                                **intro_spec(opts.get("intro"))).order) / fps
    # elsötétülő zárás (záróképernyő nélkül): a kép `fade_out_s` alatt sötétül el, utána
    # BLACK_HOLD_S fekete; a hang END_FADE_S (4 s) alatt úszik ki, ami a kép elsötétülését és a
    # feketét is lefedi (k18, #134) – a TikTok körbefut, ott egyik sincs
    closing_fade = bool(cards and not end_card and opts.get("fade_out_s"))
    tail = (rewind_seconds + (END_SECONDS if cards and end_card else 0.0)
            + (epilogue_seconds(prologue, fps, opts.get("epilogue")) if cards else 0.0)
            + (BLACK_HOLD_S if closing_fade else 0.0))
    swell = _epilogue_swell(prologue, fps, opts.get("epilogue"),
                            start=total_frames / fps + rewind_seconds, cards=cards is not None,
                            audio=audio)
    return {"intro": intro, "tail": tail, "swell": swell,
            "end_fade": END_FADE_S if closing_fade else 0.0}


def _mux_audio(video: Path, spec: Path, *, start: float, length: float, tail: float,
               intro: float = 0.0, swell: tuple[float, float] | None = None,
               end_fade_s: float = 0.0, fit: tuple[float, float, float] | None = None) -> None:
    """A hangsáv rákeverése a videóra (`audio_graph`)."""
    built = audio_graph(spec, start=start, length=length, tail=tail, intro=intro, swell=swell,
                        end_fade_s=end_fade_s, fit=fit)
    if built is None:
        return
    inputs, graph = built
    muxed = video.with_name(video.stem + ".audio" + video.suffix)
    args = [*FFMPEG, "-i", str(video)]
    for f in inputs:
        args += ["-i", f]
    # a videó a 0. bemenet: a cue-k bemenetei 1-től számozódnak
    graph = _shift_inputs(graph)
    subprocess.run([*args, "-filter_complex", graph, "-map", "0:v", "-map", "[aout]",
                    "-c:v", "copy", "-c:a", "aac", "-b:a", "256k", "-shortest",
                    str(muxed)], check=True)
    muxed.replace(video)


def _shift_inputs(graph: str) -> str:
    """A cue-k [i:a] bemenetcímkéi eggyel tolva (a 0. bemenet a videó)."""
    return re.sub(r"\[(\d+):a\]", lambda m: f"[{int(m.group(1)) + 1}:a]", graph)


def _append_rewind(frames: Path, video: Path, count: int, fps: int, seconds: float,
                   keys: list | None = None) -> None:
    """A videó végére visszatekerés: a kockák ritkított, fordított sora az üres tájig
    (az évszám is visszaszámol); új render nem kell hozzá."""
    order = rewind_frames(count, seconds=seconds, fps=fps, hold=REWIND_HOLD_SECONDS, keys=keys)
    _append_frames(frames, video, order, fps)


def _append_frames(frames: Path, video: Path, order: list[int], fps: int) -> None:
    """A videó végére a lerenderelt kockák `order` sorrendben (mindkét réteg)."""
    if not order:
        return
    # a kimenet mellett: a végső csere ugyanazon a köteten marad (nincs EXDEV)
    with tempfile.TemporaryDirectory(dir=video.parent) as tmpdir:
        tmp = Path(tmpdir)
        for layer in ("world", "overlay"):
            (tmp / layer).mkdir()
            for i, src in enumerate(order, start=1):
                (tmp / layer / f"{i:04d}.png").symlink_to((frames / layer / f"{src:04d}.png")
                                                          .resolve())
        rewind = tmp / "rewind.mp4"
        subprocess.run([
            *FFMPEG, "-framerate", str(fps), "-i", str(tmp / "world" / "%04d.png"),
            "-framerate", str(fps), "-i", str(tmp / "overlay" / "%04d.png"),
            "-filter_complex", video_filter(), "-map", "[out]",
            "-c:v", "libx264", "-crf", "18", str(rewind)], check=True)
        joined = tmp / "joined.mp4"
        subprocess.run([
            *FFMPEG, "-i", str(video), "-i", str(rewind), "-filter_complex",
            "[0:v][1:v]concat=n=2:v=1[out]", "-map", "[out]", "-c:v", "libx264", "-crf", "18",
            "-movflags", "+faststart", str(joined)], check=True)
        joined.replace(video)


def compose_stills(stills: Path, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    for world in sorted((stills / "world").glob("*.png")):
        overlay = stills / "overlay" / world.name
        if not overlay.exists():
            sys.exit(f"hiányzó feliratréteg: {overlay}")
        subprocess.run([*FFMPEG, "-i", str(world), "-i", str(overlay),
                        "-filter_complex", video_filter(pix_fmt=None),
                        "-map", "[out]", str(out_dir / world.name)], check=True)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("mode", choices=["video", "stills"])
    ap.add_argument("src", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--fps", type=int, default=24, help="a teljes idővonal képkockasebessége")
    ap.add_argument("--total-frames", type=int, help="a teljes idővonal kockaszáma (video)")
    ap.add_argument("--audio", type=Path, help="a hangsáv cue-i (prepare_scene.py: audio.json)")
    ap.add_argument("--audio-offset", type=float, default=0.0,
                    help="a hangsáv ennyi másodpercnél kezdődik (próbánál a szakasz eleje)")
    ap.add_argument("--post", type=Path, help="utómunka-ablakok (prepare_scene.py: post.json)")
    ap.add_argument("--cards", type=Path,
                    help="a nyitó- és záróképernyő mappája (blender/render_cards.py)")
    ap.add_argument("--rewind-seconds", type=float, default=DEFAULT_REWIND_S,
                    help="a végén ennyi másodperces visszatekerés az üres tájig (0: nincs)")
    ap.add_argument("--step", type=int, default=1, help="a render lépésköze (render_frames)")
    ap.add_argument("--expected-count", type=int,
                    help="ennyi lerenderelt kockának kell lennie (csonka render ellen)")
    args = ap.parse_args()
    if args.mode == "video":
        if not args.total_frames:
            ap.error("video módban kell a --total-frames")
        try:
            compose_video(args.src, args.out, args.fps, args.total_frames,
                          args.expected_count, args.rewind_seconds, args.audio,
                          args.audio_offset, args.cards, args.post, args.step)
        except FrameError as exc:
            sys.exit(f"hibás képkockák: {exc}")
    else:
        compose_stills(args.src, args.out)


if __name__ == "__main__":
    main()
