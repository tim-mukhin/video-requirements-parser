"""Event timeline from evidence.json: lines for an agent (timeline.md) and a page with frames for a human (timeline.html).

Fully deterministic: the same facts give the same files. No model, assembly only.
"""
import html
import json
from pathlib import Path

import cv2

from .events import look_words, way
from .voices import label, summary

SHORT_MS = 1000  # appeared and disappeared faster than this - "flashed"
LABEL = {
    "appear": "APPEARED",
    "disappear": "DISAPPEARED",
    "text_change": "CHANGED",
    "visual_change": "ICON/COLOUR CHANGED",
    "screen_change": "SCREEN CHANGED",
    "window_change": "WINDOW TO FRONT",
    "click": "CLICK",
    "point": "HOVER",
    "key": "KEY",
    "type": "TYPED",
    "transient": "FOR A MOMENT",
    "move": "MOVED",
    "scroll": "SCROLLED",
    "drag": "DRAG",
    "flicker": "FLICKER",
}


SHAPE = {"hand": " (hand cursor)", "text": " (I-beam cursor)"}
NAMES = {"text": "I-beam"}  # the arrow is the default, not worth a word


def ts(ms: int) -> str:
    return f"{ms // 60000:02d}:{ms % 60000 / 1000:04.1f}"


def crops(evidence: dict, work: Path, pad: int = 16) -> None:
    """Cut-out of the event box from the frame after (for "disappeared" - from the frame before)."""
    out = work / "frames" / "crops"
    out.mkdir(parents=True, exist_ok=True)
    for f in out.glob("*.jpg"):
        f.unlink()
    cache: dict[str, object] = {}
    for e in evidence["events"]:
        if not e.get("bbox") or not e.get("evidence"):
            continue
        src = e["evidence"][0 if e["kind"] == "disappear" else -1]
        if src not in cache:
            cache[src] = cv2.imread(str(work / src))
        img = cache[src]
        if img is None:
            continue
        x, y, w, h = e["bbox"]
        H, W = img.shape[:2]
        x0, y0, x1, y1 = max(0, x - pad), max(0, y - pad), min(W, x + w + pad), min(H, y + h + pad)
        if x1 <= x0 or y1 <= y0:
            continue
        path = out / f"{e['id']}.jpg"
        cv2.imwrite(str(path), img[y0:y1, x0:x1], [cv2.IMWRITE_JPEG_QUALITY, 90])
        e["crop"] = path.relative_to(work).as_posix()


def rows(evidence: dict) -> list[dict]:
    """A timeline row: an utterance, or a moment when something happened on screen (events of one moment together)."""
    out = []
    for u in evidence["speech"]["utterances"]:
        out.append({"t": u["start_ms"], "kind": "speech", "who": label(u), "parts": u.get("parts", []), "text": u["text"], "end": u["end_ms"], "ids": [u["id"]]})
    moments: dict[int, list[dict]] = {}
    for e in evidence["events"]:
        moments.setdefault(e["t_ms"], []).append(e)
    for t, evs in moments.items():
        out.append({"t": t, "kind": "screen", "events": evs, "frame": next((e["evidence"][-1] for e in evs if e.get("evidence")), None), "ids": [e["id"] for e in evs]})
    return sorted(out, key=lambda r: (r["t"], r["kind"] != "screen"))


def span(e: dict) -> str:
    ms = e["end_ms"] - e["t_ms"]
    return "in one frame" if e.get("frames") == 1 else f"over {ms} ms" if ms < 1000 else f"over {ms / 1000:.1f} s"


def describe(e: dict) -> str:
    if e.get("edge"):
        return describe({**e, "edge": None}) + f' (its box reaches the {" and ".join(e["edge"])} edge of the screen: it may be cut off there, a guess)'
    lab = LABEL[e["kind"]]
    if e["kind"] == "flicker" and e["source"] == "cursor":
        shapes = " and ".join(NAMES.get(k, k) for k in e["cursor"])
        return (f'{lab} of the cursor: it switched between two shapes (tracked as {shapes}) {e["count"]} times {span(e)}, '
                f'{e["still"]} of them while it did not move')
    if e["kind"] == "flicker":
        what = f': "{e["text"]}"' if e.get("text") else ""
        return f'{lab}: the area at {e["bbox"]} went back to how it looked a moment before {e["count"]} times {span(e)}{what}'
    if e["kind"] == "type" and e.get("values"):
        seq = " → ".join(f'"{v}"' for v in e["values"])
        return f'{lab} (inferred: the text of one field changed in place {len(e["values"]) - 1} times {span(e)}, as OCR read it): {seq}'
    if e["kind"] in ("move", "scroll", "drag"):
        what = f'"{e["text"]}"' if e.get("text") else f"the area at {e['bbox']}"
        how = f'{way(*e["peak"])} and back {e["back_ms"]} ms later' if e.get("back") else f'{way(e["dx"], e["dy"])} {span(e)}'
        if e["kind"] == "scroll":
            return f'{lab}: content moved {how} (area {e["bbox"]}): {what}'
        if e["kind"] == "drag":
            onto = f' onto "{e["onto"]}"' if e.get("onto") else ""
            after = f'after the drop: {e["after"]}' if e.get("after") else "nothing changed on screen within 1.5 s after the drop"
            return (f'{lab} (inferred: the cursor moved and the content under it followed): {what} from {e.get("at")} to {e.get("to")}{onto}, '
                    f'{how}; {after}')
        if e.get("from"):
            return f'{lab} {how}, from {e["from"]} to {e["bbox"]}: {what}'
        return f'{lab} {how}: {what}' + (f" (area {e['bbox']})" if e.get("text") else "")
    text = (e.get("text") or "").strip()
    if e["kind"] == "appear" and e.get("end_ms") and e["end_ms"] - e["t_ms"] < SHORT_MS:
        return f'FLASHED for {(e["end_ms"] - e["t_ms"]) / 1000:.1f} s: "{text}"'
    if e["kind"] == "appear" and e.get("end_ms"):
        return f'{lab} for {(e["end_ms"] - e["t_ms"]) / 1000:.1f} s: "{text}"'
    if e["kind"] == "transient":
        n = e.get("frames", 1)
        what = f'"{text}"' if text else f"the area at {e['bbox']}"
        return f'SHOWN FOR {n} FRAME{"S" if n > 1 else ""} ({e["end_ms"] - e["t_ms"]} ms) between two changes: {what}'
    if e["kind"] == "text_change":
        return f'{lab}: "{e.get("before", "")}" → "{e.get("after", text)}"'
    if e["kind"] == "screen_change":
        return f"{lab}: {text[:300]}"
    if e["kind"] == "visual_change":
        how = look_words(e.get("look"))
        where = f" just {e['beside']}" if e.get("beside") else ""
        return (f'{lab} in: "{text}"' if text else f"{lab} at {e['bbox']}{where}") + (f" ({how})" if how else "")
    if e["kind"] == "point" and e.get("reaction"):
        return describe({**e, "reaction": None}) + f" - the element under it: {e['reaction']}"
    if e["kind"] in ("click", "point"):
        lab += SHAPE.get(e.get("cursor"), "")
        if not text:
            return f"{lab} at {e.get('at')}"
    if e["kind"] == "point" and e.get("end_ms"):
        return f'{lab} for {(e["end_ms"] - e["t_ms"]) / 1000:.1f} s: "{text}"'
    return f'{lab}: "{text}"'


def link_text(ln: dict) -> str:
    rel = {"click": "clicked", "point": "pointed at", "focus": "brought to front", "mentions": "refers to"}[ln["relation"]]
    tgt = (f'"{ln["target"]["text"]}"' if ln["target"]["text"] else f"the element at {ln['target']['bbox']}") if ln["target"] else "nothing on screen (unresolved)"
    return f'↳ "{ln["phrase"]}" {rel} {tgt}'


CHECK = {"unmentioned": "ERROR NOBODY MENTIONS", "revert": "WENT BACK BY ITSELF", "covered": "CHANGED BEHIND THE FRONT WINDOW", "claim": "CLAIM NOT SHOWN"}


def input_line(evidence: dict) -> list[str]:
    """What the video lets us see of the user's own actions: no CLICK before a change is not "it happened by itself"."""
    i = evidence.get("input")
    if not i:
        return []
    unseen = ("A change with no CLICK or TAP right before it was still caused by something: most likely a click, tap or key "
              "the video does not show, not the app acting by itself.")
    device = f" Looks like a phone or tablet ({i['touch_screen']}), a guess." if i.get("touch_screen") else ""
    if i["cursor_share"] == 0 and not i["touch"]:
        return [f"User input: no mouse cursor and no touch marks are visible in this video, so clicks, taps and keys are not seen.{device} {unseen}"]
    if i["cursor_share"] == 0:
        return [f"User input: no mouse cursor; {i['touch']} taps are seen as touch marks, but only where the recorder draws them.{device} {unseen}"]
    lost = ", ".join(f"{ts(a)}-{ts(b)}" for a, b in i["cursor_lost"][:6])
    return [f"User input: the cursor is followed through {i['cursor_share']:.0%} of the video"
            + (f"; it is not found {lost}, and clicks there are not seen" if lost else "")
            + ". Clicks are inferred (the cursor stopped, then the screen reacted); keys are not seen."]


def live_spans(evidence: dict) -> list[list]:
    """[start_ms, end_ms, boxes]: runs of live video on the shared screen, gaps under 5 s joined."""
    spans: list[list] = []
    track = evidence.get("live") or []
    for (t, boxes), nxt in zip(track, [*track[1:], [evidence["video"]["duration_ms"], []]]):
        if not boxes:
            continue
        if spans and t - spans[-1][1] < 5000:
            spans[-1][1], spans[-1][2] = nxt[0], spans[-1][2] + boxes
        else:
            spans.append([t, nxt[0], list(boxes)])
    return spans


def regions_line(evidence: dict) -> list[str]:
    """What part of a meeting recording was read: the shared screen without the tiles, and live video left out of it."""
    reg = {r["id"]: r["bbox"] for r in evidence.get("regions", [])}
    if "people" not in reg:
        return []
    line = f"Meeting recording: only the shared screen at {reg['screen']} is read; the participant tiles at {reg['people']} are left out."
    if spans := live_spans(evidence):
        def around(bs):
            x0, y0 = min(b[0] for b in bs), min(b[1] for b in bs)
            return [x0, y0, max(b[0] + b[2] for b in bs) - x0, max(b[1] + b[3] for b in bs) - y0]
        shown = ", ".join(f"{ts(a)}-{ts(b)} at {around(bs)}" for a, b, bs in spans[:6]) + (f" and {len(spans) - 6} more" if len(spans) > 6 else "")
        line += f" Live video on the shared screen (a meeting window on top of it) is left out too, with its text and changes: {shown}."
    return [line]


def render_md(evidence: dict, title: str) -> str:
    v = evidence["video"]
    lines = [
        f"# {title}",
        "",
        f"Video `{v['file']}`, {v['width']}×{v['height']}, {v['duration_ms'] / 1000:.1f} s. "
        f"Screen states: {len(evidence['screens'])}, events: {len(evidence['events'])}, utterances: {len(evidence['speech']['utterances'])}.",
        "Time is from the start of the video. Square brackets hold event ids from evidence.json, then the evidence frame;"
        " \"moment\" is a strip of every frame around a short event, cropped to it and enlarged.",
        *(["The video has no audio track: nothing was said, every fact comes from the screen."] if evidence["speech"].get("no_audio") else []),
        *(["The audio track is silent: nothing was said, every fact comes from the screen."] if evidence["speech"].get("silent") else []),
        *(["No screen state: the picture never stood still (a camera filming a screen, or constant motion), so there is no screen text or events; look at the frames."] if not evidence["screens"] else []),
        *input_line(evidence),
        *regions_line(evidence),
        "",
    ]
    if evidence.get("checks"):
        lines += ["## Cross-checks", "", "Facts that show only when speech, screen and windows are put side by side.", ""]
        lines += [f'{ts(c["t_ms"])}  {CHECK[c["kind"]]}: {c["text"]}  [{", ".join(c["refs"])}]' for c in evidence["checks"]]
        lines.append("")
    if voices := summary(evidence):
        lines += ["## Voices", "", "Voice ids come from the sound (diarization); tiles and names are facts with their source, not a verdict.", ""]
        lines += voices + [""]
    lines += ["## Timeline", ""]
    by_utt: dict[str, list[dict]] = {}
    for ln in evidence.get("links", []):
        by_utt.setdefault(ln["utterance"], []).append(ln)
    for r in rows(evidence):
        if r["kind"] == "speech":
            lines.append(f'{ts(r["t"])}  SAID {r["who"]}: "{r["text"]}"  [{r["ids"][0]}]')
            for pt in r["parts"]:
                lines.append(f'         ↳ {pt["voice"] or "unknown"} from {ts(pt["start_ms"])}: "{pt["text"]}"')
            for ln in by_utt.get(r["ids"][0], []):
                lines.append(f'         {link_text(ln)}')
            continue
        evs = r["events"]
        gone = [e for e in evs if e["kind"] == "disappear"]
        rest = [e for e in evs if e["kind"] != "disappear"]
        frame = f"  frame {r['frame']}" if r["frame"] else ""
        first = True
        for e in rest:
            lines.append(f"{ts(r['t']) if first else ' ' * 7}  {describe(e)}  [{e['id']}]{frame if first else ''}" + (f"  moment {e['moment']}" if e.get("moment") else ""))
            first = False
        if gone:
            names = ", ".join(f'"{(e.get("text") or "").strip()}"' for e in gone[:12]) + (f" and {len(gone) - 12} more" if len(gone) > 12 else "")
            lines.append(f"{ts(r['t']) if first else ' ' * 7}  DISAPPEARED: {names}  [{gone[0]['id']}…{gone[-1]['id']}]{frame if first else ''}")
    if evidence.get("slides"):
        lines += ["", "## Slides on screen", ""]
        for sl in evidence["slides"]:
            lines.append(f'{ts(sl["start_ms"])}-{ts(sl["end_ms"])}  slide {sl["index"]}: "{sl["title"]}"')
    for a in evidence.get("attachments") or []:
        lines += ["", f'## Attached file {a["file"]} ({a["pages"]} pages)', ""]
        if not a["differs_from_screen"]:
            lines.append("Says the same as the slides that were shown.")
        for d in a["differs_from_screen"]:
            lines.append(f'Slide {d["index"]} differs. On screen, not in the file: {", ".join(d["not_in_file"]) or "-"}. In the file, not on screen: {", ".join(d["not_on_screen"]) or "-"}.')
    lines += ["", "## Screen states", ""]
    for s in evidence["screens"]:
        top = " | ".join(b["text"] for b in sorted(s["texts"], key=lambda b: (b["bbox"][1], b["bbox"][0]))[:6])
        lines.append(f"{s['id']}  {ts(s['start_ms'])}-{ts(s['end_ms'])}  frame {s['frame']}  {top}")
    return "\n".join(lines) + "\n"


# The page for a human: the recording cut into blocks of a readable length, what was said on the left and what the
# screen showed on the right, side by side. Small events (colour, hover, flicker) stay folded inside each block.
IMPORTANT = {"appear", "text_change", "click", "key", "type", "transient", "scroll", "drag", "window_change"}
PALETTE = ["#f59e0b", "#38bdf8", "#a78bfa", "#34d399", "#f472b6", "#fb7185", "#facc15", "#2dd4bf"]


def clock(ms: int) -> str:
    return f"{ms // 60000:02d}:{ms // 1000 % 60:02d}"


def readable(t: str) -> bool:
    return len(t) >= 12 and len(t.split()) >= 2 and sum(c.isalpha() for c in t) >= 0.6 * len(t)


def common_lines(evidence: dict) -> set[str]:
    """Lines on more than half of the screen states: a caption or app chrome that stays put says nothing about a block."""
    states = [s for s in evidence["screens"] if s.get("frame")]
    seen: dict[str, int] = {}
    for s in states:
        for t in {b["text"].strip() for b in s["texts"]}:
            seen[t] = seen.get(t, 0) + 1
    return {t for t, n in seen.items() if n > len(states) / 2} if len(states) >= 4 else set()


def headline(state: dict | None, common: set[str] = frozenset()) -> str:
    """The two biggest readable lines of a screen state (headings are set larger), top to bottom."""
    if not state:
        return ""
    good = [b for b in state["texts"] if readable(b["text"].strip())]
    good = [b for b in good if b["text"].strip() not in common] or good
    big = sorted(sorted(good, key=lambda b: -b["bbox"][3])[:2], key=lambda b: b["bbox"][1])
    return " · ".join(b["text"].strip()[:90] for b in big)


def blocks(evidence: dict) -> list[dict]:
    """Cut the recording at screen changes or speech pauses into blocks of 1/40 of its length (4-30 s) up to 4 times that."""
    dur = evidence["video"]["duration_ms"]
    lo = min(30000, max(4000, dur // 40))
    hi = 4 * lo
    utts = evidence["speech"]["utterances"]
    changes = sorted({e["t_ms"] for e in evidence["events"] if e["kind"] in ("screen_change", "window_change")})
    gaps = [(b["start_ms"] - a["end_ms"], (a["end_ms"] + b["start_ms"]) // 2) for a, b in zip(utts, utts[1:]) if b["start_ms"] - a["end_ms"] >= 1000]
    cuts = [0]
    while dur - cuts[-1] > lo * 3 // 2:
        a, b = cuts[-1] + lo, min(cuts[-1] + hi, dur - lo // 2)
        c = next((t for t in changes if a <= t <= b), None)
        if c is None:
            c = max(((g, m) for g, m in gaps if a <= m <= b), default=(0, b))[1]
        cuts.append(c)
    out = []
    for s, e in zip(cuts, [*cuts[1:], dur]):
        seen = sorted(((min(e, x["end_ms"]) - max(s, x["start_ms"]), x) for x in evidence["screens"] if x.get("frame") and x["start_ms"] < e and x["end_ms"] > s),
                      key=lambda p: -p[0])
        main = seen[0][1] if seen else max((x for x in evidence["screens"] if x.get("frame") and x["start_ms"] < s), key=lambda x: x["start_ms"], default=None)
        more = sorted((x for o, x in seen[1:] if o >= max(2500, (e - s) * 0.12)), key=lambda x: x["start_ms"])[:3]
        out.append({
            "start": s, "end": e, "main": main, "more": more,
            "utts": [u for u in utts if s <= u["start_ms"] < e],
            "events": [x for x in evidence["events"] if s <= x["t_ms"] < e],
            "checks": [c for c in evidence.get("checks", []) if s <= c["t_ms"] < e],
        })
    return out


CSS = """
*{box-sizing:border-box} html,body{height:100%} body{margin:0;font:14px/1.5 -apple-system,Inter,sans-serif;background:#0f1115;color:#e5e7eb;display:flex;flex-direction:column}
header{padding:12px 20px 8px;border-bottom:1px solid #262a33;display:flex;flex-wrap:wrap;gap:6px 18px;align-items:baseline}
header h1{margin:0;font-size:18px} header .meta{color:#9ca3af;font-size:12px} header .opts{margin-left:auto;display:flex;gap:14px}
label{color:#9ca3af;font-size:12px;cursor:pointer;user-select:none}
#ov{padding:8px 20px 10px;border-bottom:1px solid #262a33;display:grid;grid-template-columns:110px 1fr;gap:3px 10px;font-size:11px;color:#9ca3af}
#ov .lane{position:relative;height:14px;background:#171a21;border-radius:3px;cursor:pointer}
#ov .lane i{position:absolute;top:0;bottom:0;border-radius:2px} #ov .lane i.tick{width:2px;background:#93c5fd}
#ov .lane i.seg{border-right:1px solid #0f1115} #ov .lane i.seg:nth-child(odd){background:#334155} #ov .lane i.seg:nth-child(even){background:#475569}
#ov .lane i.seg.on{background:#2563eb} #ov .lane i.live{background:repeating-linear-gradient(45deg,#4b5563 0 4px,#1f2937 4px 8px)}
#ov .lane i.click{width:2px;background:#22d3ee} #ov .play{position:absolute;top:-2px;bottom:-2px;width:2px;background:#ef4444;pointer-events:none}
main{flex:1;min-height:0;display:grid;grid-template-columns:minmax(340px,32%) 1fr}
#side{padding:14px;border-right:1px solid #262a33;display:flex;flex-direction:column;min-height:0} video{width:100%;border-radius:8px;background:#000;flex:none}
#legend{margin:10px 0 0;font-size:12px;color:#9ca3af;flex:none;max-height:40%;overflow:auto} #legend div{margin:2px 0} #legend summary{font-size:12px;text-transform:uppercase;letter-spacing:.05em;color:#6b7280}
#toc{flex:1;min-height:0;overflow:auto;margin-top:10px;border-top:1px solid #262a33} .dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:6px}
#toc h3,#legend h3{font-size:12px;text-transform:uppercase;letter-spacing:.05em;color:#6b7280;margin:14px 0 6px}
#toc a{display:grid;grid-template-columns:44px 1fr;gap:6px;padding:3px 6px;border-radius:5px;color:#cbd5e1;text-decoration:none;font-size:12px;cursor:pointer}
#toc a:hover{background:#171a21} #toc a.on{background:#1e293b;color:#fff} #toc a span{color:#60a5fa;font-variant-numeric:tabular-nums}
#blocks{overflow:auto;padding:0 18px 80vh}
.cols{position:sticky;top:0;z-index:2;display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.1fr);gap:22px;padding:10px 0 6px;background:#0f1115;border-bottom:1px solid #262a33;
 font-size:11px;text-transform:uppercase;letter-spacing:.06em;color:#6b7280}
.blk{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.1fr);gap:6px 22px;padding:14px 0 16px;border-bottom:1px solid #1f2430;scroll-margin-top:34px}
.blk.on .bh{color:#fff} .blk.on .bh b{background:#2563eb}
body.mute .said,body.mute .cols>div:first-child{display:none} body.mute .blk,body.mute .cols{grid-template-columns:minmax(0,1fr)} body.mute .seen>.shot{max-width:900px}
.bh{grid-column:1/-1;display:flex;gap:10px;align-items:baseline;color:#9ca3af;font-size:12px;cursor:pointer}
.bh b{font-variant-numeric:tabular-nums;color:#e5e7eb;background:#1e293b;padding:1px 8px;border-radius:5px;font-weight:600}
.said p{margin:0 0 8px} .said .u{cursor:pointer;border-radius:4px;padding:1px 0} .said .u:hover{background:#1f2430} .said .u.on{background:#1e3a5f;color:#fff}
.said .who{font-weight:600;margin-right:6px;font-size:12px} .said .tt{color:#6b7280;font-size:11px;margin-right:6px;font-variant-numeric:tabular-nums}
.quiet{color:#4b5563;font-style:italic;font-size:12px}
.shot{position:relative;overflow:hidden;border-radius:6px;border:1px solid #374151;cursor:pointer;background:#000} .shot img{display:block;width:100%}
.shot.cut img{position:absolute;max-width:none}
.thumbs{display:flex;gap:6px;margin-top:6px} .thumbs>div{flex:1;min-width:0;font-size:11px;color:#6b7280;cursor:pointer}
.check{background:#3f1d1d;border:1px solid #7f1d1d;color:#fecaca;border-radius:6px;padding:4px 8px;margin:0 0 6px;font-size:12px;cursor:pointer}
.chips{margin-top:6px;display:flex;flex-wrap:wrap;gap:4px} .chip{font-size:11px;padding:0 6px;border-radius:9px;background:#1f2937;color:#9ca3af}
details{margin-top:6px} summary{font-size:12px;color:#9ca3af;cursor:pointer}
.ev{display:grid;grid-template-columns:44px auto;gap:6px;font-size:12px;padding:2px 4px;border-radius:4px;cursor:pointer;align-items:baseline} .ev:hover{background:#171a21}
.ev .tt{color:#60a5fa;font-variant-numeric:tabular-nums} .ev.minor{color:#6b7280} body:not(.all) .ev.minor{display:none}
.ev .crops{grid-column:2;display:flex;flex-wrap:wrap;gap:4px} .ev .crops img{max-height:70px;max-width:280px;border-radius:3px;border:1px solid #374151}
.b{display:inline-block;font-size:10px;font-weight:700;padding:0 5px;border-radius:4px;margin-right:6px;background:#374151;color:#e5e7eb}
.b.appear{background:#065f46} .b.visual_change{background:#4c1d95} .b.click,.b.point{background:#0e7490} .b.flash{background:#b91c1c} .b.disappear{background:#374151}
.b.text_change{background:#92400e} .b.screen_change,.b.window_change{background:#1d4ed8} .b.type,.b.key{background:#9d174d}
"""

JS = """
const v=document.querySelector('video'),auto=document.getElementById('auto'),dur=+document.body.dataset.dur;
const blk=[...document.querySelectorAll('section.blk')],us=[...document.querySelectorAll('.said .u')],toc=[...document.querySelectorAll('#toc a')],
 lane=[...document.querySelectorAll('#ov i.seg')],play=[...document.querySelectorAll('#ov .play')];
document.getElementById('all').addEventListener('change',e=>document.body.classList.toggle('all',e.target.checked));
document.getElementById('open').addEventListener('change',e=>document.querySelectorAll('.seen details').forEach(d=>d.open=e.target.checked));
document.addEventListener('click',e=>{if(e.target.closest('summary,label,input,video'))return;
 const l=e.target.closest('.lane');if(l){const r=l.getBoundingClientRect();v.currentTime=(e.clientX-r.left)/r.width*dur/1000;v.play();return;}
 const r=e.target.closest('[data-t]');if(r){v.currentTime=r.dataset.t/1000;v.play();}});
let lastU=null,lastB=null,tgt=null,jump=true,fAt=0;
const box=document.getElementById('blocks');
const last=(xs,t)=>{let c=null;for(const x of xs){if(+x.dataset.t<=t)c=x;else break;}return c;};
const away=x=>{const r=x.getBoundingClientRect(),q=box.getBoundingClientRect();return r.bottom<q.top+40||r.top>q.bottom-40;};
const follow=()=>{if(!auto.checked||!tgt)return;tgt.scrollIntoView({block:tgt.classList.contains('u')?'center':'start',behavior:jump?'auto':'smooth'});jump=false;fAt=performance.now();};
v.addEventListener('seeking',()=>{jump=true;});
// lazy images above the target grow as they load and push it away; put it back while the jump is fresh
box.addEventListener('load',e=>{if(e.target.tagName==='IMG'&&tgt&&performance.now()-fAt<4000&&away(tgt)){jump=true;follow();}},true);
v.addEventListener('timeupdate',()=>{const t=v.currentTime*1000;play.forEach(p=>p.style.left=(t/dur*100)+'%');
 const b=last(blk,t),i=blk.indexOf(b),u=last(us,t),uo=u&&t<+u.dataset.end+1500?u:null;
 blk.forEach((x,k)=>x.classList.toggle('on',k===i));toc.forEach((x,k)=>x.classList.toggle('on',k===i));lane.forEach((x,k)=>x.classList.toggle('on',k===i));
 us.forEach(x=>x.classList.toggle('on',x===uo));
 if(b&&b!==lastB){toc[i].scrollIntoView({block:'nearest'});if(!uo){tgt=b;follow();}}
 if(uo&&uo!==lastU){tgt=uo;follow();}
 lastB=b;lastU=uo||lastU;});
"""


def render_html(evidence: dict, title: str, video_src: str) -> str:
    esc = html.escape
    v = evidence["video"]
    dur = max(1, v["duration_ms"])
    reg = {r["id"]: r["bbox"] for r in evidence.get("regions", [])}
    meeting = "people" in reg
    screen = reg.get("screen") if meeting else None
    voices = [s["id"] for s in evidence["speech"].get("speakers", []) if "seconds" in s]
    for u in evidence["speech"]["utterances"]:
        for w in [u["speaker"], *(p["voice"] or "unknown" for p in u.get("parts", []))]:
            if w not in voices:
                voices.append(w)
    color = {w: PALETTE[i % len(PALETTE)] for i, w in enumerate(voices)}
    pct = lambda ms: f"{ms / dur * 100:.3f}%"  # noqa: E731
    by_utt: dict[str, list[dict]] = {}
    for ln in evidence.get("links", []):
        by_utt.setdefault(ln["utterance"], []).append(ln)
    bl = blocks(evidence)
    common = common_lines(evidence)
    hl = lambda s: headline(s, common)  # noqa: E731

    def who(w: str) -> str:
        return f'<span class="who" style="color:{color.get(w, "#9ca3af")}">{esc(w)}</span>'

    def said(b: dict) -> str:
        """One paragraph per turn: utterances of one voice in a row, less than 3 s apart; each stays clickable."""
        turns: list[list[dict]] = []
        for u in b["utts"]:
            if turns and not u.get("parts") and not turns[-1][-1].get("parts") and u["speaker"] == turns[-1][-1]["speaker"] \
                    and u["start_ms"] - turns[-1][-1]["end_ms"] < 3000:
                turns[-1].append(u)
            else:
                turns.append([u])
        out = []
        for turn in turns:
            spans = []
            for u in turn:
                tip = "\n".join([u["id"] + " · " + label(u), *(link_text(ln) for ln in by_utt.get(u["id"], []) if ln["target"])])
                pieces = u.get("parts") or [{"voice": u["speaker"], "text": u["text"]}]
                body = " ".join((who(p["voice"] or "unknown") if len(pieces) > 1 else "") + esc(p["text"]) for p in pieces)
                spans.append(f'<span class="u" data-t="{u["start_ms"]}" data-end="{u["end_ms"]}" title="{esc(tip)}">{body}</span>')
            first = turn[0]
            head = "" if first.get("parts") else who(first["speaker"])
            out.append(f'<p><span class="tt">{clock(first["start_ms"])}</span>{head}{" ".join(spans)}</p>')
        return "".join(out) or '<div class="quiet">nothing said</div>'

    def event_rows(evs: list[dict]) -> str:
        rows_, gone = [], {}
        for e in evs:
            if e["kind"] == "disappear":
                gone.setdefault(e["t_ms"], []).append(e)
                continue
            flash = e["kind"] == "appear" and e.get("end_ms") and e["end_ms"] - e["t_ms"] < SHORT_MS
            cls = "flash" if flash else e["kind"]
            minor = "" if e["kind"] in IMPORTANT else " minor"
            img = e.get("moment") or (e.get("crop") if not minor else None)
            crops_ = f'<div class="crops"><img src="{esc(img)}" loading=lazy></div>' if img else ""
            rows_.append((e["t_ms"], f'<div class="ev{minor}" data-t="{e["t_ms"]}" title="{e["id"]}"><span class="tt">{clock(e["t_ms"])}</span>'
                                     f'<span><span class="b {cls}">{"FLASHED" if flash else LABEL[e["kind"]]}</span>{esc(body_of(e)[:300])}</span>{crops_}</div>'))
        for t, g in gone.items():
            names = ", ".join((e.get("text") or "").strip() for e in g[:10]) + (" …" if len(g) > 10 else "")
            rows_.append((t, f'<div class="ev minor" data-t="{t}"><span class="tt">{clock(t)}</span><span><span class="b disappear">DISAPPEARED</span>{esc(names)}</span></div>'))
        return "".join(r for _, r in sorted(rows_, key=lambda p: p[0]))

    def shot(frame: str, t: int, tip: str = "") -> str:
        """The frame cut to the shared screen of a meeting recording (the tiles are not what people look at)."""
        img = f'<img src="{esc(frame)}" loading=lazy>'
        if not screen:
            return f'<div class="shot" data-t="{t}" title="{esc(tip)}">{img}</div>'
        x, y, w, h = screen
        style = f"width:{v['width'] / w * 100:.2f}%;left:{-x / w * 100:.2f}%;top:{-y / h * 100:.2f}%"
        return f'<div class="shot cut" style="aspect-ratio:{w}/{h}" data-t="{t}" title="{esc(tip)}">{img.replace("<img ", f'<img style="{style}" ')}</div>'

    def body_of(e: dict) -> str:
        """The description without its leading label, which the badge already shows."""
        d = describe(e)
        for lab in sorted({LABEL[e["kind"]], "FLASHED"}, key=len, reverse=True):
            if d.startswith(lab):
                return d[len(lab):].lstrip(" :") or d
        return d

    def seen(b: dict) -> str:
        out = "".join(f'<div class="check" data-t="{c["t_ms"]}">{clock(c["t_ms"])} · <b>{CHECK[c["kind"]]}</b> {esc(c["text"])}</div>' for c in b["checks"])
        m = b["main"]
        if m:
            if m["end_ms"] <= b["start"]:
                out += f'<div class="quiet">no stable screen here; the last one, from {clock(m["start_ms"])}:</div>'
            out += shot(m["frame"], max(b["start"], m["start_ms"]), f'{m["id"]} · {clock(m["start_ms"])}-{clock(m["end_ms"])}')
        if b["more"]:
            out += '<div class="thumbs">' + "".join(
                f'<div>{shot(x["frame"], x["start_ms"], x["id"])}{clock(x["start_ms"])}</div>' for x in b["more"]) + "</div>"
        evs = b["events"]
        if evs:
            counts: dict[str, int] = {}
            for e in evs:
                if e["kind"] in IMPORTANT:
                    counts[LABEL[e["kind"]].lower()] = counts.get(LABEL[e["kind"]].lower(), 0) + 1
            minor = sum(e["kind"] not in IMPORTANT for e in evs)
            chips = "".join(f'<span class="chip">{n} {esc(k)}</span>' for k, n in counts.items()) + (f'<span class="chip">{minor} minor</span>' if minor else "")
            out += f'<details{"" if meeting else " open"}><summary>{len(evs)} screen events</summary><div class="chips">{chips}</div>{event_rows(evs)}</details>'
        return out or '<div class="quiet">no screen</div>'

    blocks_html = "".join(
        f'<section class="blk" data-t="{b["start"]}"><div class="bh" data-t="{b["start"]}"><b>{clock(b["start"])}-{clock(b["end"])}</b>{esc(hl(b["main"]))}</div>'
        f'<div class="said">{said(b)}</div><div class="seen">{seen(b)}</div></section>'
        for b in bl
    )
    toc = "".join(f'<a data-t="{b["start"]}"><span>{clock(b["start"])}</span>{esc(hl(b["main"]) or "-")}</a>' for b in bl)

    lanes = []
    for w in voices:
        bars = "".join(
            f'<i style="left:{pct(p["start_ms"])};width:{pct(max(300, p["end_ms"] - p["start_ms"]))};background:{color[w]}"></i>'
            for u in evidence["speech"]["utterances"]
            for p in (u.get("parts") or [{"voice": u["speaker"], "start_ms": u["start_ms"], "end_ms": u["end_ms"]}])
            if (p["voice"] or "unknown") == w
        )
        lanes.append((w, bars))
    lanes.append(("screen blocks", "".join(f'<i class="seg" style="left:{pct(b["start"])};width:{pct(b["end"] - b["start"])}" title="{esc(hl(b["main"]))}"></i>' for b in bl)))
    acts = [e for e in evidence["events"] if e["kind"] in ("click", "type", "key", "drag")]
    if acts:
        lanes.append(("clicks, keys", "".join(f'<i class="click" style="left:{pct(e["t_ms"])}"></i>' for e in acts)))
    if spans := live_spans(evidence):
        lanes.append(("live video, not read", "".join(f'<i class="live" style="left:{pct(a)};width:{pct(b - a)}"></i>' for a, b, _ in spans)))
    ov = "".join(f'<div>{esc(n)}</div><div class="lane">{bars}<div class="play"></div></div>' for n, bars in lanes)

    legend = "".join(f'<div><span class="dot" style="background:{color.get(s.split(":")[0], "#9ca3af")}"></span>{esc(s)}</div>' for s in summary(evidence))
    notes = "".join(f"<div>{esc(x)}</div>" for x in [*input_line(evidence), *regions_line(evidence)])
    if evidence.get("slides"):
        notes += "<h3>Slides on screen</h3>" + "".join(f'<div data-t="{sl["start_ms"]}">{clock(sl["start_ms"])}-{clock(sl["end_ms"])} · slide {sl["index"]}: {esc(sl["title"])}</div>' for sl in evidence["slides"])
    for a in evidence.get("attachments") or []:
        notes += f'<h3>{esc(a["file"])}</h3>' + ("".join(
            f'<div>Slide {d["index"]} differs. On screen, not in the file: {esc(", ".join(d["not_in_file"]) or "-")}. In the file, not on screen: {esc(", ".join(d["not_on_screen"]) or "-")}.</div>'
            for d in a["differs_from_screen"]) or "<div>Says the same as the slides that were shown.</div>")
    meta = (f"{v['width']}×{v['height']} · {clock(v['duration_ms'])} · {len(bl)} blocks · states {len(evidence['screens'])} · "
            f"events {len(evidence['events'])} · utterances {len(evidence['speech']['utterances'])}")
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{esc(title)}</title><style>{CSS}</style></head><body data-dur="{dur}"{"" if evidence["speech"]["utterances"] else ' class="mute"'}>
<header><h1>{esc(title)}</h1><span class="meta">{meta}</span><span class="opts"><label><input type="checkbox" id="auto" checked> follow the video</label>
<label><input type="checkbox" id="open"{"" if meeting else " checked"}> open screen events</label><label><input type="checkbox" id="all"> show small changes (colour, hover, flicker)</label></span></header>
<div id="ov">{ov}</div>
<main><div id="side"><video src="{esc(video_src)}" controls></video><details id="legend"><summary>Voices and notes</summary>{legend or "<div>no speech</div>"}{notes}</details><div id="toc"><h3>Blocks</h3>{toc}</div></div>
<div id="blocks"><div class="cols"><div>Said</div><div>On screen</div></div>{blocks_html}</div></main>
<script>{JS}</script><script type="application/json" id="evidence">{json.dumps(evidence, ensure_ascii=False).replace("</", "<\\/")}</script></body></html>
"""
