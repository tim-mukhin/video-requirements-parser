"""Speech: Whisper large-v3-turbo with per-word timings. Every utterance is Person1 here; the voices pass tells speakers apart.

VRP_ASR=mlx|faster-whisper picks the engine: mlx-whisper on Apple Silicon, faster-whisper (CTranslate2; CUDA when
present, else CPU; VRP_ASR_DEVICE=cpu forces the CPU) elsewhere. Greedy decoding (temperature 0) keeps the output
deterministic. Whisper invents phrases on silence and noise; such segments are dropped by its own signals: low word
probability or far too many words for the segment length. On digital silence (a screen recorder that writes an empty
track) or a single click it says "Thank you." with confidence, so the sound level is checked as well (a track whose
loudest second stays under -60 dBFS is not transcribed, a segment under -70 dBFS is dropped) and Whisper's stock
phrases are dropped when no other speech is within a few seconds.
"""
import os
import platform
import sys
from pathlib import Path

ENGINE = os.environ.get("VRP_ASR") or ("mlx" if sys.platform == "darwin" and platform.machine() == "arm64" else "faster-whisper")
MODEL = {"mlx": "mlx-community/whisper-large-v3-turbo", "faster-whisper": "large-v3-turbo"}
MIN_WORD_PROB = 0.3
MAX_WORDS_PER_SEC = 7
SILENT_DB = -70  # RMS of a segment, dBFS; far below any audible speech
SILENT_TRACK_DB = -60  # RMS of the loudest second of the track
STOCK = {"thank you", "thank you very much", "thanks", "thanks for watching", "thank you for watching", "you", "bye", "okay", "so"}
ALONE_MS = 5000


def hallucinated(seg: dict) -> bool:
    words = seg.get("words", [])
    if not words:
        return True
    prob = sum(w.get("probability", 0) for w in words) / len(words)
    dur = max(seg["end"] - seg["start"], 0.05)
    return prob < MIN_WORD_PROB or len(words) / dur > MAX_WORDS_PER_SEC


def _db(samples) -> float:
    import numpy as np

    return float(20 * np.log10(np.sqrt(np.mean(np.square(samples))) + 1e-12)) if len(samples) else -240.0


def _mlx(audio, lang: str | None) -> list[dict]:
    import mlx_whisper

    r = mlx_whisper.transcribe(audio, path_or_hf_repo=MODEL["mlx"], language=lang, word_timestamps=True, condition_on_previous_text=False, temperature=0.0)
    return r["segments"]


def _audio(video: Path):
    """16 kHz mono float samples through PyAV, no ffmpeg binary (faster_whisper.decode_audio breaks on PyAV 19)."""
    import av
    import numpy as np

    rs = av.AudioResampler(format="s16", layout="mono", rate=16000)
    with av.open(str(video)) as c:
        chunks = [f.to_ndarray() for frame in c.decode(audio=0) for f in rs.resample(frame)]
    chunks += [f.to_ndarray() for f in rs.resample(None)]
    return np.concatenate(chunks, axis=1).reshape(-1).astype(np.float32) / 32768.0


def _faster_whisper(audio, lang: str | None) -> list[dict]:
    from faster_whisper import WhisperModel

    model = WhisperModel(MODEL["faster-whisper"], device=os.environ.get("VRP_ASR_DEVICE", "auto"), compute_type="default")
    segs, _ = model.transcribe(audio, language=lang, beam_size=1, best_of=1, temperature=0.0, word_timestamps=True, condition_on_previous_text=False, vad_filter=False, multilingual=lang is None)
    return [{"start": s.start, "end": s.end, "text": s.text, "words": [{"word": w.word, "start": w.start, "end": w.end, "probability": w.probability} for w in s.words or []]} for s in segs]


def transcribe(video: Path, work: Path, lang: str | None) -> dict:
    """lang None: detect the language (faster-whisper per segment, so mixed speech keeps both languages)."""
    import av

    with av.open(str(video)) as c:
        if not any(s.type == "audio" for s in c.streams):  # screen recordings often have no sound at all
            return {"speakers": [], "utterances": [], "no_audio": True}
    audio = _audio(video)
    if max((_db(audio[i:i + 16000]) for i in range(0, len(audio), 16000)), default=-240.0) < SILENT_TRACK_DB:
        return {"speakers": [], "utterances": [], "silent": True}
    segments = _mlx(audio, lang) if ENGINE == "mlx" else _faster_whisper(audio, lang)
    utts = []
    for i, s in enumerate(segments):
        words = [{"w": w["word"].strip(), "start_ms": round(w["start"] * 1000), "end_ms": round(w["end"] * 1000)} for w in s.get("words", [])]
        text = s["text"].strip()
        if not text or hallucinated(s) or _db(audio[int(s["start"] * 16000):int(s["end"] * 16000)]) < SILENT_DB:
            continue
        utts.append({"id": f"u{i + 1:03d}", "speaker": "Person1", "start_ms": round(s["start"] * 1000), "end_ms": round(s["end"] * 1000), "text": text, "words": words})
    utts = [u for i, u in enumerate(utts) if not (stock(u["text"]) and alone(utts, i))]
    return {"speakers": [{"id": "Person1", "name": None, "tile": None}] if utts else [], "utterances": utts}


def stock(text: str) -> bool:
    return text.lower().strip(" .,!?") in STOCK


def alone(utts: list[dict], i: int) -> bool:
    u = utts[i]
    return not any(o is not u and o["start_ms"] < u["end_ms"] + ALONE_MS and o["end_ms"] > u["start_ms"] - ALONE_MS and not stock(o["text"]) for o in utts)
