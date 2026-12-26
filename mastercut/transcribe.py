#!/usr/bin/env python
"""One transcriber for the whole studio: faster-whisper, large-v3-turbo, on the GPU when it can.

    from transcribe import transcribe
    r = transcribe("clip.wav")           # {"text", "language", "segments": [{"start","end","text","words":[...]}]}
    words = [w for s in r["segments"] for w in s["words"]]   # {"word", "start", "end"}

Uses CUDA (float16) by default on an NVIDIA card and falls back to the CPU (int8) if CUDA isn't available.
Force one with STUDIO_WHISPER_DEVICE=cpu|cuda. The model downloads once on first use (about 1.6 GB).
Raises ImportError when faster-whisper isn't installed, so callers can skip transcript checks instead of crashing.

    python mastercut/transcribe.py clip.mp4 [--json]
    python mastercut/transcribe.py voice.wav --ad <ad>    # saves the word timings for that ad's automatic captions
"""
from __future__ import annotations

import os
import sys

MODEL = "large-v3-turbo"
_cache: dict = {}


_broken: set = set()  # devices that loaded but failed at run time (e.g. cublas64_12.dll missing)


def _model():
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        raise ImportError("faster-whisper not installed: pip install faster-whisper")
    want = os.environ.get("STUDIO_WHISPER_DEVICE")
    for device in ([want] if want else ["cuda", "cpu"]):
        if device in _broken:
            continue
        if device in _cache:
            return _cache[device], device
        try:
            m = WhisperModel(MODEL, device=device, compute_type="float16" if device == "cuda" else "int8")
            _cache[device] = m
            return m, device
        except Exception as e:  # no CUDA / cuDNN → try the CPU
            last = e
    raise last


def transcribe(path, language: str | None = "en", word_timestamps: bool = True,
               condition_on_previous_text: bool = True) -> dict:
    while True:
        model, device = _model()
        try:
            segs, info = model.transcribe(str(path), language=language, word_timestamps=word_timestamps,
                                          vad_filter=False, condition_on_previous_text=condition_on_previous_text)
            out = [{"start": s.start, "end": s.end, "text": s.text,
                    "words": [{"word": w.word, "start": w.start, "end": w.end} for w in (s.words or [])]} for s in segs]
            return {"text": "".join(s["text"] for s in out), "language": info.language, "segments": out}
        except RuntimeError as e:
            # CUDA can load and still fail on the first encode when a CUDA DLL is missing; retry on the CPU.
            if device == "cpu" or os.environ.get("STUDIO_WHISPER_DEVICE") or not any(
                    k in str(e).lower() for k in ("cuda", "cublas", "cudnn", ".dll", "lib")):
                raise
            print(f"transcribe: CUDA failed ({str(e)[:80]}); using the CPU", file=sys.stderr)
            _broken.add(device)
            _cache.pop(device, None)


if __name__ == "__main__":
    import argparse
    import json
    ap = argparse.ArgumentParser(description="Transcribe a clip with faster-whisper (word timings).")
    ap.add_argument("clip")
    ap.add_argument("--json", action="store_true", help="also write <clip>.json")
    ap.add_argument("--language", default="en", help="language code, or 'auto'")
    ap.add_argument("--ad", help="an ad (number, #tag or folder): save the word timings for its automatic captions")
    a = ap.parse_args()
    r = transcribe(a.clip, language=None if a.language == "auto" else a.language)
    for s in r["segments"]:
        m, sec = divmod(int(s["start"]), 60)
        print(f"[{m}:{sec:02d}] {s['text'].strip()}")
    if a.json:
        with open(a.clip + ".json", "w", encoding="utf-8") as fh:
            json.dump(r, fh)
    if a.ad:
        import ticket as TK
        out = TK.folder(a.ad) / "01-analysis" / "vo" / "vo-words.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        words = [{"w": w["word"].strip(), "s": round(w["start"], 3), "e": round(w["end"], 3)} for s in r["segments"] for w in s["words"]]
        out.write_text(json.dumps({"words": words}, indent=1, ensure_ascii=False), encoding="utf-8")
        print(f"saved {len(words)} words: {out}")
