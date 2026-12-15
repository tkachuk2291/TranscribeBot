# TranscribeBot

Telegram bot that turns voice messages, audio and video into a structured Word document: who spoke, what was said, the summary, decisions and tasks. Speech is recognised **locally** (Whisper / GigaAM on the CPU), then Claude fixes recognition errors and analyses the conversation.

**Try it:** [@undecode_voice_bot](https://t.me/undecode_voice_bot) — send a voice message and get a DOCX back. Demo mode gives new users a few free recordings a day.

## What it does

- Send a voice message, a video circle, an audio or video file (or forward one). Up to 20 MB through the chat, any size through the Mini App.
- Recognises Russian, Ukrainian, English and other languages; the language is detected automatically.
- Claude fixes misheard words (keeps slang and the speaker's own wording), splits the text by speakers and writes:
  title, context, participants, summary, key points, decisions, action items and open questions.
- Replies with a **DOCX**: the analysis first, then the full transcript with timestamps and a colour per speaker.
- **Mini App "Записи"**: upload big files, see the queue and time left, read the result with search, resend it to the chat, retry or delete a recording.
- If Claude is unavailable, you still get the plain transcript.
- **Demo mode**: new users get a few recordings a day, the whitelist has no limit (see below).

## How it works

```
voice / file → ffmpeg (16 kHz) → Russian: GigaAM v3 · other languages: faster-whisper large-v3-turbo (batched, VAD)
             → Claude: fix recognition errors → Claude: speakers, summary, decisions, tasks (JSON)
             → python-docx → DOCX in the chat
```

- One worker processes the queue, so the CPU is never overloaded; unfinished jobs restart after a reboot.
- Progress bar in the chat while recognising; time estimate from the speed of recent jobs.
- Claude is called through a tiny file "bridge": the bot writes a request into `claude-bridge/req`, a host process runs the Claude Code CLI and writes the answer into `claude-bridge/resp`. No API key in the container.

## Stack

Python 3.12, aiogram 3, aiohttp (Mini App and API), faster-whisper, GigaAM (PyTorch CPU), ffmpeg, python-docx, Claude Code CLI, Docker Compose.

## Quick start

1. Create a bot with [@BotFather](https://t.me/BotFather) and copy the config:
   ```bash
   cp .env.example stack.env      # fill in BOT_TOKEN and your Telegram id in ALLOWED_IDS
   ```
2. Start the bot (the first start downloads the models, about 2 GB):
   ```bash
   docker compose --env-file stack.env up -d --build
   ```
3. Optional, for the analysis by Claude: install and log in to the [Claude Code CLI](https://docs.claude.com/en/docs/claude-code), then run the bridge next to `docker-compose.yml`:
   ```bash
   python3 tools/claude_bridge.py ./claude-bridge
   ```
4. Optional, for the Mini App: publish port `8094` over HTTPS (for example `tailscale funnel` or any reverse proxy) and put the URL into `WEBAPP_URL`.

Send the bot a voice message.

## Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `BOT_TOKEN` | — | Telegram bot token |
| `ALLOWED_IDS` | — | Telegram ids that always have unlimited access (comma separated) |
| `WEBAPP_URL` | — | HTTPS address of the Mini App |
| `WHISPER_MODEL` | `large-v3-turbo` | Whisper model |
| `WHISPER_THREADS` | `8` | CPU threads for recognition |
| `CLAUDE_MODEL` | `opus` | `opus`, `sonnet` or `haiku` |
| `MAX_UPLOAD_MB` | `4096` | Upload limit in the Mini App |
| `ACCESS_DIR` | `./access` | Folder with `TranscribeBot.json`: whitelist and demo settings |

## Access and demo limits

Access is controlled by `access/TranscribeBot.json` (on the author's server AdminBot writes it from its Mini App):

```json
{"allowed": [123456789], "denied": [], "demo": {"enabled": true, "limit": 10}, "bonus": {}}
```

- Users from `ALLOWED_IDS` and `allowed` — no limits.
- `demo.enabled: true` — everyone else may send `limit` recordings a day (Kyiv time). After that the bot answers
  "the demo limit for today is over" and sends the owner a request for unlimited access.
- `bonus` — extra requests for today for a user: `{"123456789": {"day": "2026-12-16", "n": 10}}`.
- `demo.enabled: false` — strangers can only ask for access; the owner allows or denies them.

## Project layout

```
bot.py          Telegram handlers, queue worker, progress messages
transcribe.py   ffmpeg decoding, Whisper and GigaAM recognition
claude.py       requests to Claude through the bridge, prompts, JSON parsing
report.py       DOCX report
jobs.py         job queue in data/jobs.json, time estimates
web.py          Mini App API (Telegram initData check), index.html — Mini App
access.py       whitelist, demo.py — daily demo quota
tools/claude_bridge.py   standalone Claude bridge for your own machine
```

## Privacy

`stack.env`, recordings, transcripts and models live in `data/` and `models/` and are never committed. Audio never leaves the machine; only the text goes to Claude.
