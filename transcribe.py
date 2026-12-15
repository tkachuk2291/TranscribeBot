import ctypes
import gc
import os
import re
import subprocess
import tempfile
import threading
import time
import wave
from typing import Callable

import numpy as np
from faster_whisper import BatchedInferencePipeline, WhisperModel

MODEL_NAME = os.getenv("WHISPER_MODEL", "large-v3-turbo")
THREADS = int(os.getenv("WHISPER_THREADS", "8"))
BEAM = int(os.getenv("WHISPER_BEAM", "5"))
RATE = 16000

BATCH = int(os.getenv("WHISPER_BATCH", "8"))
_model: WhisperModel | None = None
_pipe: BatchedInferencePipeline | None = None
GIGA_MODEL = os.getenv("GIGAAM_MODEL", "v3_e2e_rnnt")
GIGA_LANGS = {x for x in os.getenv("GIGAAM_LANGS", "ru").split(",") if x}
GIGA_SPEED = 8.0
_giga = None
_giga_lock = threading.Lock()
IDLE_MINUTES = float(os.getenv("MODEL_IDLE_MINUTES", "10"))
_last_used = 0.0


def touch() -> None:
    """Mark the models as just used: the idle unloader waits IDLE_MINUTES after this."""
    global _last_used
    _last_used = time.time()


def loaded() -> bool:
    return _model is not None or _giga is not None


def unload_if_idle() -> bool:
    """Free Whisper and GigaAM after IDLE_MINUTES without jobs; they load again on the next job."""
    global _model, _pipe, _giga
    if IDLE_MINUTES <= 0 or not loaded() or time.time() - _last_used < IDLE_MINUTES * 60:
        return False
    with _giga_lock:
        _pipe = None
        _model = None
        _giga = None
    gc.collect()
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except OSError:
        pass
    return True


def model() -> WhisperModel:
    global _model
    if _model is None:
        _model = WhisperModel(MODEL_NAME, device="cpu", compute_type="int8", cpu_threads=THREADS,
                              download_root=os.getenv("WHISPER_CACHE", "/models"))
    return _model


def giga():
    global _giga
    with _giga_lock:
        if _giga is None:
            import gigaam
            _giga = gigaam.load_model(GIGA_MODEL, device="cpu", fp16_encoder=False)
    return _giga


def pipeline() -> BatchedInferencePipeline:
    global _pipe
    if _pipe is None:
        _pipe = BatchedInferencePipeline(model=model())
    return _pipe


def decode(path: str) -> np.ndarray:
    proc = subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-i", path, "-vn", "-f", "f32le", "-ac", "1", "-ar", str(RATE), "-"],
        capture_output=True,
    )
    if proc.returncode != 0 and not proc.stdout:
        raise ValueError(proc.stderr.decode("utf-8", "replace")[-300:] or "ffmpeg failed")
    audio = np.frombuffer(proc.stdout, np.float32)
    if audio.size < RATE // 2:
        raise ValueError("в файле нет звука")
    return audio


def language(audio: np.ndarray) -> str:
    sample = audio[: RATE * 30]
    lang, _, _ = model().detect_language(sample)
    return lang


def split_turns(text: str, start: float, end: float) -> list[dict]:
    parts = [p.strip(" —-") for p in re.split(r"\s*—\s+", text) if p.strip(" —-")]
    if len(parts) <= 1:
        return [{"start": start, "end": end, "text": text.strip(" —")}]
    total = sum(len(p) for p in parts) or 1
    out, pos = [], start
    for p in parts:
        span = (end - start) * len(p) / total
        out.append({"start": pos, "end": pos + span, "text": p})
        pos += span
    return out


def run_giga(audio: np.ndarray, duration: float, progress: Callable[[float, float], None]) -> list[dict]:
    with tempfile.NamedTemporaryFile(suffix=".wav", dir=os.getenv("DATA_DIR", "/tmp")) as tmp:
        with wave.open(tmp.name, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(RATE)
            w.writeframes((np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes())
        done = threading.Event()

        def tick() -> None:
            began = time.time()
            while not done.wait(2):
                progress(min(duration * 0.97, (time.time() - began) * GIGA_SPEED), duration)

        threading.Thread(target=tick, daemon=True).start()
        try:
            result = giga().transcribe_longform(tmp.name)
        finally:
            done.set()
    out = []
    for seg in getattr(result, "segments", None) or []:
        if seg.text and seg.text.strip():
            out.extend(split_turns(seg.text.strip(), float(seg.start), float(seg.end)))
    progress(duration, duration)
    return out


def run_whisper(audio: np.ndarray, duration: float, progress: Callable[[float, float], None]) -> tuple[list[dict], str]:
    segments, info = pipeline().transcribe(audio, batch_size=BATCH, beam_size=BEAM, vad_filter=True,
                                           vad_parameters={"min_silence_duration_ms": 700, "speech_pad_ms": 300,
                                                           "threshold": 0.35},
                                           condition_on_previous_text=False, without_timestamps=False)
    out = []
    for seg in segments:
        text = seg.text.strip()
        if text:
            out.append({"start": seg.start, "end": seg.end, "text": text})
        progress(seg.end, duration)
    return out, info.language


def run(path: str, progress: Callable[[float, float], None]) -> tuple[list[dict], str, float]:
    audio = decode(path)
    duration = audio.size / RATE
    lang = language(audio)
    if lang in GIGA_LANGS:
        try:
            return run_giga(audio, duration, progress), lang, duration
        except Exception:
            import logging
            logging.getLogger("transcribe").exception("GigaAM failed, falling back to Whisper")
    segments, lang2 = run_whisper(audio, duration, progress)
    return segments, lang2 or lang, duration


def engine(lang: str) -> str:
    return f"GigaAM {GIGA_MODEL}" if lang in GIGA_LANGS else f"Whisper {MODEL_NAME}"


def coverage(segments: list[dict], duration: float) -> float:
    spoken = sum(max(0.0, s["end"] - s["start"]) for s in segments)
    return spoken / duration if duration else 0.0
