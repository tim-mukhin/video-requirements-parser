"""Regions of a meeting recording: where the shared screen is and where the people are.

The meeting window around the shared screen is dark and does not change; participant tiles sit on that dark background.
Pixels that are dark in every sample frame are the window; the shared screen is the box of the largest connected area
that is not. A shared screen is a solid rectangle of at least half the frame; anything else (dark panels of a dark
theme app) is a plain screen recording. A dark strip along one side of the shared screen (a dark Windows taskbar) still
counts: the box clear of the dark meeting window on every side, solid once such strips are cut off, is a shared screen.
When that box covers almost the whole frame, or a light strip outside it runs along the frame edge (a desktop menu bar
above a meeting app), the video is a plain screen recording and the whole frame is the screen.
The people are on the side of the shared screen that has most of what is left (tiles), not every label in a corner.
"""
import cv2
import numpy as np

DARK = 45
STEP = 4  # work at a quarter size
SOLID = 0.97  # share of a row or column of the box that must be content
STRIP = 0.12  # the most of the box's height or width that dark strips along its sides may take


def solid_core(box: np.ndarray) -> tuple[int, int, int, int] | None:
    """The box with sparse rows and columns cut off its sides -> (x, y, w, h) inside it, or None when what is cut is
    more than strips along the sides or the rest is still not solid."""
    y0, y1, x0, x1 = 0, box.shape[0], 0, box.shape[1]
    for _ in range(3):
        rows = box[y0:y1, x0:x1].mean(1) >= SOLID
        while y0 < y1 and not rows[0]:
            y0, rows = y0 + 1, rows[1:]
        while y1 > y0 and not rows[-1]:
            y1, rows = y1 - 1, rows[:-1]
        cols = box[y0:y1, x0:x1].mean(0) >= SOLID
        while x0 < x1 and not cols[0]:
            x0, cols = x0 + 1, cols[1:]
        while x1 > x0 and not cols[-1]:
            x1, cols = x1 - 1, cols[:-1]
    core = box[y0:y1, x0:x1]
    if y1 - y0 < (1 - STRIP) * box.shape[0] or x1 - x0 < (1 - STRIP) * box.shape[1]:
        return None
    if (core.mean(1) < SOLID).any() or (core.mean(0) < SOLID).any():
        return None
    return x0, y0, x1 - x0, y1 - y0


def detect(samples: list[np.ndarray]) -> dict:
    """samples - gray full-size frames; -> {"screen": [x, y, w, h], "people": [x, y, w, h] | None}"""
    H, W = samples[0].shape[:2]
    s = np.stack([cv2.resize(g, (W // STEP, H // STEP), interpolation=cv2.INTER_AREA) for g in samples])
    chrome = (s.max(0) < DARK) & (s.max(0).astype(int) - s.min(0) < 12)
    content = cv2.morphologyEx((~chrome).astype(np.uint8), cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    n, lab, st, _ = cv2.connectedComponentsWithStats(content)
    if n < 2:
        return {"screen": [0, 0, W, H], "people": None}
    j = 1 + int(np.argmax(st[1:, 4]))
    bx, by, bw, bh = st[j, :4]
    box = lab[by:by + bh, bx:bx + bw] == j
    hw, hh = W // STEP, H // STEP
    framed = bx > 0 and by > 0 and bx + bw < hw and by + bh < hh  # the dark meeting window on every side
    solid = not (box.mean(1) < SOLID).any() and not (box.mean(0) < SOLID).any()
    if bw * bh < 0.5 * content.size or not (solid or (framed and solid_core(box))):
        return {"screen": [0, 0, W, H], "people": None}
    x, y, w, h = (int(v) * STEP for v in st[j, :4])
    x, y, w, h = max(0, x), max(0, y), min(W - x, w), min(H - y, h)
    if w * h >= 0.9 * W * H:
        return {"screen": [0, 0, W, H], "people": None}
    rest = (~chrome).copy()
    rest[y // STEP:(y + h) // STEP, x // STEP:(x + w) // STEP] = False
    # a wide light strip at the frame edge (a desktop menu bar) means a meeting app on a desktop, not a recording
    m, _, rst, _ = cv2.connectedComponentsWithStats(rest.astype(np.uint8))
    for x0, y0, cw, ch, _ in rst[1:m]:
        if (cw >= 0.5 * hw and (y0 == 0 or y0 + ch >= hh)) or (ch >= 0.5 * hh and (x0 == 0 or x0 + cw >= hw)):
            return {"screen": [0, 0, W, H], "people": None}
    # tiles sit on one side of the shared screen; a name label in a corner must not stretch the box over the screen
    x0, y0, x1, y1 = x // STEP, y // STEP, (x + w) // STEP, (y + h) // STEP
    sides = [rest[:, x1:], rest[:, :x0], rest[y1:, :], rest[:y0, :]]
    offset = [(x1, 0), (0, 0), (0, y1), (0, 0)]
    k = int(np.argmax([s.sum() for s in sides]))
    ys, xs = np.nonzero(sides[k])
    xs, ys = xs + offset[k][0], ys + offset[k][1]
    people = [int(xs.min()) * STEP, int(ys.min()) * STEP, int(xs.max() - xs.min() + 1) * STEP, int(ys.max() - ys.min() + 1) * STEP] if len(xs) else None
    return {"screen": [x, y, w, h], "people": people}
