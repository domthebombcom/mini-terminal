"""Private Mac setup and service control. No HTTP listener and no login tokens on disk."""

import argparse
import asyncio
import json
import logging
import os
import plistlib
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from inbox import SECURITY_CHAT, SetupError, dialogs, failure
from inbox_auth import (
    ACCOUNT,
    SERVICE,
    clean,
    connected,
    load,
    select_rows,
    sign_in,
    vault,
)
from watch_store import (
    CONFIG,
    ROOT,
    STATUS,
    Archive,
    directory,
    folder,
    now,
    settings,
    write_json,
)

LABEL = "local.miniterminal.telegram-watch"
PLIST = Path.home() / "Library" / "LaunchAgents" / (LABEL + ".plist")


def check_engine():
    from watch_ocr import check_engine as probe

    return probe()


def target():
    return f"gui/{os.getuid()}"


def plist():
    return {
        "Label": LABEL,
        "ProgramArguments": [sys.executable, str(Path(__file__).resolve()), "service"],
        "WorkingDirectory": str(Path(__file__).resolve().parent),
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ThrottleInterval": 90,
        "Umask": 0o077,
        "ProcessType": "Background",
        "EnvironmentVariables": {
            "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            "PYTHONNOUSERSITE": "1",
        },
    }


def launch(*args):
    return subprocess.run(
        ["/bin/launchctl", *args], capture_output=True, check=False
    ).returncode


def running():
    return sys.platform == "darwin" and launch("print", target() + "/" + LABEL) == 0


def stop():
    if sys.platform != "darwin":
        raise SetupError("Stop the foreground watcher with Control-C.")
    if running() and launch("bootout", target() + "/" + LABEL):
        raise SetupError(
            "Could not unload the watch agent. Check your Mac’s Login Items."
        )
    PLIST.unlink(missing_ok=True)
    write_json(STATUS, {"state": "stopped", "at": now()})
    print("Background watching disabled. Your local history remains private on disk.")


def show():
    if not STATUS.exists():
        print("No previous run.")
        return
    s = json.loads(STATUS.read_text())
    print("Status", s["state"], "at", s["at"])
    if s.get("detail"):
        print(s["detail"])
    if s.get("selected"):
        print(
            f"Available chats {s['available']}/{s['selected']}   History finished {s['backfill_complete']}/{s['selected']}"
        )
        print(f"Photo processing enabled for {s['ocr_chats']} chats.")
        for key, val in s["archive"].items():
            print(f"  {key}   {val:,}")
        for cid, msg in s["issues"].items():
            print(cid, msg)
        if s["last_scan"]:
            print("Latest successful scan", max(s["last_scan"].values()))
        if (datetime.now(UTC) - datetime.fromisoformat(s["at"])).total_seconds() > 120:
            print(
                "Status is older than two minutes. Check the agent, network and any Telegram wait."
            )
    if sys.platform == "darwin":
        print("Login agent loaded" if running() else "No login agent loaded")


def start():
    if sys.platform != "darwin":
        raise SetupError("Use the run command in a foreground terminal.")
    account = load()
    cfg = settings(account.user_id)
    if cfg["ocr"]:
        print("Local OCR test passed using", check_engine())
    if running():
        stop()
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    if PLIST.is_symlink():
        raise SetupError("Check the LaunchAgent path.")
    if PLIST.exists() and plistlib.loads(PLIST.read_bytes()).get("Label") != LABEL:
        raise SetupError("An unrelated job already exists at this location.")
    # Do not change the permissions of the user's shared LaunchAgents directory.
    temp = PLIST.with_suffix(".new")
    with temp.open("xb") as f:
        plistlib.dump(plist(), f)
    os.replace(temp, PLIST)
    write_json(STATUS, {"state": "starting", "at": now()})
    if launch("bootstrap", target(), str(PLIST)):
        PLIST.unlink(missing_ok=True)
        raise SetupError(
            "macOS did not load the agent. Try the run command in a terminal."
        )
    print("Checking the background connection…")
    for _ in range(30):
        time.sleep(1)
        current = json.loads(STATUS.read_text())
        if current["state"] in (
            "connected",
            "needs attention",
            "Telegram rate limit",
            "reconnecting",
        ):
            break
    show()
    print(
        "Review files appear after the first capture in",
        directory(account.user_id) / "Review",
    )


async def configure():
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise SetupError("Run setup in your own interactive terminal.")
    if running():
        print("Stopping the old selection before changing access.")
        stop()
    account = load() if vault().get_password(SERVICE, ACCOUNT) else await sign_in()
    uid = account.user_id
    async with connected(account) as client:
        choices = [
            d
            async for d in dialogs(client, uid)
            if d.id != SECURITY_CHAT
            and not getattr(d.entity, "noforwards", False)
            and not getattr(d.entity, "ttl_period", None)
        ]
    if not choices:
        raise SetupError("Telegram returned no eligible chats.")
    print(
        "Choose only chats you have permission to monitor. Telegram sign-in authorizes the full account."
    )
    print(
        "The watcher stores incoming text and OCR locally. This does not enable any ChatGPT access."
    )
    for i, d in enumerate(choices, 1):
        print(f"{i:>4}  {clean(d.name or 'Unnamed')}  [{d.id}]")
    selection = input(
        "Chat numbers separated by commas, or ALL for every chat listed > "
    ).strip()
    selected = (
        [d.id for d in choices]
        if selection == "ALL"
        else select_rows(choices, selection)
    )
    if not selected:
        raise SetupError("No chats selected. Setup cancelled.")
    subset = [d for d in choices if d.id in selected]
    print("\nSaved locally in plain text. Originals are discarded after processing.")
    print(
        "Telegram restricts AI/ML use. Enable recognition only where authorized for these specific"
    )
    print(
        "chats and contents, including any required permissions and ongoing participant consent."
    )
    print(
        "See https://core.telegram.org/api/terms and https://telegram.org/tos/content-licensing"
    )
    for i, d in enumerate(subset, 1):
        print(f"{i:>4}  {clean(d.name or 'Unnamed')}  [{d.id}]")
    raw = input(
        "Type ALLOW for OCR in all listed chats, their new numbers for a subset, or none > "
    ).strip()
    if not raw:
        raise SetupError("No OCR choice made. Setup cancelled.")
    ocr = selected if raw == "ALLOW" else select_rows(subset, raw)
    if ocr and raw != "ALLOW":
        print(
            "OCR selection:",
            ", ".join(clean(d.name or "Unnamed") for d in subset if d.id in ocr),
        )
        if (
            input("Type ALLOW to confirm permission for this selection > ").strip()
            != "ALLOW"
        ):
            raise SetupError("Setup cancelled.")
    days = input("History in days, 0 for all accessible history [0] > ").strip() or "0"
    if not days.isdecimal() or int(days) > 100000:
        raise SetupError("Enter a whole number of days.")
    since = (
        (datetime.now(UTC) - timedelta(days=int(days))).isoformat() if int(days) else ""
    )
    cfg = {"user": uid, "chats": selected, "ocr": ocr, "since": since}
    if ocr:
        print("Photo processing verified with", check_engine())
    print(
        "Telegram returned your selected chats. Local review files will contain private data."
    )
    if sys.platform == "darwin":
        print(
            "START also installs a personal login agent that runs while you are signed in."
        )
    if input("Type START to save and run > ").strip() != "START":
        raise SetupError("Cancelled.")
    archive = Archive(directory(uid))
    try:
        old = json.loads(CONFIG.read_text()) if CONFIG.exists() else {}
        if old.get("since") != since or old.get("user") != uid:
            with archive.db:
                archive.db.execute("DELETE FROM cursors")
        archive.reconcile(cfg)
        write_json(CONFIG, cfg)
    finally:
        archive.close()
    print("Watch settings saved. To turn watching off, use Stop in this launcher.")


async def service():
    import fcntl

    from watch_sync import run_service

    with (ROOT / "watch.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SetupError("A watcher is already running.") from None
        task = asyncio.current_task()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, task.cancel)
        try:
            await run_service()
        except asyncio.CancelledError:
            write_json(STATUS, {"state": "stopped", "at": now()})
        except Exception as exc:
            write_json(
                STATUS,
                {"state": "needs attention", "at": now(), "detail": failure(exc)},
            )
            raise


def main():
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    folder(ROOT)
    ops = {
        "setup": "Connect, choose chats and start",
        "status": "Check status",
        "review": "Open private CSV folder",
        "stop": "Disable background watching",
        "start": "Start with saved selection",
        "retry": "Retry failed photos",
        "test": "Test local image recognition",
        "run": "Run here until Control-C",
    }
    p = argparse.ArgumentParser(description="Mini Terminal personal Telegram watcher")
    p.add_argument("command", nargs="?", choices=[*ops, "service"])
    cmd = p.parse_args().command
    if not cmd:
        if not CONFIG.exists():
            cmd = "setup"
        else:
            show()
            for i, text in enumerate(ops.values(), 1):
                print(i, text)
            choice = input("Select a number or Enter to quit > ").strip()
            if not choice:
                return
            if choice not in map(str, range(1, len(ops) + 1)):
                raise SetupError("Invalid choice.")
            cmd = list(ops)[int(choice) - 1]
    if cmd == "setup":
        asyncio.run(configure())
        cmd = "start" if sys.platform == "darwin" else "run"
    if cmd == "start":
        start()
    elif cmd == "stop":
        stop()
    elif cmd == "test":
        print("Local test passed using", check_engine())
    elif cmd == "status":
        show()
    elif cmd == "review":
        path = directory(load().user_id) / "Review"
        if not path.exists():
            raise SetupError("No captures yet. Check Status.")
        if sys.platform == "darwin":
            subprocess.run(["/usr/bin/open", str(path)], check=True)
        print(path)
    elif cmd == "retry":
        uid = load().user_id
        cfg = settings(uid)
        a = Archive(directory(uid))
        try:
            with a.db:
                for cid in cfg["ocr"]:
                    a.db.execute(
                        """UPDATE posts SET tries=0,due=0,image_status='queued'
                       WHERE state='current' AND chat_id=? AND image_status IN ('failed','no text','invalid image')""",
                        (cid,),
                    )
            print("Eligible failures queued. Keep the watcher running.")
        finally:
            a.close()
    elif cmd in ("run", "service"):
        if cmd == "run":
            print(
                "Watching in this terminal. Control-C stops capture. Check status in another window."
            )
        asyncio.run(service())


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        sys.exit(130)
    except Exception as exc:  # noqa: BLE001 - conceal third-party exception details
        print(failure(exc), file=sys.stderr)
        sys.exit(1)
