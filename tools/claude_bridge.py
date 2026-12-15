"""Standalone Claude bridge: answers the bot's AI requests with the Claude Code CLI.

The bot writes a request to ``<bridge>/req/<name>.json`` ({"prompt", "system", "model", "timeout"}) and waits
for ``<bridge>/resp/<name>.json`` ({"ok": true, "text": ...} or {"ok": false, "error": ...}).
On the author's server AdminBot does this; on your machine run this script next to docker-compose.yml:

    python tools/claude_bridge.py ./claude-bridge

It needs the ``claude`` command (Claude Code CLI) logged in to your account.
"""
import json
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

MODELS = {"sonnet", "opus", "haiku"}


def ask(prompt: str, system: str, model: str, timeout: float) -> str:
    claude = shutil.which("claude")
    if not claude:
        raise RuntimeError("claude CLI not found in PATH")
    args = [claude, "-p", "--tools", "", "--model", model if model in MODELS else "sonnet",
            "--no-session-persistence", "--output-format", "json"]
    if system:
        args += ["--system-prompt", system]
    with tempfile.TemporaryDirectory(prefix="bridge-") as cwd:
        done = subprocess.run(args, input=prompt.encode(), capture_output=True, cwd=cwd, timeout=min(timeout, 900))
    result = json.loads(done.stdout.decode("utf-8", "replace"))
    if result.get("is_error") or done.returncode:
        raise RuntimeError(str(result.get("result"))[:300])
    return str(result.get("result") or "")


def handle(root: Path, req: Path) -> None:
    try:
        data = json.loads(req.read_text(encoding="utf-8"))
        answer = {"ok": True, "text": ask(str(data.get("prompt") or ""), str(data.get("system") or ""),
                                          str(data.get("model") or "sonnet"), float(data.get("timeout") or 300))}
    except Exception as e:
        answer = {"ok": False, "error": str(e)[:500]}
    temp = root / "resp" / f".{req.name}.tmp"
    temp.write_text(json.dumps(answer, ensure_ascii=False), encoding="utf-8")
    temp.replace(root / "resp" / req.name)
    req.unlink(missing_ok=True)
    print(f"{time.strftime('%H:%M:%S')} {req.stem}: {'ok' if answer['ok'] else answer['error']}", flush=True)


def main() -> None:
    root = Path(sys.argv[1] if len(sys.argv) > 1 else "claude-bridge")
    (root / "req").mkdir(parents=True, exist_ok=True)
    (root / "resp").mkdir(parents=True, exist_ok=True)
    busy: set[Path] = set()
    print(f"Claude bridge is watching {root.resolve()}", flush=True)
    with ThreadPoolExecutor(max_workers=2) as pool:
        while True:
            for req in sorted((root / "req").glob("*.json")):
                if req not in busy:
                    busy.add(req)
                    pool.submit(handle, root, req).add_done_callback(lambda _, r=req: busy.discard(r))
            time.sleep(1)


if __name__ == "__main__":
    main()
