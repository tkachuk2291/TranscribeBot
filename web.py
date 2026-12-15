import hashlib
import hmac
import json
import logging
import os
import time
from pathlib import Path
from urllib.parse import parse_qsl

from aiohttp import web

import access
import demo as demo_lib
import jobs

log = logging.getLogger("web")
TOKEN = os.getenv("BOT_TOKEN", "")
PORT = int(os.getenv("WEB_PORT", "8080"))
MAX_UPLOAD = int(os.getenv("MAX_UPLOAD_MB", "4096")) * 1024 * 1024
INDEX = Path(__file__).with_name("index.html")
EXTS = {"mp3", "m4a", "ogg", "oga", "opus", "wav", "flac", "aac", "wma", "amr", "webm", "mp4", "mov", "mkv", "avi",
        "3gp", "m4v", "mpeg", "mpg", "wmv", "caf", "aiff", "aif"}


def check_init(raw: str) -> dict | None:
    if not raw or not TOKEN:
        return None
    pairs = dict(parse_qsl(raw, keep_blank_values=True))
    got = pairs.pop("hash", "")
    check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    if not hmac.compare_digest(hmac.new(secret, check.encode(), hashlib.sha256).hexdigest(), got):
        return None
    if time.time() - int(pairs.get("auth_date", "0") or 0) > 7 * 86400:
        return None
    try:
        return json.loads(pairs.get("user", "{}"))
    except ValueError:
        return None


def user_of(request: web.Request) -> dict | None:
    return check_init(request.headers.get("X-Init-Data") or request.query.get("init", ""))


def public(job: dict) -> dict:
    keys = ("id", "name", "size", "source", "status", "progress", "duration", "created", "started", "finished",
            "eta", "title", "context", "error", "language", "roles", "events", "asr_time")
    out = {k: job.get(k) for k in keys}
    out["position"] = jobs.queue_position(job["id"]) if job["status"] == "queued" else 0
    out["has_result"] = (jobs.FILES / f"{job['id']}.json").exists()
    return out


async def index(request: web.Request) -> web.Response:
    return web.FileResponse(INDEX, headers={"Cache-Control": "no-store"})


async def me(request: web.Request) -> web.Response:
    user = user_of(request)
    if not user:
        return web.json_response({"error": "auth"}, status=401)
    uid = user["id"]
    demo = None
    if access.allowed(uid):
        status = "allowed"
    elif access.denied(uid):
        status = "denied"
    elif access.in_demo(uid):
        status = "demo"
        quota = access.DEMO.check(uid, spend=False)
        demo = {"left": quota.left if quota.ok else 0, "limit": quota.limit}
    else:
        status = "none"
    return web.json_response({"status": status, "demo": demo, "name": user.get("first_name", ""),
                              "speed": round(jobs.speed(), 2)})


async def ask(request: web.Request) -> web.Response:
    user = user_of(request)
    if not user:
        return web.json_response({"error": "auth"}, status=401)
    if not access.allowed(user["id"]) and not access.denied(user["id"]):
        access.wait_for(user["id"], user["id"])
        if access.should_ask(user["id"]):
            name = " ".join(x for x in (user.get("first_name"), user.get("last_name")) if x)
            log.info("Access requested", extra={"event": "access_request", "user_id": user["id"], "user_name": name,
                                                "username": user.get("username", "")})
    return web.json_response({"ok": True})


async def list_jobs(request: web.Request) -> web.Response:
    user = user_of(request)
    if not user or not access.can_use(user["id"]):
        return web.json_response({"error": "forbidden"}, status=403)
    return web.json_response({"jobs": [public(j) for j in jobs.for_user(user["id"])], "speed": round(jobs.speed(), 2),
                              "now": time.time()})


async def upload(request: web.Request) -> web.Response:
    user = user_of(request)
    if not user or not access.can_use(user["id"]):
        return web.json_response({"error": "forbidden"}, status=403)
    demo = access.in_demo(user["id"])
    if demo:
        quota = access.DEMO.check(user["id"], spend=False)
        if not quota.ok:
            demo_exhausted(user, quota)
            return web.json_response({"error": demo_lib.exhausted_text(quota, "ru")}, status=429)
    reader = await request.multipart()
    part = await reader.next()
    while part is not None and part.name != "file":
        part = await reader.next()
    if part is None or not part.filename:
        return web.json_response({"error": "нет файла"}, status=400)
    name = Path(part.filename).name[-120:]
    if name.lower().rsplit(".", 1)[-1] not in EXTS:
        return web.json_response({"error": "это не аудио и не видео"}, status=400)
    jobs.FILES.mkdir(parents=True, exist_ok=True)
    temp = jobs.FILES / f"up-{os.urandom(6).hex()}.part"
    size = 0
    with temp.open("wb") as f:
        while True:
            chunk = await part.read_chunk(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if size > MAX_UPLOAD:
                f.close()
                temp.unlink(missing_ok=True)
                return web.json_response({"error": "файл слишком большой"}, status=413)
            f.write(chunk)
    if demo:
        quota = access.DEMO.check(user["id"])
        if not quota.ok:
            temp.unlink(missing_ok=True)
            demo_exhausted(user, quota)
            return web.json_response({"error": demo_lib.exhausted_text(quota, "ru")}, status=429)
        log.info("Demo request", extra=demo_lib.log_fields(user["id"], full_name(user), user.get("username", ""), quota))
    job = jobs.create(user["id"], user["id"], name, size, "app")
    temp.replace(jobs.FILES / f"{job['id']}.in")
    jobs.event(job["id"], f"Загружено через приложение: {size / 1048576:.1f} МБ")
    log.info("Uploaded", extra={"user_id": user["id"], "file": name, "size": size, "job": job["id"]})
    request.app["wake"].set()
    return web.json_response({"job": public(jobs.get(job["id"]))})


def full_name(user: dict) -> str:
    return " ".join(x for x in (user.get("first_name"), user.get("last_name")) if x)


def demo_exhausted(user: dict, quota) -> None:
    if access.should_ask(user["id"]):
        log.info("Demo quota is over", extra={"event": "access_request", "demo": True, "user_id": user["id"],
                                              "user_name": full_name(user), "username": user.get("username", "")})


def own_job(request: web.Request) -> dict | None:
    user = user_of(request)
    if not user or not access.can_use(user["id"]):
        return None
    job = jobs.get(request.match_info["id"])
    return job if job and job["user"] == user["id"] else None


async def result(request: web.Request) -> web.Response:
    job = own_job(request)
    path = jobs.FILES / f"{request.match_info['id']}.json"
    if not job or not path.exists():
        return web.json_response({"error": "not found"}, status=404)
    return web.Response(body=path.read_bytes(), content_type="application/json")


async def send_again(request: web.Request) -> web.Response:
    job = own_job(request)
    if not job or job["status"] != "done":
        return web.json_response({"error": "not found"}, status=404)
    await request.app["resend"](job)
    return web.json_response({"ok": True})


async def retry(request: web.Request) -> web.Response:
    job = own_job(request)
    if not job or job["status"] != "error":
        return web.json_response({"error": "not found"}, status=404)
    jobs.update(job["id"], status="queued", progress=0, error="")
    jobs.event(job["id"], "Перезапуск по кнопке")
    request.app["wake"].set()
    return web.json_response({"ok": True})


async def delete(request: web.Request) -> web.Response:
    job = own_job(request)
    if not job or job["status"] not in ("done", "error", "queued"):
        return web.json_response({"error": "not found"}, status=404)
    jobs.remove(job["id"])
    return web.json_response({"ok": True})


def build(wake, resend) -> web.Application:
    app = web.Application(client_max_size=MAX_UPLOAD + 1024 * 1024)
    app["wake"] = wake
    app["resend"] = resend
    app.router.add_get("/", index)
    app.router.add_get("/api/me", me)
    app.router.add_post("/api/access", ask)
    app.router.add_get("/api/jobs", list_jobs)
    app.router.add_post("/api/upload", upload)
    app.router.add_get("/api/jobs/{id}/result", result)
    app.router.add_post("/api/jobs/{id}/send", send_again)
    app.router.add_post("/api/jobs/{id}/retry", retry)
    app.router.add_post("/api/jobs/{id}/delete", delete)
    return app


async def serve(wake, resend) -> None:
    runner = web.AppRunner(build(wake, resend), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()
    log.info("Web app listening", extra={"port": PORT})
