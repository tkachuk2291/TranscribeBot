# TranscribeBot — база знаний

Бот @undecode_voice_bot: принимает голосовое, аудио или видео (файлом или пересылкой), распознаёт речь локально
(faster-whisper large-v3-turbo, CPU int8), отдаёт транскрипт Claude (через мост админ-бота, подписка, без API-ключа)
— тот размечает роли, контекст, выжимку, решения, задачи — и присылает DOCX ответом на исходное сообщение.
Доступ по разрешению владельца через админ-бот.

## Устройство
- `bot.py` — aiogram 3, очередь из одного воркера (CPU), сообщение-статус с прогресс-баром распознавания, JSON-логи.
  Неразрешённый пользователь → лог `event: "access_request"` → админ-бот шлёт карточку «Пустить/Отказать»;
  `notify_decisions` раз в 10 с сообщает пользователю решение. Готовое задание логируется `event: "stat", stat: "transcribed"`.
- `transcribe.py` — ffmpeg декодирует в float32 16 кГц сам (PyAV в faster-whisper 1.2.1 падает на `metadata_errors`),
  VAD, beam 5, язык определяется автоматически (ru/uk/en…). Скорость на Ryzen 5 7430U ≈ 2× реального времени.
- `claude.py` — запрос в мост `/bridge/req/*.json` (`{prompt, system, model, timeout}`), ответ из `/bridge/resp`.
  Модель по умолчанию `opus`, таймаут 900 с (лимит моста). Claude возвращает JSON: title, participants, context, summary,
  key_points, decisions, action_items, open_questions, turns (индекс сегмента, где меняется спикер). Две попытки,
  при неудаче — DOCX с одной расшифровкой без ролей.
- `report.py` — python-docx: шапка, контекст, участники (цвет на спикера), кратко, главное, решения, задачи,
  открытые вопросы, затем расшифровка по репликам с отметками времени. Подписи на языке записи (ru/uk/en).
- Mini App (`web.py` + `index.html`, aiohttp на :8080 в контейнере → `127.0.0.1:8094`, Funnel `/voice` →
  `https://server.tail637fbe.ts.net:8443/voice/`, кнопка меню «Записи» ставится при старте). Авторизация — подпись
  Telegram initData (заголовок `X-Init-Data`) + список доступа. Загрузка файлов без лимита Telegram (до `MAX_UPLOAD_MB`,
  4096), оценка времени до готовности, статусы всех записей, журнал по каждой, просмотр результата с поиском,
  «Прислать в чат», «Повторить», «Удалить». Пути в index.html относительные (`api/...`) — из-за префикса `/voice`.
- `jobs.py` — задания в `/app/data/jobs.json` (до 200), файлы в `/app/data/files/<id>.in|.docx|.json`. Чат и приложение
  пишут в одну очередь, воркер один. Незаконченные после рестарта снова встают в очередь (чат — перекачивает по file_id).
  Оценка времени: длительность / средняя скорость последних 10 заданий + 40 с.
- `access.py` — копия схемы PriceBot: `/access/TranscribeBot.json` от админ-бота, владелец в `ALLOWED_IDS`.

## Деплой
- Стек: `~/stacks/transcribebot` (копия файлов репо + `stack.env` с BOT_TOKEN/ALLOWED_IDS, chmod 600),
  `docker compose -p transcribebot --env-file stack.env up -d --build` в этой папке.
- Тома: `./models` (модель Whisper ~1.6 ГБ, HF-кэш), `./data`, `./claude-bridge` (req/resp, владелец server),
  `/home/server/.local/share/adminbot/access:/access:ro`. Ограничение `cpus: 8`.
- Зарегистрирован в `~/AdminBot/bots.json` (`access: true`) — без этого мост и запросы доступа не работают.

## Ограничения
- Через чат — до 20 МБ (лимит Bot API); большие файлы — через Mini App.
- Роли Claude определяет по смыслу текста, голоса не различаются (нет диаризации по звуку).

## Инциденты
