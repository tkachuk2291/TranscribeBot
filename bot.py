import asyncio
import json
import logging
import os
import tempfile
import time
from pathlib import Path

from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import CommandStart
from aiogram.types import FSInputFile, Message

import access
import claude
import report
import transcribe

log = logging.getLogger("transcribebot")
DATA = Path(os.getenv("DATA_DIR", "/app/data"))
MAX_TG_FILE = 20 * 1024 * 1024
RESERVED = set(vars(logging.LogRecord("", 0, "", 0, "", None, None))) | {"message", "asctime"}

dp = Dispatcher()
queue: asyncio.Queue = asyncio.Queue()
waiting: list[int] = []


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        data = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)), "level": record.levelname,
                "bot": "transcribebot", "logger": record.name, "msg": record.getMessage()}
        data.update({k: v for k, v in vars(record).items() if k not in RESERVED})
        if record.exc_info:
            data["exc_type"] = record.exc_info[0].__name__
            data["exc_msg"] = str(record.exc_info[1])
            data["traceback"] = self.formatException(record.exc_info)
        return json.dumps(data, ensure_ascii=False, default=str)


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
    if doc and (doc.file_name or "").lower().rsplit(".", 1)[-1] in {
            "mp3", "m4a", "ogg", "oga", "opus", "wav", "flac", "aac", "wma", "amr", "webm", "mp4", "mov", "mkv", "avi"}:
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
                                            "name": user.full_name, "username": user.username or ""})
    await message.answer("🔒 Бот работает по разрешению. Запрос отправлен владельцу — напишу, как только откроют доступ.")


@dp.message(CommandStart())
async def start(message: Message) -> None:
    if not access.allowed(message.from_user.id):
        await ask_access(message)
        return
    await message.answer(
        "🎙 Пришли голосовое, аудио или видео — файлом или пересылкой.\n\n"
        "Я распознаю речь (русский, украинский, английский и др.), разберу по ролям, вытащу контекст, "
        "сделаю выжимку и пришлю документ DOCX в ответ на твой файл.\n\n"
        "Скорость: примерно 2 минуты обработки на 4 минуты записи. Лимит Telegram — файлы до 20 МБ."
    )


@dp.message(F.voice | F.audio | F.video | F.video_note | F.document)
async def on_media(message: Message) -> None:
    if not access.allowed(message.from_user.id):
        await ask_access(message)
        return
    media, name = media_of(message)
    if media is None:
        await message.reply("Это не похоже на аудио или видео. Пришли голосовое, аудио или видео.")
        return
    if (media.file_size or 0) > MAX_TG_FILE:
        await message.reply(f"Файл {media.file_size / 1048576:.0f} МБ — Telegram отдаёт ботам только до 20 МБ. "
                            "Сожми запись (например, в m4a/ogg) или разрежь на части.")
        return
    position = queue.qsize() + len(waiting)
    status = await message.reply("⏳ В очереди…" if position else "⏳ Начинаю…")
    log.info("Job queued", extra={"user_id": message.from_user.id, "file": name, "size": media.file_size})
    await queue.put((message, media, name, status))


@dp.message()
async def other(message: Message) -> None:
    if not access.allowed(message.from_user.id):
        await ask_access(message)
        return
    await message.answer("Пришли голосовое, аудио или видео — сделаю расшифровку с выжимкой.")


async def edit(status: Message, text: str) -> None:
    try:
        await status.edit_text(text)
    except TelegramBadRequest:
        pass


def bar(done: float, total: float) -> str:
    part = 0 if total <= 0 else min(1.0, done / total)
    filled = int(part * 12)
    return "▓" * filled + "░" * (12 - filled) + f" {int(part * 100)}%"


async def process(bot: Bot, message: Message, media, name: str, status: Message) -> None:
    started = time.time()
    with tempfile.TemporaryDirectory(dir=DATA) as tmp:
        src = Path(tmp) / ("in_" + "".join(c for c in name if c.isalnum() or c in "._-")[-60:])
        await edit(status, "⬇️ Скачиваю файл…")
        await bot.download(media, destination=src)

        loop = asyncio.get_running_loop()
        state = {"done": 0.0, "total": 0.0}

        def progress(done: float, total: float) -> None:
            state["done"], state["total"] = done, total

        task = loop.run_in_executor(None, transcribe.run, str(src), progress)
        shown = ""
        while not task.done():
            await asyncio.sleep(5)
            if state["total"]:
                text = (f"🎙 Распознаю речь\n{bar(state['done'], state['total'])}\n"
                        f"{claude.fmt_time(state['done'])} из {claude.fmt_time(state['total'])}")
                if text != shown:
                    shown = text
                    await edit(status, text)
        segments, language, duration = await task
        if not segments:
            await edit(status, "🤷 Речь не найдена в записи.")
            return

        await edit(status, f"🧠 Распознано {claude.fmt_time(duration)}. Claude разбирает по ролям и делает выжимку…")
        try:
            analysis = await claude.analyse(segments)
        except Exception:
            log.exception("Claude analysis failed, sending plain transcript")
            analysis = {"title": Path(name).stem, "participants": [], "turns": []}

        out = Path(tmp) / "report.docx"
        title = report.build(str(out), segments, analysis, language, duration, name)
        filename = report.safe_filename(title) + ".docx"
        caption = str(analysis.get("context") or "").strip()
        caption = (f"📝 {title}\n\n{caption}")[:1000]
        await message.reply_document(FSInputFile(out, filename=filename), caption=caption)
        took = time.time() - started
        await edit(status, f"✅ Готово за {claude.fmt_time(took)} (запись {claude.fmt_time(duration)})")
        log.info("Job done", extra={"event": "stat", "stat": "transcribed", "user_id": message.from_user.id,
                                    "duration": round(duration), "took": round(took), "language": language,
                                    "segments": len(segments), "roles": len(analysis.get("participants") or [])})


async def worker(bot: Bot) -> None:
    while True:
        message, media, name, status = await queue.get()
        waiting.append(1)
        try:
            await process(bot, message, media, name, status)
        except Exception as e:
            log.exception("Job failed", extra={"user_id": message.from_user.id, "file": name})
            text = str(e)
            if "too big" in text.lower():
                text = "файл больше 20 МБ — Telegram не отдаёт такие ботам"
            await edit(status, f"❌ Не получилось: {text[:200]}")
        finally:
            waiting.clear()
            queue.task_done()


async def notify_decisions(bot: Bot) -> None:
    while True:
        for user_id, chat_id, ok in access.decided():
            try:
                await bot.send_message(chat_id, "✅ Доступ открыт! Пришли голосовое, аудио или видео." if ok
                                       else "Доступ к боту не открыли.")
            except Exception:
                log.exception("Access notice failed", extra={"user_id": user_id})
            access.forget(user_id)
        await asyncio.sleep(10)


async def main() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    DATA.mkdir(parents=True, exist_ok=True)
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(None, transcribe.model)
    log.info("Whisper ready", extra={"model": transcribe.MODEL_NAME})
    bot = Bot(os.environ["BOT_TOKEN"])
    asyncio.create_task(worker(bot))
    asyncio.create_task(notify_decisions(bot))
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
