import json
import os
import time
from pathlib import Path

FILE = Path(os.getenv("ACCESS_FILE", "/access/TranscribeBot.json"))
PENDING = Path(os.getenv("PENDING_FILE", "/app/data/pending.json"))
_cache: dict = {"mtime": -1.0, "allowed": set(), "denied": set()}
_asked: dict[int, float] = {}
ASK_EVERY = 600


def owners() -> set[int]:
    return {int(x) for x in os.getenv("ALLOWED_IDS", "").replace(" ", "").split(",") if x.isdigit()}


def _load() -> None:
    try:
        mtime = FILE.stat().st_mtime
    except OSError:
        _cache.update(allowed=set(), denied=set(), mtime=-1.0)
        return
    if mtime == _cache["mtime"]:
        return
    try:
        data = json.loads(FILE.read_text(encoding="utf-8"))
        _cache["allowed"] = {int(x) for x in data.get("allowed", [])}
        _cache["denied"] = {int(x) for x in data.get("denied", [])}
    except (OSError, ValueError, TypeError):
        _cache.update(allowed=set(), denied=set())
    _cache["mtime"] = mtime


def allowed(user_id: int | None) -> bool:
    _load()
    return bool(user_id) and (user_id in owners() or user_id in _cache["allowed"])


def denied(user_id: int) -> bool:
    _load()
    return user_id in _cache["denied"]


def should_ask(user_id: int) -> bool:
    now = time.time()
    if now - _asked.get(user_id, 0) < ASK_EVERY:
        return False
    _asked[user_id] = now
    return True


def pending() -> dict[int, dict]:
    try:
        return {int(k): v for k, v in json.loads(PENDING.read_text(encoding="utf-8")).items() if isinstance(v, dict)}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def save_pending(waiting: dict[int, dict]) -> None:
    PENDING.parent.mkdir(parents=True, exist_ok=True)
    temp = PENDING.with_suffix(".tmp")
    temp.write_text(json.dumps({str(k): v for k, v in waiting.items()}), encoding="utf-8")
    temp.replace(PENDING)


def wait_for(user_id: int, chat_id: int) -> None:
    waiting = pending()
    if user_id not in waiting:
        waiting[user_id] = {"chat": chat_id, "at": time.time()}
        save_pending(waiting)


def decided() -> list[tuple[int, int, bool]]:
    waiting = pending()
    result = []
    for user_id, info in waiting.items():
        if allowed(user_id):
            result.append((user_id, info["chat"], True))
        elif denied(user_id) and _cache["mtime"] > info.get("at", 0):
            result.append((user_id, info["chat"], False))
    return result


def forget(user_id: int) -> None:
    waiting = pending()
    if waiting.pop(user_id, None) is not None:
        save_pending(waiting)
