import os
import subprocess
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


def model() -> WhisperModel:
    global _model
    if _model is None:
        _model = WhisperModel(MODEL_NAME, device="cpu", compute_type="int8", cpu_threads=THREADS,
                              download_root=os.getenv("WHISPER_CACHE", "/models"))
    return _model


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


def run(path: str, progress: Callable[[float, float], None]) -> tuple[list[dict], str, float]:
    audio = decode(path)
    duration = audio.size / RATE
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
    return out, info.language, duration


def coverage(segments: list[dict], duration: float) -> float:
    spoken = sum(max(0.0, s["end"] - s["start"]) for s in segments)
    return spoken / duration if duration else 0.0
