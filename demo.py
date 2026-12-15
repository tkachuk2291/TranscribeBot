"""Demo quota for users outside the AdminBot whitelist.

AdminBot exports ``/access/<Bot>.json`` with ``allowed`` (unlimited users) and ``demo``
(``{"enabled": bool, "limit": int}``) plus ``bonus`` (``{"<user_id>": {"day": "YYYY-MM-DD", "n": int}}``).
The bot counts requests per Kyiv calendar day in its own data folder.
"""
import json
import os
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

DEFAULT_LIMIT = 10


@dataclass
class Quota:
    """Result of a quota check: ``ok`` is None when demo mode is off and the bot keeps its old rules."""

    ok: bool | None
    used: int = 0
    limit: int = 0
    unlimited: bool = False

    @property
    def left(self) -> int:
        return max(0, self.limit - self.used)


def _last_sunday(year: int, month: int) -> datetime:
    day = datetime(year, month + 1, 1, tzinfo=timezone.utc) - timedelta(days=1) if month < 12 else datetime(year, 12, 31, tzinfo=timezone.utc)
    return day - timedelta(days=(day.weekday() + 1) % 7)


def kyiv_day(now: datetime | None = None) -> str:
    """Return today's date in Kyiv (EET/EEST, EU daylight saving rules)."""
    now = now or datetime.now(timezone.utc)
    start = _last_sunday(now.year, 3).replace(hour=1)
    end = _last_sunday(now.year, 10).replace(hour=1)
    offset = 3 if start <= now < end else 2
    return (now + timedelta(hours=offset)).strftime("%Y-%m-%d")


class Demo:
    """Daily request counter that follows the AdminBot access file."""

    def __init__(self, access_file: str | Path, store: str | Path, owners: set[int] | None = None) -> None:
        self.access_file = Path(access_file)
        self.store = Path(store)
        self.owners = owners or set()
        self.lock = threading.Lock()

    def config(self) -> dict:
        try:
            data = json.loads(self.access_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        demo = data.get("demo") if isinstance(data.get("demo"), dict) else {}
        return {"allowed": {int(x) for x in data.get("allowed", []) if str(x).lstrip("-").isdigit()},
                "denied": {int(x) for x in data.get("denied", []) if str(x).lstrip("-").isdigit()},
                "enabled": bool(demo.get("enabled")),
                "limit": int(demo.get("limit") or DEFAULT_LIMIT),
                "bonus": data.get("bonus") if isinstance(data.get("bonus"), dict) else {}}

    def unlimited(self, user_id: int | None) -> bool:
        return bool(user_id) and (user_id in self.owners or user_id in self.config()["allowed"])

    def enabled(self) -> bool:
        return self.config()["enabled"]

    def _counts(self, day: str) -> dict:
        try:
            data = json.loads(self.store.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        return data.get("used", {}) if data.get("day") == day else {}

    def _save(self, day: str, used: dict) -> None:
        self.store.parent.mkdir(parents=True, exist_ok=True)
        temp = self.store.with_suffix(".tmp")
        temp.write_text(json.dumps({"day": day, "used": used}), encoding="utf-8")
        temp.replace(self.store)

    def _limit(self, conf: dict, user_id: int, day: str) -> int:
        bonus = conf["bonus"].get(str(user_id)) or {}
        extra = int(bonus.get("n", 0)) if bonus.get("day") == day else 0
        return conf["limit"] + extra

    def check(self, user_id: int, spend: bool = True) -> Quota:
        """Check (and by default spend) one demo request for ``user_id``."""
        conf = self.config()
        if user_id in self.owners or user_id in conf["allowed"]:
            return Quota(True, unlimited=True)
        if not conf["enabled"] or user_id in conf["denied"]:
            return Quota(None)
        day = kyiv_day()
        with self.lock:
            used = self._counts(day)
            count = int(used.get(str(user_id), 0))
            limit = self._limit(conf, user_id, day)
            if count >= limit:
                return Quota(False, count, limit)
            if spend:
                count += 1
                used[str(user_id)] = count
                self._save(day, used)
        return Quota(True, count, limit)

    def refund(self, user_id: int) -> None:
        """Give one request back, e.g. when the bot could not do the job."""
        day = kyiv_day()
        with self.lock:
            used = self._counts(day)
            if used.get(str(user_id)):
                used[str(user_id)] -= 1
                self._save(day, used)


def log_fields(user_id: int, name: str, username: str, quota: Quota) -> dict:
    """Log extra for AdminBot: it counts ``demo_use`` events per user and day."""
    return {"event": "demo_use", "user_id": user_id, "user_name": name, "username": username or "",
            "used": quota.used, "limit": quota.limit}


def exhausted_text(quota: Quota, lang: str = "uk") -> str:
    if lang == "ru":
        return (f"⏳ Демо-лимит на сегодня закончился: {quota.used} из {quota.limit} запросов.\n"
                f"Завтра снова будет {quota.limit}. Нужно больше — запрос на безлимит уже отправлен владельцу.")
    return (f"⏳ Демо-ліміт на сьогодні вичерпано: {quota.used} з {quota.limit} запитів.\n"
            f"Завтра знову буде {quota.limit}. Потрібно більше — запит на безліміт уже надіслано власнику.")
