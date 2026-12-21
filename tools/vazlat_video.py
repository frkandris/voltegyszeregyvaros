"""A vázlatnéző (tools/vazlat.py, #574) filmje videófájlba, render nélkül: fej nélküli Chrome
rajzolja kockánként (nem valós időben: minden kocka pontosan a terv kockája), az ffmpeg kódolja.
Csak a filmkép és a feliratai (a néző `kep` módja). A videó hossza a tervé.

Futtatás (a projekt gyökeréből):
    uv run python tools/vazlat_video.py out/vazlat/a.html out/vazlat/film-1.mp4
    uv run python tools/vazlat_video.py out/vazlat/a.html out/vazlat/reszlet.mp4 --szakasz 60 75
"""

import argparse
import base64
import contextlib
import fcntl
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

CHROME = ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
          if sys.platform == "darwin" else "chromium")

LONG_SIDE = 960
BATCH = 12  # ennyi kockát kér egy hívás: kevés oda-vissza, kis üzenet
QUALITY = 0.95  # a köztes JPEG minősége
LOAD_TIMEOUT_S, CALL_TIMEOUT_S = 180, 120
GRAB = """(async (kockak) => {
  const a = document.getElementById('kep'), b = document.getElementById('felirat'), ki = [];
  for (const k of kockak) {
    vazlat.kocka(k);
    const c = new OffscreenCanvas(%d, %d), g = c.getContext('2d', {alpha: false});
    g.drawImage(a, 0, 0); g.drawImage(b, 0, 0);
    ki.push(c.convertToBlob({type: 'image/jpeg', quality: %g}).then(async (q) => {
      const u = new Uint8Array(await q.arrayBuffer()); let s = '';
      for (let i = 0; i < u.length; i += 32768)
        s += String.fromCharCode(...u.subarray(i, i + 32768));
      return btoa(s); }));
  }
  return Promise.all(ki);
})(%s)"""


def frame_plan(count: int, fps: int, out_fps: int,
               section: tuple[float, float] | None = None) -> list[int]:
    """A kimenet kockái sorban: a terv videókockáinak indexei, minden (fps/out_fps)-edik."""
    if out_fps <= 0 or fps % out_fps:
        raise ValueError(f"a terv {fps} kocka/s-os: a kimenet ennek osztója legyen "
                         f"(most {out_fps})")
    first, end = 0, count
    if section is not None:
        lo, hi = section
        first, end = round(lo * fps), min(count, hi * fps)
        if lo < 0 or hi <= lo or first >= end:
            raise ValueError(f"üres vagy a filmen ({count / fps:.1f} s) kívüli szakasz: {lo}–{hi}")
    step = fps // out_fps
    out = []
    while first < end:
        out.append(first)
        first += step
    return out


def video_size(aspect: float) -> tuple[int, int]:
    """A videó mérete: a hosszabb oldal LONG_SIDE, mindkettő páros."""
    short = 2 * round(LONG_SIDE * min(aspect, 1 / aspect) / 2)
    return (LONG_SIDE, short) if aspect >= 1 else (short, LONG_SIDE)


def chunks(frames: list[int], n: int) -> list[list[int]]:
    """Legfeljebb `n` folytonos, közel egyforma szakasz."""
    n = min(n, len(frames))
    bounds = [len(frames) * i // n for i in range(n + 1)] if n else [0]
    return [frames[a:b] for a, b in zip(bounds, bounds[1:], strict=False)]


class Page:
    """Egy fej nélküli Chrome a vázlat oldalával, csövön vezérelve (--remote-debugging-pipe: nincs
    nyitott port, és csak a szabványkönyvtár kell)."""

    def __init__(self, page: Path, chrome: str, size: tuple[int, int] | None, version: int) -> None:
        self.profile = tempfile.TemporaryDirectory(prefix="vazlat-chrome-",
                                                   ignore_cleanup_errors=True)
        low_read, self.to_chrome = os.pipe()
        self.from_chrome, low_write = os.pipe()
        # a Chrome a 3-as csövön olvas, a 4-esre ír; a két vég előbb 10 fölé kerül, hogy az egyik
        # átirányítás ne írja felül a másikat
        to_read, to_write = (fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 10)
                             for fd in (low_read, low_write))
        os.close(low_read)
        os.close(low_write)
        wrap = ["/bin/bash", "-c", f'exec 3<&{to_read} 4>&{to_write}; exec "$@"', "chrome"]
        self.proc = subprocess.Popen(
            [*wrap, chrome, "--headless=new", f"--user-data-dir={self.profile.name}",
             "--no-first-run", "--no-default-browser-check", "--hide-scrollbars",
             "--force-device-scale-factor=1", "--disable-extensions",
             "--disable-background-networking", "--mute-audio",
             "--disable-renderer-backgrounding", "--disable-background-timer-throttling",
             "--remote-debugging-pipe", "about:blank"],
            pass_fds=(to_read, to_write), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True)
        os.close(to_read)
        os.close(to_write)
        self.buffer, self.count, self.session = b"", 0, None
        try:
            self._open(page, size, version)
        except BaseException:
            self.close()
            raise

    def _open(self, page: Path, size: tuple[int, int] | None, version: int) -> None:
        target = self.call("Target.createTarget", url="about:blank")["targetId"]
        self.session = self.call("Target.attachToTarget", targetId=target,
                                 flatten=True)["sessionId"]
        self.resize(size or (LONG_SIDE, LONG_SIDE))
        self.call("Page.navigate", url=f"{page.resolve().as_uri()}#kep&valtozat={version}")
        until = time.monotonic() + LOAD_TIMEOUT_S
        while not self.run("typeof vazlat === 'object' && !!vazlat && !!vazlat.kocka"):
            if failed := self.run("(document.getElementById('toltes')||{}).textContent || ''"):
                if "nem tudott megnyílni" in failed:
                    raise SystemExit(failed.strip())
            if time.monotonic() > until:
                raise SystemExit(f"{page}: a vázlat {LOAD_TIMEOUT_S} s alatt nem töltődött be "
                                 "(régi oldal? építsd újra: tools/vazlat.py)")
            time.sleep(0.1)

    def resize(self, size: tuple[int, int]) -> None:
        self.call("Emulation.setDeviceMetricsOverride", width=size[0], height=size[1],
                  deviceScaleFactor=1, mobile=False)

    def call(self, method: str, **params) -> dict:
        self.count += 1
        message = {"id": self.count, "method": method, "params": params}
        if self.session:
            message["sessionId"] = self.session
        data = json.dumps(message).encode() + b"\0"
        while data:
            data = data[os.write(self.to_chrome, data):]
        timer = threading.Timer(CALL_TIMEOUT_S, self._kill)
        timer.start()
        try:
            while True:
                got = self._read()
                if got.get("id") == self.count:
                    break
        finally:
            timer.cancel()
        if "error" in got:
            raise RuntimeError(f"{method}: {got['error'].get('message')}")
        return got["result"]

    def _read(self) -> dict:
        parts = [self.buffer]
        while b"\0" not in parts[-1]:
            part = os.read(self.from_chrome, 1 << 20)
            if not part:
                raise RuntimeError("a Chrome váratlanul leállt")
            parts.append(part)
        head, _, self.buffer = b"".join(parts).partition(b"\0")
        return json.loads(head)

    def run(self, code: str):
        got = self.call("Runtime.evaluate", expression=code, awaitPromise=True, returnByValue=True)
        if "exceptionDetails" in got:
            raise RuntimeError(got["exceptionDetails"].get("exception", {}).get("description")
                               or got["exceptionDetails"]["text"])
        return got["result"].get("value")

    def _kill(self) -> None:
        if self.proc.poll() is None:
            os.killpg(self.proc.pid, signal.SIGKILL)  # a saját folyamatcsoportja

    def close(self) -> None:
        self._kill()
        self.proc.wait()
        os.close(self.to_chrome)
        os.close(self.from_chrome)
        self.profile.cleanup()


def encoder(out: Path, fps: int, crf: int) -> subprocess.Popen:
    return subprocess.Popen(
        ["ffmpeg", "-v", "error", "-y", "-f", "image2pipe", "-c:v", "mjpeg", "-framerate", str(fps),
         "-i", "-", "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p",
         "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf), "-threads", "2", str(out)],
        stdin=subprocess.PIPE)


def record(page: Page, frames: list[int], size: tuple[int, int], out: Path, fps: int,
           crf: int) -> None:
    """A `frames` kockái egy mp4-be."""
    ff = encoder(out, fps, crf)
    try:
        for i in range(0, len(frames), BATCH):
            for image in page.run(GRAB % (*size, QUALITY, json.dumps(frames[i:i + BATCH]))):
                ff.stdin.write(base64.b64decode(image))
    except BrokenPipeError:
        pass  # az ffmpeg kilépett: a kódját lent jelentjük
    finally:
        with contextlib.suppress(BrokenPipeError):
            ff.stdin.close()
        code = ff.wait()
    if code:
        raise RuntimeError(f"az ffmpeg {code} kóddal kilépett a felvétel közben ({out}); az oka a "
                           "fenti ffmpeg-üzenet")


def make(html: Path, out: Path, *, out_fps: int = 24, section=None, version: int = 1,
         workers: int = 2, crf: int = 23, chrome: str = CHROME) -> tuple[int, dict[str, float]]:
    """(kockaszám, futásidők): az oldal filmje az `out` fájlba."""
    t0 = time.monotonic()
    first = Page(html, chrome, None, version)
    pages = [first]
    try:
        fps, count, aspect, total = first.run(
            "(d => [d.fps, d.kockak, d.kamera.arany, ADAT.valtozatok.length])(vazlat.V[0].d)")
        if total != 1:
            raise SystemExit("a vázlat régi: építsd újra (tools/vazlat.py)")
        size = video_size(aspect)
        first.resize(size)
        parts = chunks(frame_plan(count, fps, out_fps, section), workers)
        t1 = time.monotonic()
        out.parent.mkdir(parents=True, exist_ok=True)
        errors: list[BaseException] = []
        with tempfile.TemporaryDirectory(prefix="vazlat-video-") as tmp:
            files = [Path(tmp) / f"{i}.mp4" for i in range(len(parts))]

            def work(i: int) -> None:
                try:
                    if i:
                        pages.append(page := Page(html, chrome, size, version))
                    else:
                        page = first
                    record(page, parts[i], size, files[i], out_fps, crf)
                except BaseException as err:  # noqa: BLE001 – a fő szál dobja tovább
                    errors.append(err)

            threads = [threading.Thread(target=work, args=(i,)) for i in range(len(parts))]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            if errors:
                raise errors[0]
            names = Path(tmp) / "lista.txt"
            names.write_text("".join(f"file '{f}'\n" for f in files))
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i",
                            names, "-c", "copy", "-movflags", "+faststart", out], check=True)
    finally:
        for page in pages:
            page.close()
    return sum(map(len, parts)), {"betöltés": t1 - t0, "felvétel": time.monotonic() - t1}


def count_frames(video: Path) -> int:
    got = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets",
                          "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", video],
                         check=True, capture_output=True, text=True)
    return int(got.stdout.strip().strip(","))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("page", type=Path, help="a vázlatnéző HTML-je (tools/vazlat.py)")
    ap.add_argument("out", type=Path, help="a kész mp4")
    ap.add_argument("--fps", type=int, default=24, help="24 (a terv minden kockája) vagy 12")
    ap.add_argument("--szakasz", type=float, nargs=2, metavar=("TOL", "IG"), default=None,
                    help="csak ez a rész, másodpercben (a kritikus --scene-nel csak teljes "
                         "filmet kaphat)")
    ap.add_argument("--valtozat", type=int, choices=(1, 2), default=1,
                    help="kétváltozatos oldalon melyik")
    ap.add_argument("--szalak", type=int, default=2, help="párhuzamos Chrome-ok")
    ap.add_argument("--crf", type=int, default=23)
    ap.add_argument("--chrome", default=CHROME)
    a = ap.parse_args()
    if not a.page.exists():
        sys.exit(f"nincs ilyen oldal: {a.page}")
    try:
        n, times = make(a.page, a.out, out_fps=a.fps, section=a.szakasz, version=a.valtozat,
                        workers=max(a.szalak, 1), crf=a.crf, chrome=a.chrome)
    except (ValueError, RuntimeError) as err:
        sys.exit(str(err))
    if (got := count_frames(a.out)) != n:
        sys.exit(f"{a.out}: {got} kocka készült {n} helyett")
    print(f"{a.out}: {n} kocka, {n / a.fps:.1f} s film; "
          + ", ".join(f"{k} {v:.1f} s" for k, v in times.items())
          + f" ({n / times['felvétel']:.0f} kocka/s)")


if __name__ == "__main__":
    main()
