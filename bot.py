import asyncio
import json
import logging
import os
import subprocess
import time
from pathlib import Path

from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import CommandStart
from aiogram.types import (FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup, MenuButtonWebApp, Message,
                           WebAppInfo)

import access
import demo as demo_lib
import claude
import jobs
import report
import transcribe
import web

log = logging.getLogger("transcribebot")
MAX_TG_FILE = 20 * 1024 * 1024
APP_URL = os.getenv("WEBAPP_URL", "")
RESERVED = set(vars(logging.LogRecord("", 0, "", 0, "", None, None))) | {"message", "asctime"}

dp = Dispatcher()
wake = asyncio.Event()
bot_ref: dict = {}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        data = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)), "level": record.levelname,
                "bot": "transcribebot", "logger": record.name, "msg": record.getMessage()}
        data.update({k: v for k, v in vars(record).items() if k not in RESERVED})
        if "user_name" in data:
            data["name"] = data.pop("user_name")
        if record.exc_info:
            data["exc_type"] = record.exc_info[0].__name__
            data["exc_msg"] = str(record.exc_info[1])
            data["traceback"] = self.formatException(record.exc_info)
        return json.dumps(data, ensure_ascii=False, default=str)


def app_button() -> InlineKeyboardMarkup | None:
    if not APP_URL:
        return None
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="📱 Открыть приложение",
                                                                       web_app=WebAppInfo(url=APP_URL))]])


def media_of(message: Message):
    if message.voice:
        return message.voice, "voice.ogg"
    if message.audio:
        return message.audio, message.audio.file_name or "audio"
    if message.video:
        return message.video, message.video.file_name or "video.mp4"
    if message.video_note:
        return message.video_note, "circle.mp4"
    doc = message.document
    if doc and (doc.mime_type or "").split("/")[0] in ("audio", "video"):
        return doc, doc.file_name or "file"
    if doc and (doc.file_name or "").lower().rsplit(".", 1)[-1] in web.EXTS:
        return doc, doc.file_name
    return None, None


async def ask_access(message: Message) -> None:
    user = message.from_user
    if access.denied(user.id):
        await message.answer("Доступ к боту закрыт.")
        return
    access.wait_for(user.id, message.chat.id)
    if access.should_ask(user.id):
        log.info("Access requested", extra={"event": "access_request", "user_id": user.id,
                                            "user_name": user.full_name, "username": user.username or ""})
    await message.answer("🔒 Бот работает по разрешению. Запрос отправлен владельцу — напишу, как только откроют доступ.")


async def demo_exhausted(message: Message, quota) -> None:
    user = message.from_user
    if access.should_ask(user.id):
        log.info("Demo quota is over", extra={"event": "access_request", "demo": True, "user_id": user.id,
                                              "user_name": user.full_name, "username": user.username or ""})
    await message.answer(demo_lib.exhausted_text(quota, "ru"))


def demo_note(user_id: int) -> str:
    if not access.in_demo(user_id):
        return ""
    quota = access.DEMO.check(user_id, spend=False)
    return f"\n\n🎟 Демо-режим: {quota.left} из {quota.limit} запросов на сегодня." if quota.ok else ""


@dp.message(CommandStart())
async def start(message: Message) -> None:
    if not access.can_use(message.from_user.id):
        await ask_access(message)
        return
    await message.answer(
        "🎙 Пришли голосовое, аудио или видео — файлом или пересылкой (до 20 МБ), "
        "или загрузи файл любого размера через приложение.\n\n"
        "Распознаю речь (русский, украинский, английский и др.), разберу по ролям, вытащу контекст, "
        "сделаю выжимку и пришлю DOCX. В приложении — статус всех записей, время до готовности и результат."
        + demo_note(message.from_user.id),
        reply_markup=app_button(),
    )


@dp.message(F.voice | F.audio | F.video | F.video_note | F.document)
async def on_media(message: Message) -> None:
    if not access.can_use(message.from_user.id):
        await ask_access(message)
        return
    media, name = media_of(message)
    if media is None:
        await message.reply("Это не похоже на аудио или видео.")
        return
    if (media.file_size or 0) > MAX_TG_FILE:
        await message.reply(f"Файл {media.file_size / 1048576:.0f} МБ — через чат Telegram отдаёт ботам только до 20 МБ. "
                            "Загрузи его через приложение — там без ограничения.", reply_markup=app_button())
        return
    if access.in_demo(message.from_user.id):
        quota = access.DEMO.check(message.from_user.id)
        if not quota.ok:
            await demo_exhausted(message, quota)
            return
        user = message.from_user
        log.info("Demo request", extra=demo_lib.log_fields(user.id, user.full_name, user.username or "", quota))
    duration = getattr(media, "duration", 0) or 0
    status = await message.reply("⏳ Принято, ставлю в очередь…")
    job = jobs.create(message.from_user.id, message.chat.id, name, media.file_size or 0, "chat",
                      file_id=media.file_id, reply_to=message.message_id, status_msg=status.message_id,
                      duration=duration, eta=jobs.estimate(duration) if duration else 0)
    log.info("Job queued", extra={"user_id": message.from_user.id, "file": name, "size": media.file_size, "job": job["id"]})
    wake.set()


@dp.message()
async def other(message: Message) -> None:
    if not access.can_use(message.from_user.id):
        await ask_access(message)
        return
    await message.answer("Пришли голосовое, аудио или видео — сделаю расшифровку с выжимкой.", reply_markup=app_button())


def bar(done: float, total: float) -> str:
    part = 0 if total <= 0 else min(1.0, done / total)
    filled = int(part * 12)
    return "▓" * filled + "░" * (12 - filled) + f" {int(part * 100)}%"


async def status(job: dict, text: str) -> None:
    if not job.get("status_msg"):
        return
    try:
        await bot_ref["bot"].edit_message_text(text, chat_id=job["chat"], message_id=job["status_msg"])
    except TelegramBadRequest:
        pass


def probe(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True)
    try:
        return float(out.stdout.strip())
    except ValueError:
        return 0.0


async def send_result(job: dict) -> None:
    out = jobs.FILES / f"{job['id']}.docx"
    if not out.exists():
        return
    filename = report.safe_filename(job.get("title") or Path(job["name"]).stem) + ".docx"
    caption = f"📝 {job.get('title') or job['name']}\n\n{job.get('context') or ''}".strip()[:1000]
    kwargs = {"reply_to_message_id": job["reply_to"]} if job.get("reply_to") else {}
    try:
        await bot_ref["bot"].send_document(job["chat"], FSInputFile(out, filename=filename), caption=caption,
                                           reply_markup=app_button(), **kwargs)
    except TelegramBadRequest:
        await bot_ref["bot"].send_document(job["chat"], FSInputFile(out, filename=filename), caption=caption,
                                           reply_markup=app_button())


async def process(job: dict) -> None:
    jid = job["id"]
    started = time.time()
    transcribe.touch()
    src = jobs.FILES / f"{jid}.in"
    jobs.update(jid, status="downloading", started=started, progress=0)
    if job["source"] == "chat" and not src.exists():
        jobs.event(jid, "Скачиваю из Telegram")
        await status(job, "⬇️ Скачиваю файл…")
        await bot_ref["bot"].download(job["file_id"], destination=src)
    duration = probe(src) or job.get("duration") or 0
    jobs.update(jid, status="transcribing", duration=duration, eta=jobs.estimate(duration))
    jobs.event(jid, f"Распознаю речь: запись {claude.fmt_time(duration)}, примерно {claude.fmt_time(jobs.estimate(duration))}")

    loop = asyncio.get_running_loop()
    state = {"done": 0.0, "total": duration}

    def progress(done: float, total: float) -> None:
        state["done"], state["total"] = done, total

    asr_start = time.time()
    task = loop.run_in_executor(None, transcribe.run, str(src), progress)
    shown = ""
    while not task.done():
        await asyncio.sleep(4)
        done, total = state["done"], state["total"]
        if total:
            spent = time.time() - asr_start
            rate = done / spent if done > 5 and spent > 10 else jobs.speed()
            remaining = (total - done) / max(rate, 0.1) + 40
            jobs.update(jid, save=False, progress=round(min(done / total, 1) * 100, 1), eta=remaining)
            text = (f"🎙 Распознаю речь\n{bar(done, total)}\n{claude.fmt_time(done)} из {claude.fmt_time(total)}"
                    f" · осталось ~{claude.fmt_time(remaining)}")
            if text != shown:
                shown = text
                await status(job, text)
    segments, language, duration = await task
    asr_time = time.time() - asr_start
    jobs.update(jid, progress=100, asr_time=asr_time, language=language, duration=duration)
    jobs.event(jid, f"Распознано за {claude.fmt_time(asr_time)} ({transcribe.engine(language)}), язык: {language}, "
                    f"фрагментов: {len(segments)}")
    if not segments:
        raise ValueError("в записи не найдено речи")

    jobs.event(jid, f"Речь в тексте: {round(transcribe.coverage(segments, duration) * 100)}% записи")
    jobs.update(jid, status="analysing", eta=90 + len(segments) / 2)
    jobs.event(jid, "Claude исправляет ошибки распознавания")
    await status(job, f"✍️ Распознано {claude.fmt_time(duration)}. Claude исправляет ошибки распознавания…")
    try:
        segments, changed = await claude.correct(segments, language)
        jobs.event(jid, f"Исправлено фраз: {changed} из {len(segments)}")
    except Exception as e:
        log.exception("Correction failed", extra={"job": jid})
        jobs.event(jid, f"Исправление не удалось ({str(e)[:80]}), оставляю как распознано")
    jobs.update(jid, eta=60 + len(segments) / 3)
    jobs.event(jid, "Claude размечает роли и делает выжимку")
    await status(job, f"🧠 Распознано {claude.fmt_time(duration)}. Claude разбирает по ролям и делает выжимку…")
    try:
        analysis = await claude.analyse(segments)
        jobs.event(jid, f"Claude готов: участников {len(analysis.get('participants') or [])}")
    except Exception as e:
        log.exception("Claude analysis failed, plain transcript", extra={"job": jid})
        jobs.event(jid, f"Claude не ответил ({str(e)[:80]}), сохраняю расшифровку без ролей")
        analysis = {"title": Path(job["name"]).stem, "participants": [], "turns": []}

    out = jobs.FILES / f"{jid}.docx"
    title = report.build(str(out), segments, analysis, language, duration, job["name"])
    data = dict(analysis)
    data["transcript"] = report.turns(segments, analysis)
    data["duration"] = duration
    (jobs.FILES / f"{jid}.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    took = time.time() - started
    jobs.update(jid, status="done", finished=time.time(), eta=0, title=title,
                context=str(analysis.get("context") or ""), roles=len(analysis.get("participants") or []))
    jobs.event(jid, f"Готово за {claude.fmt_time(took)}")
    src.unlink(missing_ok=True)
    await send_result(jobs.get(jid))
    await status(job, f"✅ Готово за {claude.fmt_time(took)} (запись {claude.fmt_time(duration)})")
    log.info("Job done", extra={"event": "stat", "stat": "transcribed", "user_id": job["user"], "job": jid,
                                "source": job["source"], "duration": round(duration), "took": round(took),
                                "language": language, "segments": len(segments),
                                "roles": len(analysis.get("participants") or [])})


busy = {"job": False}


async def unloader() -> None:
    """Keeps the recognition models out of memory while nobody sends recordings."""
    while True:
        await asyncio.sleep(60)
        if busy["job"] or jobs.pending():
            continue
        if await asyncio.get_running_loop().run_in_executor(None, transcribe.unload_if_idle):
            log.info("Models unloaded after idle", extra={"idle_minutes": transcribe.IDLE_MINUTES})


async def worker() -> None:
    while True:
        queued = jobs.pending()
        if not queued:
            if busy["job"]:
                busy["job"] = False
                transcribe.touch()
            wake.clear()
            await wake.wait()
            continue
        job = queued[0]
        busy["job"] = True
        try:
            await process(job)
        except Exception as e:
            log.exception("Job failed", extra={"user_id": job["user"], "file": job["name"], "job": job["id"]})
            text = str(e)
            if "too big" in text.lower():
                text = "файл больше 20 МБ — загрузи через приложение"
            jobs.update(job["id"], status="error", error=text[:300], finished=time.time(), eta=0)
            jobs.event(job["id"], f"Ошибка: {text[:200]}")
            await status(job, f"❌ Не получилось: {text[:200]}")


async def notify_decisions(bot: Bot) -> None:
    while True:
        for user_id, chat_id, ok in access.decided():
            try:
                await bot.send_message(chat_id, "✅ Доступ открыт! Пришли голосовое, аудио или видео." if ok
                                       else "Доступ к боту не открыли.", reply_markup=app_button() if ok else None)
            except Exception:
                log.exception("Access notice failed", extra={"user_id": user_id})
            access.forget(user_id)
        await asyncio.sleep(10)


async def main() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    jobs.DATA.mkdir(parents=True, exist_ok=True)
    jobs.FILES.mkdir(parents=True, exist_ok=True)
    jobs.load()
    log.info("Models load on the first job and unload after idle",
             extra={"whisper": transcribe.MODEL_NAME, "gigaam": transcribe.GIGA_MODEL, "idle_minutes": transcribe.IDLE_MINUTES})
    bot = Bot(os.environ["BOT_TOKEN"])
    bot_ref["bot"] = bot
    if APP_URL:
        try:
            await bot.set_chat_menu_button(menu_button=MenuButtonWebApp(text="Записи", web_app=WebAppInfo(url=APP_URL)))
        except Exception:
            log.exception("Menu button not set")
    await web.serve(wake, send_result)
    asyncio.create_task(worker())
    asyncio.create_task(unloader())
    asyncio.create_task(notify_decisions(bot))
    if jobs.pending():
        wake.set()
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
