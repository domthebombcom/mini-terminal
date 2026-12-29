"""Single-user cloud entry point. This module never imports the legacy web catalog."""

import asyncio
import base64
import fcntl
import io
import json
import logging
import os
import re
import secrets
import shutil
import time
from collections import deque
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs

import qrcode
import uvicorn
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, PlainTextResponse, RedirectResponse
from starlette.routing import Route
from telethon import errors, types

import bot_watch
import cloud_view as ui
import inbox_auth as auth
from cloud_vault import CloudVault, admin_secret
from history_picker import Picker
from inbox import SECURITY_CHAT, SetupError, dialogs, failure
from watch_ocr import check_engine
from watch_store import (
    CONFIG,
    ROOT,
    STATUS,
    Archive,
    dashboard_counts,
    directory,
    folder,
    now,
    settings,
    write_json,
)
from watch_sync import run_service

COOKIE = "__Host-mini"
PAUSED = ROOT / "paused"
TTL = 1200
MIB = 1024 * 1024


def bot_mode():
    return bool(os.getenv("WATCH_BOT_TOKEN"))


def active_account():
    return auth.Login(0, "", "", bot_watch.identity()) if bot_mode() else auth.load()


def signed_in():
    return bot_mode() or CloudVault().path.exists()


def mark(state, detail=""):
    write_json(STATUS, {"state": state, "at": now(), "detail": detail})


def credentials():
    app = os.getenv("TELEGRAM_API_ID", "").strip()
    secret = os.getenv("TELEGRAM_API_HASH", "").strip()
    errors = []
    if not app:
        errors.append("TELEGRAM_API_ID is missing or empty.")
    elif not re.fullmatch(r"[0-9]{1,10}", app) or not 0 < int(app) < 2**31:
        errors.append("TELEGRAM_API_ID must be a valid numeric app ID.")
    if not secret:
        errors.append("TELEGRAM_API_HASH is missing or empty.")
    elif not re.fullmatch(r"[a-zA-Z0-9_-]{1,256}", secret):
        errors.append(
            "TELEGRAM_API_HASH must be the app hash alone, without a label, quotes or spaces."
        )
    if errors:
        raise SetupError(" ".join(errors))
    return int(app), secret


def unusual_hash(secret):
    # Only Telegram can authenticate the pair. This is a copy/paste warning.
    return re.fullmatch(r"[0-9a-fA-F]{32}", secret) is None


def login_phone(value):
    # Accept punctuation from a pasted contact, but never guess a country code.
    phone = re.sub(r"[ ()\u00a0\u202f.\u2010\u2011-]", "", value)
    if len(value) > 48 or not re.fullmatch(r"\+[1-9][0-9]{5,14}", phone):
        raise SetupError(
            "Enter your Telegram number with + and the country code. "
            "For a US number, use +1 followed by ten digits."
        )
    if phone.startswith("+1") and len(phone) != 12:
        raise SetupError("Enter ten digits after +1, including the area code.")
    return phone


def delivery_hint(sent):
    if isinstance(sent, types.auth.SentCodePaymentRequired):
        raise SetupError(
            "Telegram requires payment for this method. No payment was made. Use QR sign-in instead."
        )
    method = sent.type
    if isinstance(method, types.auth.SentCodeTypeApp):
        return "Open the Telegram app and look for a login code in the verified Telegram chat."
    if isinstance(
        method,
        (
            types.auth.SentCodeTypeSms,
            types.auth.SentCodeTypeSmsWord,
            types.auth.SentCodeTypeSmsPhrase,
        ),
    ):
        return "Check your text messages for the Telegram login code."
    if isinstance(method, types.auth.SentCodeTypeCall):
        return "Listen for your login code on the automated phone call from Telegram."
    raise SetupError(
        "Telegram requested a verification method this dashboard does not support. Use QR sign-in instead."
    )


class Authorization:
    def __init__(self):
        self.client = self.task = None
        self.stage = self.image = ""
        self.clear_phone()
        self.deadline = self.next_start = 0

    def clear_phone(self):
        self.phone = self.code_hash = self.hint = ""
        self.mistakes = 0

    async def close(self, revoke=True):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        client = self.client
        self.client = self.task = None
        self.stage = self.image = ""
        self.clear_phone()
        if client:
            try:
                if revoke:
                    with suppress(Exception):
                        async with asyncio.timeout(8):
                            if await client.is_user_authorized():
                                await client.log_out()
            finally:
                await client.disconnect()

    async def advance(self, action, value, *, confirmed=False):
        if action == "cancel":
            await self.close()
            return
        if self.stage and time.monotonic() >= self.deadline:
            await self.close()
            raise SetupError("Sign-in expired. Start again.")
        if self.stage and action in ("phone", "qr"):
            # A double tap or an old tab must not cancel a pending code.
            return
        if not self.stage and action in ("phone", "qr"):
            if time.monotonic() < self.next_start:
                remaining = max(1, int(self.next_start - time.monotonic()) + 1)
                raise SetupError(
                    f"Wait {remaining} seconds before starting another sign-in."
                )
            configured = os.getenv("WATCH_PHONE", "")
            if configured and (action != "phone" or value):
                raise SetupError("Use the number configured in WATCH_PHONE.")
            phone = login_phone(configured or value) if action == "phone" else ""
            api_id, api_hash = credentials()
            if unusual_hash(api_hash) and not confirmed:
                raise SetupError(
                    "Check the saved App api_hash before sending it to Telegram."
                )
            self.client = auth.make_client(api_id, api_hash)
            self.deadline = time.monotonic() + 240
            self.next_start = time.monotonic() + 60
            await self.client.connect()
            if phone:
                sent = await self.client.send_code_request(phone)
                self.hint = delivery_hint(sent)
                self.phone = phone
                self.code_hash = sent.phone_code_hash
                self.stage = "code"
            else:
                token = await self.client.qr_login()
                self.task = asyncio.create_task(token.wait())
                img = io.BytesIO()
                qrcode.make(token.url).save(img, format="PNG")
                self.image = base64.b64encode(img.getvalue()).decode("ascii")
                self.stage = "qr"
            return
        try:
            if action == "check" and self.stage == "qr":
                if not self.task.done():
                    return
                await self.task
            elif self.stage == "code" and action == "code" and value.strip():
                await self.client.sign_in(
                    phone=self.phone, code=value.strip(), phone_code_hash=self.code_hash
                )
            elif self.stage == "password" and action == "password" and value:
                await self.client.sign_in(password=value)
            else:
                raise SetupError("Restart sign-in.")
        except errors.SessionPasswordNeededError:
            self.clear_phone()
            self.stage = "password"
            self.image = ""
            return
        user = await self.client.get_me()
        if not user or user.bot:
            raise SetupError("Use your personal Telegram account.")
        auth.save(auth.Login(*credentials(), self.client.session.save(), user.id))
        await self.close(revoke=False)


class Watcher:
    def __init__(self):
        self.task = None
        self.options = {}
        self.round = ""
        self.owner = None

    def running(self):
        return self.task is not None and not self.task.done()

    async def supervise(self):
        delay = 10
        while not PAUSED.exists():
            try:
                if bot_mode():
                    await bot_watch.run()
                else:
                    await run_service()
                raise ConnectionError()
            except SetupError as exc:
                write_json(PAUSED, {})
                mark("paused", failure(exc))
                return
            except Exception:  # noqa: BLE001 - keep provider details out of responses and logs
                mark(
                    "restarting",
                    "Retrying the worker. Check available storage and Telegram access.",
                )
                await asyncio.sleep(delay)
                delay = min(delay * 2, 300)

    async def stop(self, pause=True):
        if pause:
            write_json(PAUSED, {})
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None
        if pause:
            mark("paused")

    def start(self):
        cfg = settings(active_account().user_id)
        if self.running():
            return
        if shutil.disk_usage(ROOT).free < 64 * MIB:
            raise SetupError(
                "Too little free storage. Download reports and review storage before resuming."
            )
        if not cfg["chats"]:
            raise SetupError("Choose your sources first.")
        PAUSED.unlink(missing_ok=True)
        mark("connecting")
        self.task = asyncio.create_task(self.supervise())

    def reset_choices(self):
        self.options = {}
        self.round = ""
        self.owner = None

    async def select(self, account):
        if bot_mode():
            choices = await bot_watch.discover(self.running())
            if not choices:
                raise SetupError(
                    "Send a test message to your bot or wait for a new channel post, then choose chats again."
                )
            self.options = choices
            self.owner = account.user_id
            self.round = secrets.token_urlsafe(18)
            return
        async with auth.connected(account) as client:
            choices = {
                d.id: auth.clean(d.name or "Unnamed")
                async for d in dialogs(client, account.user_id)
                if d.id != SECURITY_CHAT
                and not getattr(d.entity, "noforwards", False)
                and not getattr(d.entity, "ttl_period", None)
            }
        if not choices:
            raise SetupError("No eligible chats found.")
        self.options = choices
        self.owner = account.user_id
        self.round = secrets.token_urlsafe(18)

    async def configure(self, account, fields):
        if (
            not self.options
            or self.owner != account.user_id
            or fields.get("round") != [self.round]
        ):
            raise SetupError("Your selection expired. Choose your chats again.")
        try:
            chats = sorted(set(map(int, fields.get("chats", []))))
            ocr = sorted(set(map(int, fields.get("ocr", []))))
            days = int(fields["days"][0])
        except (KeyError, IndexError, ValueError):
            raise SetupError("Check chat selection and number of days.") from None
        if (
            not chats
            or not set(ocr) <= set(chats) <= self.options.keys()
            or not 0 <= days <= 100000
        ):
            raise SetupError(
                "Choose at least one chat. Every OCR source must also be watched."
            )
        if fields.get("confirm") != ["yes"] or (
            ocr and fields.get("permit") != ["yes"]
        ):
            raise SetupError("Confirm monitoring and any required OCR permission.")
        if ocr:
            await asyncio.to_thread(check_engine)
        uid = account.user_id
        since = (datetime.now(UTC) - timedelta(days=days)).isoformat() if days else ""
        if os.getenv("MINI_LIVE_ONLY") == "1":
            since = datetime.now(UTC).isoformat()
        cfg = {"user": uid, "chats": chats, "ocr": ocr, "since": since}
        await self.stop()
        old = json.loads(CONFIG.read_text()) if CONFIG.exists() else {}
        archive = Archive(directory(uid))
        try:
            if old.get("since") != since or old.get("user") != uid:
                with archive.db:
                    archive.db.execute("DELETE FROM cursors")
            if not bot_mode():
                archive.reconcile(cfg)
            write_json(CONFIG, cfg)
        finally:
            archive.close()
        self.reset_choices()
        self.start()


class Console:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.worker = Watcher()
        self.auth = Authorization()
        self.history = None
        self.token = self.csrf = self.notice = ""
        self.expiry = 0
        self.attempts = deque(maxlen=10)

    async def expire(self):
        self.token = self.csrf = self.notice = ""
        self.history = None
        self.worker.reset_choices()
        await self.auth.close()

    async def timer(self):
        while True:
            await asyncio.sleep(10)
            async with self.lock:
                if self.token and time.monotonic() >= self.expiry:
                    await self.expire()
                elif self.auth.stage and time.monotonic() >= self.auth.deadline:
                    await self.auth.close()

    def view(self):
        message, self.notice = self.notice, ""
        if not signed_in():
            try:
                _, api_hash = credentials()
            except SetupError as exc:
                return ui.page(ui.setup_help(), self.csrf, str(exc))
            body = ui.signin(
                self.csrf,
                self.auth.stage,
                self.auth.image,
                bool(os.getenv("WATCH_PHONE")),
                check_hash=unusual_hash(api_hash),
                hint=self.auth.hint,
            )
        else:
            uid = active_account().user_id
            cfg = settings(uid) if CONFIG.exists() else {}
            if self.history and self.history.uid == uid and not bot_mode():
                body = ui.history(self.csrf, self.history)
            elif self.worker.options:
                body = ui.choices(
                    self.csrf, self.worker.options, cfg, self.worker.round, bot_mode()
                )
            else:
                status = json.loads(STATUS.read_text()) if STATUS.exists() else {}
                if cfg and not bot_mode() and os.getenv("MINI_LIVE_ONLY") == "1":
                    status = dashboard_counts(directory(uid), status)
                body = ui.dashboard(
                    self.csrf,
                    status,
                    directory(uid),
                    self.worker.running(),
                    shutil.disk_usage(ROOT).free // MIB,
                    bool(cfg),
                    bot_mode(),
                )
        return ui.page(body, self.csrf, message)

    async def action(self, action, fields):
        if not signed_in():
            try:
                if action == "phone" and len(fields.get("value", [])) > 1:
                    raise SetupError("Enter only one phone number.")
                await self.auth.advance(
                    action,
                    fields.get("value", [""])[0],
                    confirmed=fields.get("confirm_hash") == ["yes"],
                )
            except (
                errors.PhoneCodeInvalidError,
                errors.PasswordHashInvalidError,
            ) as exc:
                self.auth.mistakes += 1
                if self.auth.mistakes >= 3:
                    await self.auth.close()
                    raise SetupError(
                        "Too many incorrect entries. Start sign-in again."
                    ) from None
                if isinstance(exc, errors.PhoneCodeInvalidError):
                    raise SetupError(
                        "Incorrect code. Retry with the latest code from Telegram."
                    ) from None
                raise SetupError(
                    "Check your Telegram two-step password and try again."
                ) from None
            except errors.PhoneCodeExpiredError:
                await self.auth.close()
                raise SetupError(
                    "The Telegram code expired. Start sign-in again."
                ) from None
            except (errors.PhoneNumberInvalidError, errors.PhoneNumberUnoccupiedError):
                await self.auth.close()
                raise SetupError(
                    "Check the number and country code for your existing Telegram account."
                ) from None
            except errors.FloodWaitError as exc:
                self.auth.next_start = max(
                    self.auth.next_start, time.monotonic() + exc.seconds
                )
                await self.auth.close()
                raise
            except (errors.ApiIdInvalidError, errors.ConnectionApiIdInvalidError):
                await self.auth.close()
                raise SetupError(
                    "Telegram rejected the app credentials. Check that App api_id and App api_hash "
                    "come from the same app at my.telegram.org/apps, then update FadeHost settings."
                ) from None
            except errors.ApiIdPublishedFloodError:
                await self.auth.close()
                raise SetupError(
                    "Telegram has restricted this app ID. Stop and check the app with Telegram."
                ) from None
            except BaseException:
                await self.auth.close()
                raise
            return
        account = active_account()
        if action in {"history", "preview", "older", "save_history"}:
            if bot_mode() or os.getenv("MINI_LIVE_ONLY") != "1":
                raise SetupError("History requires a personal live reader.")
            if action == "history":
                self.worker.reset_choices()
                self.history = await Picker.open(account)
            elif self.history:
                self.notice = await self.history.act(account, action, fields)
            else:
                raise SetupError("Open Import history again.")
        elif action == "choose":
            self.history = None
            await self.worker.select(account)
        elif action == "back":
            self.history = None
            self.worker.reset_choices()
        elif action == "start":
            await self.worker.configure(account, fields)
        elif action == "pause":
            await self.worker.stop()
        elif action == "resume":
            self.worker.start()
        elif action == "logout" and not bot_mode() and fields.get("confirm") == ["yes"]:
            await self.worker.stop()
            await auth.logout(account)
            CONFIG.unlink(missing_ok=True)
            STATUS.unlink(missing_ok=True)
            await self.expire()
        else:
            raise SetupError("Refresh the page and try again.")

    async def dispatch(self, request, fields):
        t = time.monotonic()
        if self.token and t >= self.expiry:
            await self.expire()
        action = fields.get("action", [""])[0]
        if request.method == "POST" and action == "unlock":
            while self.attempts and self.attempts[0] <= t - 300:
                self.attempts.popleft()
            if len(self.attempts) >= 10:
                return PlainTextResponse("Wait five minutes.", 429)
            if not secrets.compare_digest(
                fields.get("key", [""])[0].encode(), admin_secret()
            ):
                self.attempts.append(t)
                return ui.locked("Check your dashboard key.")
            await self.expire()
            self.token = secrets.token_urlsafe(32)
            self.csrf = secrets.token_urlsafe(32)
            self.expiry = t + TTL
            self.attempts.clear()
            response = RedirectResponse("/", 303)
            response.set_cookie(
                COOKIE,
                self.token,
                secure=True,
                httponly=True,
                samesite="strict",
                max_age=TTL,
            )
            return response
        if not self.token or not secrets.compare_digest(
            request.cookies.get(COOKIE, "").encode(), self.token.encode()
        ):
            return (
                ui.locked()
                if request.url.path == "/" and request.method == "GET"
                else PlainTextResponse("Locked", 403)
            )
        if request.method == "GET":
            if request.url.path == "/":
                return self.view()
            name = request.path_params["name"]
            kind = request.path_params["kind"]
            if kind not in ("daily", "posts") or not re.fullmatch(
                r"[0-9]{4}-[0-9]{2}\.csv", name
            ):
                return PlainTextResponse("Missing", 404)
            root = directory(active_account().user_id) / "Review"
            p = (root / "Daily" if kind == "daily" else root) / name
            if not p.is_file() or p.is_symlink():
                return PlainTextResponse("Missing", 404)
            return FileResponse(p, filename=f"{kind}-{name}", media_type="text/csv")
        if not secrets.compare_digest(
            fields.get("csrf", [""])[0].encode(), self.csrf.encode()
        ):
            return PlainTextResponse("Invalid session", 403)
        if action == "lock":
            await self.expire()
        else:
            try:
                async with asyncio.timeout(100):
                    await self.action(action, fields)
            except TimeoutError:
                self.notice = "Operation timed out or QR expired. Retry in a minute."
            except Exception as exc:  # noqa: BLE001 - use the redacted error translator
                self.notice = failure(exc)
        response = RedirectResponse("/", 303)
        if not self.token:
            response.delete_cookie(
                COOKIE, secure=True, httponly=True, samesite="strict"
            )
        return response

    async def endpoint(self, request: Request):
        railway = os.getenv("RAILWAY_PUBLIC_DOMAIN", "")
        domain = railway or os.getenv("WATCH_HOST", "")
        pattern = (
            r"[a-z0-9-]+\.up\.railway\.app" if railway else r"[a-z0-9.-]+\.[a-z]{2,}"
        )
        if (
            not re.fullmatch(pattern, domain)
            or request.headers.get("host") != domain
            or request.headers.get("x-forwarded-proto") != "https"
            or request.url.query
        ):
            return PlainTextResponse("Use the assigned HTTPS address.", 403)
        fields = {}
        if request.method == "POST":
            if request.headers.getlist("origin") != ["https://" + domain]:
                return ui.form_error(
                    "The browser did not confirm this form came from the dashboard. "
                    "Open a fresh dashboard page in Safari or Chrome and try again."
                )
            types = request.headers.getlist("content-type")
            if (
                len(types) != 1
                or types[0].partition(";")[0].strip().lower()
                != "application/x-www-form-urlencoded"
            ):
                return ui.form_error(
                    "The browser sent an unsupported form format. "
                    "Open the dashboard again and use the button on the page."
                )
            raw = bytearray()
            async with asyncio.timeout(12):
                async for chunk in request.stream():
                    if len(raw) + len(chunk) > 65536:
                        return PlainTextResponse("Form too large.", 413)
                    raw.extend(chunk)
            fields = parse_qs(raw.decode("utf-8"), max_num_fields=4500)
        async with self.lock:
            return await self.dispatch(request, fields)


def create_app(console):
    @asynccontextmanager
    async def lifespan(app):
        if (
            os.getenv("MINI_CLOUD") != "1"
            or ROOT.as_posix() != "/data/private"
            or (
                os.getenv("RAILWAY_PROJECT_ID")
                and os.getenv("RAILWAY_VOLUME_MOUNT_PATH") != "/data"
            )
        ):
            raise SetupError("Mount a private volume at /data.")
        folder(ROOT)
        admin_secret()
        if bot_mode():
            bot_watch.identity()
        elif os.getenv("RAILWAY_PROJECT_ID") or os.getenv("RAILWAY_PUBLIC_DOMAIN"):
            raise SetupError(
                "Use a dedicated Telegram bot on Railway. Set WATCH_BOT_TOKEN."
            )
        elif not os.getenv("WATCH_HOST"):
            credentials()
        with (ROOT / "cloud.lock").open("a") as file:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if CONFIG.exists() and signed_in() and not PAUSED.exists():
                try:
                    console.worker.start()
                except SetupError as exc:
                    mark("needs attention", failure(exc))
            timer = asyncio.create_task(console.timer())
            try:
                yield
            finally:
                timer.cancel()
                await asyncio.gather(timer, return_exceptions=True)
                await console.worker.stop(pause=False)
                await console.expire()

    routes = [
        Route("/", console.endpoint, methods=["GET", "POST"]),
        Route("/{kind}/{name}", console.endpoint, methods=["GET"]),
    ]
    app = Starlette(routes=routes, lifespan=lifespan)

    async def privacy(request, call_next):
        try:
            r = await call_next(request)
        except Exception:  # noqa: BLE001 - keep provider details out of responses and logs
            r = PlainTextResponse(
                "Unavailable. Check your private service configuration.", 503
            )
        r.headers.update(
            {
                "Cache-Control": "no-store, private",
                # no-referrer turns the Origin of a native form POST into null.
                # Preserve it on our own pages only, never on external links.
                "Referrer-Policy": "same-origin",
                "X-Frame-Options": "DENY",
                "X-Content-Type-Options": "nosniff",
                "Strict-Transport-Security": "max-age=31536000",
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
            }
        )
        return r

    app.add_middleware(BaseHTTPMiddleware, dispatch=privacy)
    return app


if __name__ == "__main__":
    os.umask(0o077)
    logging.getLogger("telethon").setLevel(logging.CRITICAL)
    uvicorn.run(
        create_app(Console()),
        host="0.0.0.0",
        port=int(os.getenv("PORT", "8080")),
        access_log=False,
        proxy_headers=False,
        server_header=False,
        ws="none",
        log_level="error",
    )
