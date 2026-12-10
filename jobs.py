import json
import os
import threading
import time
import uuid
from pathlib import Path

DATA = Path(os.getenv("DATA_DIR", "/app/data"))
FILE = DATA / "jobs.json"
FILES = DATA / "files"
KEEP = 200
_lock = threading.Lock()
_jobs: dict[str, dict] = {}


def load() -> None:
    try:
        data = json.loads(FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    for job in data.values():
        if job.get("status") not in ("done", "error"):
            job["status"] = "queued"
            job["progress"] = 0
    _jobs.update(data)


def _save() -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    temp = FILE.with_suffix(".tmp")
    temp.write_text(json.dumps(_jobs, ensure_ascii=False), encoding="utf-8")
    temp.replace(FILE)


def create(user_id: int, chat_id: int, name: str, size: int, source: str, **extra) -> dict:
    job = {"id": uuid.uuid4().hex[:12], "user": user_id, "chat": chat_id, "name": name, "size": size,
           "source": source, "status": "queued", "progress": 0, "duration": 0, "created": time.time(),
           "started": 0, "finished": 0, "eta": 0, "title": "", "context": "", "error": "", "language": "",
           "roles": 0, "events": []}
    job.update(extra)
    with _lock:
        _jobs[job["id"]] = job
        old = sorted(_jobs.values(), key=lambda j: j["created"])[:-KEEP]
        for j in old:
            _jobs.pop(j["id"], None)
            for p in (FILES / f"{j['id']}.docx", FILES / f"{j['id']}.in"):
                p.unlink(missing_ok=True)
        _save()
    event(job["id"], "Принято: " + name)
    return job


def get(job_id: str) -> dict | None:
    with _lock:
        job = _jobs.get(job_id)
        return dict(job) if job else None


def update(job_id: str, save: bool = True, **fields) -> None:
    with _lock:
        job = _jobs.get(job_id)
        if not job:
            return
        job.update(fields)
        if save:
            _save()


def event(job_id: str, text: str) -> None:
    with _lock:
        job = _jobs.get(job_id)
        if not job:
            return
        job["events"].append({"t": time.time(), "text": text})
        job["events"] = job["events"][-40:]
        _save()


def for_user(user_id: int) -> list[dict]:
    with _lock:
        return [dict(j) for j in sorted(_jobs.values(), key=lambda j: -j["created"]) if j["user"] == user_id]


def pending() -> list[dict]:
    with _lock:
        return [dict(j) for j in sorted(_jobs.values(), key=lambda j: j["created"]) if j["status"] == "queued"]


def queue_position(job_id: str) -> int:
    with _lock:
        waiting = sorted((j for j in _jobs.values() if j["status"] == "queued"), key=lambda j: j["created"])
        busy = sum(1 for j in _jobs.values() if j["status"] in ("downloading", "transcribing", "analysing"))
        for i, j in enumerate(waiting):
            if j["id"] == job_id:
                return i + busy
    return 0


def speed() -> float:
    with _lock:
        done = [j for j in _jobs.values() if j["status"] == "done" and j.get("asr_time") and j.get("duration")]
    rates = [j["duration"] / j["asr_time"] for j in done[-10:] if j["asr_time"] > 0]
    return sum(rates) / len(rates) if rates else 2.0


def estimate(duration: float) -> float:
    return duration / speed() + 40 + duration / 120


def remove(job_id: str) -> None:
    with _lock:
        _jobs.pop(job_id, None)
        _save()
    for suffix in (".docx", ".in", ".json"):
        (FILES / f"{job_id}{suffix}").unlink(missing_ok=True)
