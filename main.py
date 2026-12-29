"""Free personal live reader. Enable the web address for setup, then turn it off."""

import asyncio
import json
import logging
import os
import re
import signal
from urllib.parse import urlsplit

import uvicorn

# Select the persistent paths and memory budget before importing the application.
if __name__ == "__main__":
    os.environ["MINI_CLOUD"] = "1"
    os.environ["MINI_LIVE_ONLY"] = "1"
    os.environ["OMP_THREAD_LIMIT"] = "1"

import cloud


def configure():
    os.environ["MINI_CLOUD"] = "1"
    os.environ["MINI_LIVE_ONLY"] = "1"
    os.environ["OMP_THREAD_LIMIT"] = "1"
    url = os.getenv("APP_URL", "").strip()
    if not url:
        return False
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or not re.fullmatch(r"[a-z0-9-]+\.fadehost\.app", parsed.netloc)
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
    ):
        raise cloud.SetupError("Use your assigned FadeHost HTTPS address for setup.")
    os.environ["WATCH_HOST"] = parsed.netloc
    return True


async def background(app):
    done = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(signum, done.set)
    async with app.router.lifespan_context(app):
        previous = None
        while not done.is_set():
            state = "waiting for setup"
            if cloud.STATUS.exists():
                state = json.loads(cloud.STATUS.read_text())["state"]
            if state != previous:
                print("Personal reader", state, flush=True)
                previous = state
            try:
                await asyncio.wait_for(done.wait(), 15)
            except TimeoutError:
                pass


def check_settings(*, dashboard=False):
    """Require the owner key in both modes. Keep setup errors behind the lock."""
    problems = []
    checks = (
        (cloud.admin_secret,) if dashboard else (cloud.admin_secret, cloud.credentials)
    )
    for check in checks:
        try:
            check()
        except cloud.SetupError as error:
            problems.append(str(error))
    if problems:
        raise SystemExit(
            "Check Settings > Environment variables. " + " ".join(problems)
        )


def main():
    os.umask(0o077)
    logging.getLogger("telethon").setLevel(logging.CRITICAL)
    dashboard = configure()
    if os.getenv("WATCH_BOT_TOKEN") or os.getenv("RAILWAY_PROJECT_ID"):
        raise cloud.SetupError(
            "This branch is for an owner-operated personal app on FadeHost."
        )
    check_settings(dashboard=dashboard)
    app = cloud.create_app(cloud.Console())
    if dashboard:
        print(
            "Owner dashboard enabled. Phone sign-in available. Disable Web address after setup and restart for background mode.",
            flush=True,
        )
        uvicorn.run(
            app,
            host="0.0.0.0",
            port=int(os.getenv("PORT", "8080")),
            proxy_headers=False,
            access_log=False,
            server_header=False,
            ws="none",
            log_level="error",
        )
    else:
        print("Background mode. No web listener.", flush=True)
        asyncio.run(background(app))


if __name__ == "__main__":
    main()
