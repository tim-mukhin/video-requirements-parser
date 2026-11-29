"""Screen: a change scanner over every frame at half resolution -> stable states -> OCR of the key frame.

The mouse cursor is found and followed (vrp/cursor.py); its area is left out of the comparison, so the scanner can
react to small changes - a status "Sending…" turning into a check mark - without every cursor move splitting the
state. A state is a run of frames that do not change for MIN_STABLE frames; its key frame is saved at full resolution.
Each frame is also compared with the key frame of the current state: a change that happened under the cursor shows up
as soon as the cursor leaves.

In a meeting recording the presenter may keep a meeting window with live video on top of the shared screen. Areas that
keep changing while the rest of the screen stands still are live video: they are left out of the comparison, so faces
moving in a tile do not split the state four times a second, and their text and events are dropped (live_boxes). Only
in meeting recordings: in a bug recording a part of the screen that keeps changing may be the bug.
"""
from collections import deque
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from . import cursor as cur
from . import ocr as engine
from . import regions

SMALL_W = 960
DIFF = 18  # brightness threshold of the per-pixel difference
MIN_AREA = 25  # changed px of the half-size frame; fewer is compression noise
MIN_STABLE = 3  # frames without changes before the screen counts as stable
GLOBAL_EVERY = 90  # frames between full-frame cursor searches while it is lost
KERNEL = np.ones((3, 3), np.uint8)
LIVE_CELL = 16  # px of the half-size frame
LIVE_PX = 3  # changed px that make a cell changed in a frame
LIVE_SECONDS = 6  # last seconds a cell is judged by
LIVE_ON = 5  # seconds of them with a change for a cell to become live; it stays live while it changes in LIVE_OFF of them
LIVE_OFF = 3
LIVE_MIN = 4  # live cells in a group: one to three are hover under a cursor or a spinner, not a video tile
LIVE_PAD = 2  # cells around a group of live cells: the rest of a video tile moves less
LIVE_BIG = 0.05  # share of the screen changed in a frame (a scroll, another page) that says nothing about live areas
LIVE_BUSY = 0.1  # share of cells changed within a second (a slow scroll) that leaves the second out
LIVE_NEAR = 120  # full-frame px around the cursor where changes are hover and tooltips the user causes, not live video


class Live:
    """Live video areas of the half-size screen: cells that change second after second while the rest stands still.
    Counting seconds rather than frames keeps a scroll or a hover, which changes a lot for a moment, apart from a face
    in a tile, which changes a little all the time."""

    def __init__(self, shape: tuple[int, int]):
        self.hc, self.wc = -(-shape[0] // LIVE_CELL), -(-shape[1] // LIVE_CELL)
        self.sec: int | None = None
        self.cur = np.zeros((self.hc, self.wc), bool)
        self.hist: deque[np.ndarray] = deque(maxlen=LIVE_SECONDS)
        self.on = np.zeros((self.hc, self.wc), bool)
        self.mask = np.zeros(shape, bool)
        self.boxes: list[list[int]] = []  # on the half-size screen: x, y, w, h

    def update(self, changed: np.ndarray, t_ms: int) -> None:
        sec = t_ms // 1000
        if self.sec is not None and sec != self.sec:
            self.close()
        self.sec = sec
        if changed.mean() > LIVE_BIG:
            return
        pad = np.zeros((self.hc * LIVE_CELL, self.wc * LIVE_CELL), bool)
        pad[:changed.shape[0], :changed.shape[1]] = changed
        self.cur |= pad.reshape(self.hc, LIVE_CELL, self.wc, LIVE_CELL).sum((1, 3)) >= LIVE_PX

    def close(self) -> None:
        if self.cur.mean() <= LIVE_BUSY:
            self.hist.append(self.cur)
        self.cur = np.zeros_like(self.cur)
        n = np.sum(self.hist, 0)
        on = (n >= LIVE_ON) | (self.on & (n >= LIVE_OFF))
        if (on == self.on).all():
            return
        self.on = on
        grown = cv2.dilate(on.astype(np.uint8), np.ones((2 * LIVE_PAD + 1,) * 2, np.uint8))
        k, lab, st, _ = cv2.connectedComponentsWithStats(grown)
        self.boxes = [[int(x) * LIVE_CELL, int(y) * LIVE_CELL, int(w) * LIVE_CELL, int(h) * LIVE_CELL]
                      for j, (x, y, w, h, _) in enumerate(st[1:k], 1) if (on & (lab == j)).sum() >= LIVE_MIN]
        self.mask[:] = False
        for x, y, w, h in self.boxes:
            self.mask[y:y + h, x:x + w] = True


def live_boxes(track: list[list], t_ms: float) -> list[list[int]]:
    """The live areas at a moment, in full-frame pixels, from the track of scan(): [[t_ms, [[x, y, w, h], ...]], ...]."""
    boxes: list[list[int]] = []
    for t, b in track:
        if t > t_ms:
            break
        boxes = b
    return boxes


def in_live(box, text: str, boxes: list[list[int]]) -> bool:
    """A text or event box in a live area; an icon of the meeting window read as one to three characters ("5×", "@")
    counts already near it, within the area's height. A box larger than the area (the whole screen changed) is not in it."""
    cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2
    short = len("".join(text.split())) <= 3
    for x, y, w, h in boxes:
        p = h if short else 0
        if x - p <= cx <= x + w + p and y - p <= cy <= y + h + p and box[2] <= w + 2 * p and box[3] <= h + 2 * p:
            return True
    return False


def blobs(mask: np.ndarray) -> np.ndarray:
    """Changed areas: neighbouring pixels are joined by dilation (letters of one word), the area counts changed pixels only,
    since at half size a text stroke is one pixel wide."""
    n, labels, stats, _ = cv2.connectedComponentsWithStats(cv2.dilate(mask.astype(np.uint8), KERNEL))
    stats[:, 4] = np.bincount(labels[mask], minlength=n)
    return stats[1:n]


def cut(mask: np.ndarray, boxes, k: float, ox: int, oy: int) -> np.ndarray:
    """Leaves out boxes given in full-frame pixels from a mask of the scaled screen region at (ox, oy)."""
    for b in boxes:
        if b:
            x0, y0, x1, y1 = (max(0, round((v - o) * k)) for v, o in zip(b, (ox, oy, ox, oy)))
            mask[y0:y1, x0:x1] = False
    return mask


def scan(video: Path, frames_dir: Path) -> tuple[list[dict], dict, list[list]]:
    cap = cv2.VideoCapture(str(video))
    fps = cap.get(cv2.CAP_PROP_FPS)
    W, H = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    n_total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    frames_dir.mkdir(parents=True, exist_ok=True)

    samples = []
    for f in np.linspace(0, n_total - 1, 8)[1:-1].astype(int):
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(f))
        ok, frame = cap.read()
        if ok:
            samples.append(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY))
    cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
    reg = regions.detect(samples)
    sx, sy, sw, sh = reg["screen"]
    k = SMALL_W / max(sw, sh)
    size = (round(sw * k), round(sh * k))
    found = cur.sprites(video, samples, reg["screen"])
    tracker = cur.Tracker(*found, min(W, H), reg["screen"]) if found else None
    live = Live((size[1], size[0])) if reg.get("people") else None
    full = lambda b: [sx + round(b[0] / k), sy + round(b[1] / k), round(b[2] / k), round(b[3] / k)]

    segs: list[dict] = []
    track: list[list] = []  # [t_ms, x, y, shape] when the cursor moves or changes shape; x, y = None - not found
    live_track: list[list] = []  # [t_ms, [[x, y, w, h], ...]] when the live areas change, full-frame pixels
    prev = key_g = None
    prev_box = key_box = None
    run_start = 0
    i = 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        g = cv2.cvtColor(cv2.resize(frame[sy:sy + sh, sx:sx + sw], size, interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
        raw = cv2.absdiff(g, prev) > DIFF if prev is not None else np.zeros_like(g, bool)
        box = None
        t = round(i / fps * 1000)
        if tracker:
            st = blobs(raw)
            moved = [(sx + round(x / k), sy + round(y / k), sx + round((x + w) / k), sy + round((y + h) / k)) for x, y, w, h, a in sorted(st.tolist(), key=lambda s: -s[4])[:12]]
            pos = tracker.update(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), moved, force_global=i % GLOBAL_EVERY == 0)
            box = tracker.box(pos)
            p = [*pos, tracker.kind] if pos else [None, None, None]
            if not track or track[-1][1:] != p:
                track.append([t, *p])
        if live is not None and prev is not None:
            near = [b and (b[0] - LIVE_NEAR, b[1] - LIVE_NEAR, b[2] + LIVE_NEAR, b[3] + LIVE_NEAR) for b in (box, prev_box)]
            live.update(cut(raw.copy(), near, k, sx, sy), t)
            boxes = [full(b) for b in live.boxes]
            if (live_track[-1][1] if live_track else []) != boxes:
                live_track.append([t, boxes])
        still = ~live.mask if live is not None else True
        changed = False
        if prev is not None:
            changed = any(a >= MIN_AREA for a in blobs(cut(raw & still, (box, prev_box), k, sx, sy))[:, 4])
            if not changed and key_g is not None:
                changed = any(a >= MIN_AREA for a in blobs(cut((cv2.absdiff(g, key_g) > DIFF) & still, (box, key_box), k, sx, sy))[:, 4])
        if changed:
            if segs and segs[-1]["end"] is None:
                segs[-1]["end"] = i
            run_start, key_g = i, None
        elif i - run_start + 1 == MIN_STABLE:
            path = frames_dir / f"{i:06d}.jpg"
            cv2.imwrite(str(path), frame, [cv2.IMWRITE_JPEG_QUALITY, 92])
            segs.append({"start": run_start, "key": i, "end": None, "frame": str(path)})
            key_g, key_box = g, box
        prev, prev_box = g, box
        i += 1
    cap.release()
    if segs and segs[-1]["end"] is None:
        segs[-1]["end"] = i
    meta = {"width": W, "height": H, "fps": fps, "duration_ms": round(max(i, n_total) / fps * 1000), "cursor_scale": tracker and round(tracker.scale, 3), "cursor_shapes": tracker and [s["kind"] for s in tracker.sprites], "regions": reg, "live": live_track}
    states = [{"start_ms": round(s["start"] / fps * 1000), "end_ms": round(s["end"] / fps * 1000), "key_ms": round(s["key"] / fps * 1000), "frame": s["frame"]} for s in segs]
    return states, meta, track


OCR_MIN_SIDE = 1080
OVERLAP = 120  # px shared by the two halves


def ocr(path: str, lang: str, region: list[int]) -> list[dict]:
    """Text of the screen region of a key frame; boxes in full-frame pixels.

    Vision reads the whole region well but may drop whole columns of a wide, sparse screen (a file list with Owner,
    Modified, Size). So the region is also read in two overlapping halves along its long side; when they find clearly
    more, their texts are added where the whole-region pass found nothing - a line is never stitched from cut pieces.
    RapidOCR keeps such columns, so it reads the whole region once."""
    rx, ry, rw, rh = region
    img = Image.open(path).crop((rx, ry, rx + rw, ry + rh))
    f = 1.0
    if min(rw, rh) < OCR_MIN_SIDE:  # small text of a low-resolution video reads better enlarged
        f = OCR_MIN_SIDE / min(rw, rh)
        img = img.resize((round(rw * f), round(rh * f)), Image.LANCZOS)
    W, H = img.size
    base = [{"text": t, "b": b} for t, b in engine.read(img, lang)]
    if not engine.SPLIT:
        return [{"bbox": [rx + round(b[0] / f), ry + round(b[1] / f), round(b[2] / f), round(b[3] / f)], "text": t["text"]} for t in base for b in [t["b"]]]
    wide = W >= H
    half = (W if wide else H) // 2
    extra: list[dict] = []
    found = 0
    for lo, hi in ((0, half + OVERLAP), (half - OVERLAP, W if wide else H)):
        box = (lo, 0, hi, H) if wide else (0, lo, W, hi)
        for t, (x, y, w, h) in engine.read(img.crop(box), lang):
            found += 1
            b = [x + box[0], y + box[1], w, h]
            if not any(_overlap(b, o["b"]) > 0.2 for o in base + extra):
                extra.append({"text": t, "b": b})
    # the halves are trusted only when the whole-region pass clearly lost something (columns of a sparse list);
    # otherwise what they add is mostly icons read as letters and lines cut by something on top
    if found < 1.3 * len(base) + 3:
        extra = []
    return [{"bbox": [rx + round(b[0] / f), ry + round(b[1] / f), round(b[2] / f), round(b[3] / f)], "text": t["text"]} for t in base + extra for b in [t["b"]]]


def _overlap(a: list[float], b: list[float]) -> float:
    """Share of the smaller box covered by the other."""
    ix = max(0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]))
    return ix * iy / max(1.0, min(a[2] * a[3], b[2] * b[3]))


WORKERS = max(1, min(8, (__import__("os").cpu_count() or 2) // 2))  # processes reading key frames at once


def _ocr_run(job: tuple) -> tuple[list[list[dict]], float]:
    paths, lang, region, name, threads = job
    engine.use(name)
    engine.THREADS = threads
    return [ocr(p, lang, region) for p in paths], engine.spent


def ocr_all(paths: list[str], lang: str, region: list[int]) -> list[list[dict]]:
    """ocr() of every key frame, in WORKERS processes; each gets a run of consecutive states, so the lines it has
    already read (ocr.py remembers them) come back in its next states."""
    import multiprocessing as mp
    import os
    from concurrent.futures import ProcessPoolExecutor

    n = min(WORKERS, len(paths) // 20)
    if n <= 1:
        return [ocr(p, lang, region) for p in paths]
    cut = [round(i * len(paths) / n) for i in range(n + 1)]
    threads = max(1, (os.cpu_count() or n) // n)
    jobs = [(paths[a:b], lang, region, engine.ENGINE, threads) for a, b in zip(cut, cut[1:])]
    with ProcessPoolExecutor(n, mp_context=mp.get_context("spawn")) as ex:
        done = list(ex.map(_ocr_run, jobs))
    engine.spent += sum(s for _, s in done)
    return [t for texts, _ in done for t in texts]
