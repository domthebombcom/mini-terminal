"""Synthetic Telegram data only. Exercise the browser endpoints without calling Telegram."""

import asyncio
import csv
import io
import json
import os
import re
import secrets
import tempfile
import unittest
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, patch

import httpx
from telethon import errors, functions, types, utils

import cloud
import cloud_vault
import inbox_auth as auth
import watch_store as db
import watch_sync

DOMAIN = "mini-test.up.railway.app"
ORIGIN = "https://" + DOMAIN
PEER = types.PeerChannel(769)
CID = utils.get_peer_id(PEER)
CHAT = Obj(id=CID, entity=Obj(), name="<script>demo</script>", is_user=False)
UID = 789
CFG = {"chats": [CID], "ocr": [], "user": UID, "since": ""}


class FakeClient:
    def __init__(self):
        self.session = Obj(save=lambda: "synthetic-session-only")
        self.connect = AsyncMock()
        self.disconnect = AsyncMock()
        self.is_user_authorized = AsyncMock(return_value=False)
        self.get_me = AsyncMock(return_value=Obj(id=UID, bot=False))
        self.send_code_request = AsyncMock(
            return_value=types.auth.SentCode(types.auth.SentCodeTypeApp(5), "mock")
        )
        self.sign_in = AsyncMock()
        self.qr_login = AsyncMock(return_value=Obj(url="mock-qr", wait=AsyncMock()))

    async def __call__(self, request):
        return await self.request(request)

    async def iter_dialogs(self, **kwargs):
        yield getattr(self, "dialog", CHAT)
        yield Obj(id=4, name="excluded", entity=Obj(noforwards=True))
        yield Obj(id=UID, name="self", entity=Obj())


class CloudTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.key = secrets.token_urlsafe(42)
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "MINI_CLOUD": "1",
                    "RAILWAY_PUBLIC_DOMAIN": DOMAIN,
                    "WATCH_ADMIN_KEY": self.key,
                    "TELEGRAM_API_ID": "1234",
                    "TELEGRAM_API_HASH": "b" * 32,
                    "WATCH_PHONE": "",
                },
            )
        )
        for mod in [db, cloud, watch_sync, cloud_vault]:
            for attr, value in {
                "ROOT": self.root,
                "CONFIG": self.root / "watch.json",
                "STATUS": self.root / "state.json",
                "PAUSED": self.root / "paused",
            }.items():
                if hasattr(mod, attr):
                    self.enterContext(patch.object(mod, attr, value))
        self.c = cloud.Console()
        self.addAsyncCleanup(self.c.worker.stop, False)
        self.addAsyncCleanup(self.c.expire)
        self.fake = FakeClient()
        self.enterContext(patch.object(auth, "make_client", return_value=self.fake))

        @asynccontextmanager
        async def connect(acct):
            yield self.fake

        self.enterContext(patch.object(auth, "connected", connect))

        async def run():
            await asyncio.Event().wait()

        self.enterContext(patch.object(cloud, "run_service", run))
        self.app = cloud.create_app(self.c)
        self.web = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url=ORIGIN,
            headers={"X-Forwarded-Proto": "https", "Origin": ORIGIN},
        )
        self.addAsyncCleanup(self.web.aclose)

    async def post(self, action, **kw):
        response = await self.web.post(
            "/", data={"action": action, "csrf": self.c.csrf, **kw}
        )
        self.assertEqual(response.status_code, 303, response.text[:150])
        return response

    def save(self):
        auth.save(auth.Login(123, "fake-apihash", "synthetic-session-only", UID))

    async def unlock(self):
        r = await self.post("unlock", key=self.key)
        self.assertIn("HttpOnly", r.headers["set-cookie"])
        self.assertIn("Secure", r.headers["set-cookie"])
        self.assertIn("samesite=strict", r.headers["set-cookie"].lower())

    async def test_fadehost_form_policy_allows_unlock_and_authenticated_posts(self):
        # Model the Fetch rule for native, same-origin HTML form submissions.
        # No injected Origin on GET, derive the POST headers from the served page.
        host = "reader-test.fadehost.app"
        origin = "https://" + host
        del os.environ["RAILWAY_PUBLIC_DOMAIN"]
        os.environ["WATCH_HOST"] = host
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url=origin,
            headers={"X-Forwarded-Proto": "https"},
        ) as browser:
            page = await browser.get("/")
            for action in ("unlock", "qr", "check", "lock"):
                self.assertEqual(page.status_code, 200)
                self.assertIn(f'name="action" value="{action}"', page.text)
                self.assertIn('enctype="application/x-www-form-urlencoded"', page.text)
                policy = page.headers["referrer-policy"]
                self.assertIn(f'<meta name="referrer" content="{policy}">', page.text)
                post_origin = "null" if policy == "no-referrer" else origin
                fields = {"action": action}
                if action == "unlock":
                    fields["key"] = self.key
                else:
                    fields["csrf"] = re.search(
                        r'name="csrf" value="([^"]+)"', page.text
                    )[1]
                response = await browser.post(
                    "/",
                    data=fields,
                    headers={"Origin": post_origin, "Sec-Fetch-Site": "same-origin"},
                )
                self.assertEqual(response.status_code, 303, response.text[:110])
                self.assertEqual(response.headers["location"], "/")
                self.assertEqual(policy, "same-origin")
                self.assertNotIn(self.key, response.text)
                page = await browser.get("/")
            self.assertIn("Unlock your dashboard", page.text)
            self.assertFalse(self.c.token)
            self.assertTrue(cloud.signed_in())

    async def test_hidden_foreign_and_duplicate_origins_cannot_unlock(self):
        del self.web.headers["origin"]
        for origins in ([], ["null"], ["https://elsewhere.invalid"], [ORIGIN, ORIGIN]):
            headers = [("Origin", o) for o in origins]
            headers.append(("Sec-Fetch-Site", "same-origin"))
            r = await self.web.post(
                "/", data={"action": "unlock", "key": self.key}, headers=headers
            )
            self.assertEqual(r.status_code, 403)
            self.assertIn('href="/">Reopen dashboard', r.text)
            self.assertNotIn("set-cookie", r.headers)
            self.assertNotIn(self.key, r.text)
            self.assertFalse(self.c.token)
            self.assertFalse(self.c.attempts)

    async def test_form_encoding_normalized_but_wrong_types_still_blocked(self):
        for mime in ("text/plain", "application/json", "multipart/form-data"):
            r = await self.web.post(
                "/",
                data={"action": "unlock", "key": self.key},
                headers={"Content-Type": mime},
            )
            self.assertEqual(r.status_code, 403)
            self.assertFalse(self.c.token)
        r = await self.web.post(
            "/",
            data={"action": "unlock", "key": self.key},
            headers={
                "Content-Type": "Application/X-Www-Form-Urlencoded ; charset=UTF-8"
            },
        )
        self.assertEqual(r.status_code, 303)
        self.assertTrue(self.c.token)

    async def test_deny_anonymous_bad_origin_bad_host_and_missing_csrf(self):
        self.save()
        self.assertEqual((await self.web.get("/daily/2025-08.csv")).status_code, 403)
        response = await self.web.get("/")
        self.assertIn("Unlock", response.text)
        self.assertIn("no-store", response.headers["cache-control"])
        for headers in (
            {"host": "bad.example"},
            {"x-forwarded-proto": "http"},
            {"origin": "https://elsewhere.invalid"},
        ):
            self.assertEqual(
                (
                    await self.web.post(
                        "/", data={"action": "unlock", "key": self.key}, headers=headers
                    )
                ).status_code,
                403,
            )
        self.assertFalse(self.c.token)
        await self.unlock()
        self.assertEqual(
            (await self.web.post("/", data={"action": "choose"})).status_code, 403
        )

    async def test_rate_limit_and_no_password_echo(self):
        for i in range(10):
            r = await self.web.post(
                "/", data={"action": "unlock", "key": "incorrect-secret"}
            )
            self.assertNotIn("incorrect-secret", r.text)
        self.assertEqual(
            (
                await self.web.post("/", data={"action": "unlock", "key": self.key})
            ).status_code,
            429,
        )

    async def test_phone_login_two_step_and_sealed_reopen(self):
        os.environ["WATCH_PHONE"] = "+12025550198"
        await self.unlock()
        await self.post("phone")
        self.fake.sign_in.side_effect = [
            errors.SessionPasswordNeededError(request=None),
            None,
        ]
        await self.post("code", value="fake-code")
        self.assertEqual(self.c.auth.stage, "password")
        await self.post("password", value="fake-pass")
        path = cloud_vault.CloudVault().path
        contents = path.read_bytes()
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        for s in ("fake-code", "fake-pass", "synthetic-session-only", self.key):
            self.assertNotIn(s.encode(), contents)
        self.assertEqual(auth.load().user_id, UID)
        with (
            patch.dict(os.environ, {"WATCH_ADMIN_KEY": secrets.token_urlsafe(40)}),
            self.assertRaises(cloud.SetupError),
        ):
            auth.load()

    async def test_owner_phone_entry_with_unusual_hash_and_two_step(self):
        os.environ["TELEGRAM_API_HASH"] = "a" * 26
        typed = "+1 (202) 555‑0198"
        phone = "+12025550198"
        self.assertNotIn('type="tel"', (await self.web.get("/")).text)
        response = await self.web.post("/", data={"action": "phone", "value": typed})
        self.assertEqual(response.status_code, 403)
        await self.unlock()
        page = (await self.web.get("/")).text
        self.assertLess(page.index("Send login code"), page.index("Show sign-in QR"))
        entry = next(f for f in page.split("</form>") if "Send login code" in f)
        for token in (
            'name="action" value="phone"',
            'type="tel" name="value"',
            'name="confirm_hash"',
        ):
            self.assertIn(token, entry)
        await self.post("phone", value=typed)
        self.fake.connect.assert_not_awaited()
        await self.post("phone", value=typed, confirm_hash="yes")
        await self.post("phone", value="+12025550120", confirm_hash="yes")
        self.fake.send_code_request.assert_awaited_once_with(phone)
        self.fake.qr_login.assert_not_awaited()
        page = (await self.web.get("/")).text
        self.assertIn("verified Telegram chat", page)
        self.assertIn('autocomplete="one-time-code"', page)
        for token in [typed, phone, "mock", "confirm_hash"]:
            self.assertNotIn(token, page)
        self.fake.sign_in.side_effect = [
            errors.PhoneCodeInvalidError(request=None),
            errors.SessionPasswordNeededError(request=None),
            None,
        ]
        await self.post("code", value="99999")
        self.assertIn("Incorrect code", (await self.web.get("/")).text)
        await self.post("code", value="01234", phone="+12025550120")
        self.fake.sign_in.assert_awaited_with(
            phone=phone, code="01234", phone_code_hash="mock"
        )
        self.assertEqual(self.c.auth.stage, "password")
        self.assertFalse(self.c.auth.phone or self.c.auth.code_hash)
        await self.post("password", value="synthetic-password")
        self.assertEqual(auth.load().user_id, UID)
        record = auth.vault().get_password(auth.SERVICE, auth.ACCOUNT)
        for token in [phone, typed, "01234", "synthetic-password", "mock"]:
            self.assertNotIn(token, record)
        self.assertFalse(os.environ["WATCH_PHONE"])

    async def test_only_valid_owner_phone_requests_may_connect(self):
        await self.unlock()
        for value in (
            "",
            "2025550198",
            "+1202555",
            "+1abc2025550198",
            "+0 1234567",
            "+1234567890123456",
            "+44+123456",
            ["+12025550121", "+12025550120"],
        ):
            await self.post("phone", value=value)
            self.assertIn("Send login code", (await self.web.get("/")).text)
        with patch.dict(os.environ, {"WATCH_PHONE": "+12025550198"}):
            page = (await self.web.get("/")).text
            self.assertNotIn('type="tel"', page)
            self.assertNotIn("Show sign-in QR", page)
            self.assertNotIn("+12025550198", page)
            await self.post("phone", value="+12025550120")
            await self.post("qr")
        self.fake.connect.assert_not_awaited()

    async def test_sms_cleanup_and_throttle(self):
        await self.unlock()
        self.fake.send_code_request.return_value = types.auth.SentCode(
            types.auth.SentCodeTypeSms(5), "private-token"
        )
        await self.post("phone", value="+44 7700 900123")
        self.assertIn("text messages", (await self.web.get("/")).text)
        await self.post("cancel")
        self.assertFalse(
            self.c.auth.phone or self.c.auth.code_hash or self.c.auth.client
        )
        await self.post("phone", value="+44 7700 900123")
        self.fake.send_code_request.assert_awaited_once()
        self.assertIn("Wait ", (await self.web.get("/")).text)
        self.c.auth.next_start = 0
        await self.post("phone", value="+44 7700 900123")
        await self.post("lock")
        self.assertFalse(
            self.c.auth.phone or self.c.auth.code_hash or self.c.auth.client
        )
        self.assertFalse(cloud.signed_in())

    async def test_unsupported_delivery_or_bad_credentials_never_show_a_code_prompt(
        self,
    ):
        await self.unlock()
        for outcome, message in [
            (
                types.auth.SentCodePaymentRequired(
                    "test", "mock", "a", "b", 1, "USD", 1
                ),
                "No payment",
            ),
            (
                types.auth.SentCode(
                    types.auth.SentCodeTypeSetUpEmailRequired(), "mock"
                ),
                "does not support",
            ),
            (errors.ApiIdInvalidError(request=None), "Telegram rejected"),
            (errors.PhoneNumberInvalidError(request=None), "country code"),
        ]:
            self.c.auth.next_start = 0
            self.fake.send_code_request.side_effect = [outcome]
            await self.post("phone", value="+12025550198")
            page = (await self.web.get("/")).text
            self.assertIn(message, page)
            self.assertNotIn("One-time code", page)
            self.assertNotIn("12025550198", page)
            self.assertFalse(
                self.c.auth.phone or self.c.auth.client or cloud.signed_in()
            )

    async def test_expired_pending_code_does_not_create_session(self):
        await self.unlock()
        await self.post("phone", value="+12025550198")
        self.c.auth.deadline = 0
        await self.post("code", value="01234")
        self.fake.sign_in.assert_not_awaited()
        self.assertFalse(self.c.auth.phone or self.c.auth.client or cloud.signed_in())
        self.assertIn("expired", (await self.web.get("/")).text)

    async def test_qr_selection_resume_lock_and_pause(self):
        await self.unlock()
        await self.post("qr")
        self.assertIn("data:image/png;base64", (await self.web.get("/")).text)
        await self.post("check")
        self.assertEqual(auth.load().user_id, UID)
        await self.post("choose")
        page = (await self.web.get("/")).text
        self.assertNotIn("excluded", page)
        self.assertNotIn("<script>", page)
        self.assertIn("&lt;script&gt;", page)
        fields = {
            "round": self.c.worker.round,
            "days": "7",
            "confirm": "yes",
            "chats": str(CID),
        }
        await self.post("start", **fields, ocr=str(CID))
        self.assertFalse(cloud.CONFIG.exists())
        await self.post("start", **fields, ocr="4", permit="yes")
        self.assertFalse(cloud.CONFIG.exists())
        await self.post("start", **fields)
        self.assertTrue(self.c.worker.running())
        self.assertEqual(db.settings(UID)["chats"], [CID])
        await self.post("lock")
        self.assertTrue(self.c.worker.running())
        self.assertIn("Unlock", (await self.web.get("/")).text)
        await self.unlock()
        await self.post("pause")
        self.assertTrue(cloud.PAUSED.exists())
        self.assertFalse(self.c.worker.running())
        await self.post("resume")
        self.assertFalse(cloud.PAUSED.exists())
        self.assertTrue(self.c.worker.running())

    async def test_protected_report_path_and_session_expiry(self):
        self.save()
        a = db.Archive(db.directory(UID))
        self.addCleanup(a.close)
        a.ingest(
            UID,
            CHAT,
            types.Message(
                id=4,
                date=datetime(2025, 8, 1, 12, tzinfo=UTC),
                peer_id=PEER,
                message="HARBOR +5",
                post=True,
            ),
            [],
        )
        a.export()
        await self.unlock()
        for kind in ("daily", "posts"):
            r = await self.web.get(f"/{kind}/2025-08.csv")
            self.assertEqual(r.status_code, 200, r.text[:100])
            self.assertIn("HARBOR +5", r.text)
            self.assertIn("attachment", r.headers["content-disposition"])
        self.assertEqual((await self.web.get("/posts/watch.sqlite3")).status_code, 404)
        self.c.expiry = 0
        self.assertEqual((await self.web.get("/daily/2025-08.csv")).status_code, 403)

    async def test_low_space_stops_without_wiping(self):
        self.save()
        db.write_json(db.CONFIG, CFG)
        with (
            patch.object(cloud.shutil, "disk_usage", return_value=Obj(free=8)),
            self.assertRaises(cloud.SetupError),
        ):
            self.c.worker.start()
        self.assertEqual(db.settings(UID), CFG)

    async def test_crash_retries_and_bad_session_pauses(self):
        self.save()
        db.write_json(db.CONFIG, CFG)
        run = AsyncMock(
            side_effect=[ConnectionError(), cloud.SetupError("authorization changed")]
        )
        with (
            patch.object(cloud, "run_service", run),
            patch.object(asyncio, "sleep", AsyncMock()),
        ):
            await self.c.worker.supervise()
        self.assertEqual(run.await_count, 2)
        self.assertTrue(cloud.PAUSED.exists())
        self.assertEqual(json.loads(db.STATUS.read_text())["state"], "paused")

    async def test_fail_closed_without_volume(self):
        with self.assertRaises(cloud.SetupError):
            async with self.app.router.lifespan_context(self.app):
                self.fail("started without persistent volume")

    async def test_bot_http_to_ocr_duplicate_and_report(self):
        import io

        from PIL import Image, ImageDraw, ImageFont

        import bot_watch

        os.environ["WATCH_BOT_TOKEN"] = "123456:" + secrets.token_urlsafe(34)
        photo = Image.new("RGB", (860, 195), "white")
        ImageDraw.Draw(photo).text(
            (15, 40), "OVER 212.5", fill="black", font=ImageFont.load_default(70)
        )
        buf = io.BytesIO()
        photo.save(buf, format="JPEG")
        calls = []
        update = {
            "update_id": 30,
            "channel_post": {
                "chat": {"id": CID, "title": "Demo", "type": "channel"},
                "date": 1754056800,
                "message_id": 65,
                "photo": [
                    {
                        "width": 860,
                        "height": 195,
                        "file_size": len(buf.getvalue()),
                        "file_id": "temporary-reference",
                        "file_unique_id": "file-demo",
                    }
                ],
            },
        }

        async def respond(request):
            op = request.url.path.split("/")[-1]
            calls.append(op)
            if op == "getUpdates":
                return httpx.Response(200, json={"ok": True, "result": [update]})
            if op == "getFile":
                return httpx.Response(
                    200, json={"ok": True, "result": {"file_path": "photos/demo.jpg"}}
                )
            self.assertEqual(op, "demo.jpg")
            return httpx.Response(200, content=buf.getvalue())

        self.enterContext(patch.object(bot_watch, "STATUS", self.root / "bot-state"))
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            bot = bot_watch.Bot(client)
            archive = db.Archive(bot.root)
            self.addCleanup(archive.close)
            cfg = {"user": bot.uid, "chats": [CID], "ocr": [CID], "since": ""}
            events = await bot.poll(0)
            await bot.process(events, archive, cfg)
            await bot.process(events, archive, cfg)
            self.assertEqual(archive.counts(), {"read": 1})
            self.assertIn("212.5", archive.current(CID, 65)["photo_text"])
            self.assertEqual(calls, ["getUpdates", "getFile", "demo.jpg"])
            self.assertEqual(json.loads(bot.offset.read_text())["next"], 31)
            await self.unlock()
            r = await self.web.get("/daily/2025-08.csv")
            self.assertIn("212.5", r.text)
            events[0]["channel_post"]["has_protected_content"] = True
            await bot.process(events, archive, cfg)
            self.assertEqual(archive.current(CID, 65)["state"], "removed")
            self.assertNotIn("212.5", (await self.web.get("/daily/2025-08.csv")).text)

    async def test_bot_selection_and_excluded_chat(self):
        import bot_watch

        os.environ["WATCH_BOT_TOKEN"] = "123456:" + secrets.token_urlsafe(34)
        await self.unlock()
        r = await self.web.get("/")
        self.assertNotIn("Revoke Telegram session", r.text)
        self.assertIn("Telegram Bot API", r.text)
        with patch.object(bot_watch, "discover", return_value={CID: "Test source"}):
            await self.post("choose")
        r = await self.web.get("/")
        self.assertNotIn("Days of history", r.text)
        self.assertIn("new messages only", r.text)
        self.enterContext(patch.object(bot_watch, "STATUS", self.root / "bot-state"))
        bot = bot_watch.Bot(None)
        a = db.Archive(bot.root)
        self.addCleanup(a.close)
        event = {
            "update_id": 29,
            "message": {
                "chat": {"id": 755, "type": "private", "first_name": "Peer"},
                "text": "not selected",
                "date": 1754056800,
                "message_id": 50,
            },
        }
        await bot.process([event], a, CFG)
        self.assertEqual(a.counts(), {})
        with self.assertRaises(cloud.SetupError):
            await bot.call("sendMessage")

    def test_startup_reports_all_empty_fields_before_listening(self):
        import main

        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(main.uvicorn, "run") as run,
        ):
            with self.assertRaises(SystemExit) as failure:
                main.main()
            run.assert_not_called()
            for field in ("WATCH_ADMIN_KEY", "TELEGRAM_API_ID", "TELEGRAM_API_HASH"):
                self.assertIn(field + " is missing or empty.", str(failure.exception))

    def test_startup_validates_all_fields_without_echoing_input(self):
        import main

        main.check_settings()
        for key, message in (
            ("tiny-example", "32 to 200"),
            ("a" * 40, "12 distinct"),
            (" " + self.key, "printable ASCII"),
            (self.key + "\n", "printable ASCII"),
            (self.key + "é", "printable ASCII"),
        ):
            bad = {
                "WATCH_ADMIN_KEY": key,
                "TELEGRAM_API_ID": "sample-id",
                "TELEGRAM_API_HASH": "sample hash",
            }
            with patch.dict(os.environ, bad), self.assertRaises(SystemExit) as failure:
                main.check_settings()
            error = str(failure.exception)
            self.assertIn(message, error)
            self.assertIn("numeric app ID", error)
            self.assertIn("app hash alone", error)
            for value in bad.values():
                self.assertNotIn(value, error)

    def test_startup_lists_only_invalid_settings(self):
        import main

        with patch.dict(os.environ, {"TELEGRAM_API_ID": "1" * 5000}):
            with self.assertRaises(SystemExit) as failure:
                main.check_settings()
            self.assertIn("TELEGRAM_API_ID", str(failure.exception))
            self.assertNotIn("WATCH_ADMIN_KEY", str(failure.exception))
            self.assertNotIn("TELEGRAM_API_HASH", str(failure.exception))

    async def test_setup_stays_locked_and_stops_bad_input_before_connecting(self):
        import main

        for bad in ("", "hash=not-a-token", "h" * 257, "fake bot:token"):
            with patch.dict(os.environ, {"TELEGRAM_API_HASH": bad}):
                main.check_settings(dashboard=True)
                with self.assertRaises(SystemExit):
                    main.check_settings(dashboard=False)
                locked = (await self.web.get("/")).text
                self.assertIn("Unlock", locked)
                self.assertNotIn("TELEGRAM_API_HASH", locked)
                await self.unlock()
                setup = (await self.web.get("/")).text
                self.assertIn("Check the Telegram settings", setup)
                self.assertNotIn("Show sign-in QR", setup)
                if bad:
                    self.assertNotIn(bad, setup)
                await self.post("qr", confirm_hash="yes")
                self.fake.connect.assert_not_awaited()
                await self.post("lock")
        with (
            patch.dict(os.environ, {"WATCH_ADMIN_KEY": "weak"}),
            self.assertRaises(SystemExit),
        ):
            main.check_settings(dashboard=True)

    async def test_opaque_hash_requires_owner_confirmation_for_both_methods(self):
        token = "e" * 26
        with patch.dict(os.environ, {"TELEGRAM_API_HASH": token}):
            await self.unlock()
            page = (await self.web.get("/")).text
            self.assertIn("confirm_hash", page)
            self.assertNotIn(token, page)
            await self.post("qr")
            with patch.dict(os.environ, {"WATCH_PHONE": "+12025550198"}):
                await self.post("phone")
            self.fake.connect.assert_not_awaited()
            self.assertFalse(cloud.signed_in())
            await self.post("qr", confirm_hash="yes")
            auth.make_client.assert_called_once_with(1234, token)
            self.fake.qr_login.assert_awaited_once()
            self.assertFalse(cloud.signed_in())
            await self.post("check")
            self.assertEqual(auth.load().api_hash, token)

    async def test_telegram_rejection_never_creates_a_session_or_echoes_secrets(self):
        self.fake.qr_login.side_effect = errors.ApiIdInvalidError(request=None)
        await self.unlock()
        await self.post("qr")
        page = (await self.web.get("/")).text
        self.assertIn("Telegram rejected the app credentials", page)
        self.assertNotIn(os.environ["TELEGRAM_API_HASH"], page)
        self.assertFalse(cloud.signed_in())
        self.fake.disconnect.assert_awaited_once()

    def test_outer_whitespace_only_is_removed(self):
        secret = "Ba" * 16
        with patch.dict(
            os.environ,
            {"TELEGRAM_API_HASH": "  " + secret + "\r\n", "TELEGRAM_API_ID": " 1234 "},
        ):
            self.assertEqual(cloud.credentials(), (1234, secret))
            self.assertFalse(cloud.unusual_hash(cloud.credentials()[1]))

    async def test_fadehost_dashboard_then_private_worker(self):
        import main

        os.environ["APP_URL"] = "https://my-inbox.fadehost.app"
        self.assertTrue(main.configure())
        del os.environ["RAILWAY_PUBLIC_DOMAIN"]
        self.web.headers.update(
            {"Host": "my-inbox.fadehost.app", "Origin": os.environ["APP_URL"]}
        )
        self.save()
        await self.unlock()
        await self.post("choose")
        self.assertNotIn("Days of history", (await self.web.get("/")).text)
        await self.post(
            "start", round=self.c.worker.round, days="0", chats=str(CID), confirm="yes"
        )
        self.assertTrue(db.settings(UID)["since"])
        self.assertTrue(self.c.worker.running())
        del os.environ["APP_URL"]
        self.assertFalse(main.configure())
        os.environ["APP_URL"] = "https://foreign.invalid"
        with self.assertRaises(cloud.SetupError):
            main.configure()

    async def test_live_only_makes_no_history_calls(self):
        os.environ["MINI_LIVE_ONLY"] = "1"
        archive = db.Archive(db.directory(UID))
        self.addCleanup(archive.close)
        listener = watch_sync.Listener(archive, CFG)
        with (
            patch.object(asyncio, "sleep", side_effect=asyncio.CancelledError()),
            self.assertRaises(asyncio.CancelledError),
        ):
            await listener.scan(self.fake)
        self.assertIn(CID, listener.sources)
        item = types.Message(
            id=5, peer_id=PEER, date=datetime.now(UTC), message="Test +4", post=True
        )
        await listener.on_message(Obj(chat_id=CID, message=item))
        self.assertEqual(archive.current(CID, 5)["caption"], "Test +4")
        self.assertEqual(archive.cursor(CID), (0, 0, 0))

    def past(self, mid, text="Example", **kwargs):
        return types.Message(
            id=mid,
            peer_id=kwargs.pop("peer_id", PEER),
            date=datetime(2025, 3, 10, 3, 59, tzinfo=UTC),
            message=text,
            post=True,
            **kwargs,
        )

    async def open_history(self, messages, *, ocr=False):
        os.environ["MINI_LIVE_ONLY"] = "1"
        self.save()
        self.cfg = dict(
            CFG, since="2025-08-01T00:00:00+00:00", ocr=[CID] if ocr else []
        )
        db.write_json(db.CONFIG, self.cfg)
        self.fake.dialog = Obj(
            id=CID,
            name=CHAT.name,
            entity=Obj(broadcast=True),
            input_entity=types.InputPeerChannel(769, 123),
            is_user=False,
        )
        self.fake.request = AsyncMock(return_value=Obj(messages=messages))
        self.fake.get_messages = AsyncMock(return_value=messages)
        self.fake.download_media = AsyncMock()
        await self.unlock()
        self.assertIn("Import history", (await self.web.get("/")).text)
        await self.post("history")
        self.assertNotIn("<script>", (await self.web.get("/")).text)
        self.fake.request.assert_not_awaited()
        await self.post(
            "preview", page=self.c.history.token, channel=str(CID), through="2025-03-09"
        )
        self.fake.request.assert_awaited_once()
        request = self.fake.request.await_args.args[0]
        self.assertIsInstance(request, functions.messages.GetHistoryRequest)
        self.assertEqual(request.limit, 20)
        self.assertEqual(request.offset_date, datetime(2025, 3, 10, 4, tzinfo=UTC))
        self.assertEqual(utils.get_peer_id(request.peer), CID)
        self.assertIn("Import selected", (await self.web.get("/")).text)
        return self.c.history.token

    async def test_owner_chooses_only_previewed_rows_and_keeps_original_time(self):
        first = self.past(65, "=1+2 <script>demo</script>")
        token = await self.open_history([first, self.past(64, "unselected")])
        html = (await self.web.get("/")).text
        self.assertNotIn("<script>", html)
        self.assertIn("https://t.me/c/769/65", html)
        self.assertFalse((db.directory(UID) / "watch.sqlite3").exists())
        await self.post("save_history", page=token, post="65")
        self.assertIn("Imported 1 of 1", (await self.web.get("/")).text)
        self.fake.get_messages.assert_awaited_once_with(
            self.fake.dialog.input_entity, ids=[65]
        )
        await self.post("save_history", page=token, post="64")
        self.assertIn("expired", (await self.web.get("/")).text)
        report = (await self.web.get("/posts/2025-03.csv")).text.lstrip("\ufeff")
        rows = list(csv.DictReader(io.StringIO(report)))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["posted_ET"], "2025-03-09T23:59:00-04:00")
        self.assertEqual(rows[0]["capture"], "manual history")
        self.assertEqual(rows[0]["message_id"], "65")
        self.assertTrue(rows[0]["caption"].startswith("'="))
        self.assertEqual(json.loads(db.CONFIG.read_text()), self.cfg)
        await self.post("back")
        self.assertIn("0 live · 1 imported", (await self.web.get("/")).text)
        await self.post("history")
        await self.post("lock")
        self.assertIsNone(self.c.history)
        self.assertEqual((await self.web.get("/posts/2025-03.csv")).status_code, 403)

    async def test_history_protected_private_outgoing_and_removed_selection(self):
        token = await self.open_history(
            [
                self.past(8),
                self.past(7, "protected caption", noforwards=True),
                self.past(6, "mine", out=True),
                self.past(5, peer_id=types.PeerUser(123)),
                self.past(4, ttl_period=10),
                self.past(3, entities=[types.MessageEntitySpoiler(0, 4)]),
                self.past(2, peer_id=types.PeerChannel(44)),
                types.MessageEmpty(id=1, peer_id=PEER),
            ]
        )
        self.assertEqual(list(self.c.history.items), [8])
        self.assertNotIn("protected caption", (await self.web.get("/")).text)
        await self.post("save_history", page=token, post="7")
        self.fake.dialog.entity.noforwards = True
        await self.post("save_history", page=token, post="8")
        self.assertIn("protected", (await self.web.get("/")).text)
        self.fake.dialog.entity.noforwards = False
        db.write_json(db.CONFIG, dict(self.cfg, chats=[-12]))
        await self.post("save_history", page=token, post="8")
        self.fake.get_messages.assert_not_awaited()
        self.assertFalse(db.directory(UID).exists())

    async def test_import_never_overwrites_live_edits_or_deletions(self):
        msgs = [self.past(mid) for mid in [12, 11, 10, 9, 8]]
        token = await self.open_history(msgs)
        a = db.Archive(db.directory(UID))
        self.addCleanup(a.close)
        a.ingest(UID, self.fake.dialog, self.past(11, "already live"), [])
        a.erase(CID, 10)
        self.fake.get_messages.return_value = [
            msgs[0],
            msgs[1],
            msgs[2],
            self.past(9, "new edit"),
            None,
        ]
        await self.post("save_history", page=token, post=["12", "11", "10", "9", "8"])
        self.assertIn("Imported 1 of 5", (await self.web.get("/")).text)
        self.assertEqual(a.current(CID, 11)["caption"], "already live")
        self.assertIsNone(a.history_permission(CID, 11))
        self.assertEqual(a.counts(), {"text or other": 2})
        self.assertEqual(a.cursor(CID), (0, 0, 0))
        await self.post("history")
        await self.post("preview", page=self.c.history.token, channel=str(CID))
        await self.post("save_history", page=self.c.history.token, post="12")
        self.assertIn("Imported 0 of 1", (await self.web.get("/")).text)
        self.assertEqual(a.counts(), {"text or other": 2})

    async def test_older_page_is_manually_requested_and_bound_to_source(self):
        token = await self.open_history([self.past(mid) for mid in range(40, 20, -1)])
        await self.web.get("/")
        self.fake.request.assert_awaited_once()
        self.fake.request.return_value = Obj(messages=[self.past(19)])
        await self.post("older", page=token)
        self.assertEqual(self.fake.request.await_count, 2)
        self.assertEqual(self.fake.request.await_args.args[0].offset_id, 21)
        self.assertEqual(list(self.c.history.items), [19])
        await self.post("save_history", page=token, post="40")
        self.fake.get_messages.assert_not_awaited()
        await self.post("back")
        self.assertIsNone(self.c.history)
        await self.post("history")
        await self.post("preview", page=self.c.history.token, channel="-44")
        self.assertEqual(self.fake.request.await_count, 2)

    async def test_historical_photos_require_both_permissions(self):
        def photo(i):
            return self.past(
                i, media=types.MessageMediaPhoto(photo=types.PhotoEmpty(id=i))
            )

        token = await self.open_history([photo(15), photo(14)], ocr=True)
        await self.post("save_history", page=token, post="15")
        await self.post(
            "save_history", page=self.c.history.token, post="14", photo_permission="yes"
        )
        self.fake.download_media.assert_not_awaited()
        a = db.Archive(db.directory(UID))
        self.addCleanup(a.close)
        a.reconcile(self.cfg)
        self.assertEqual(a.counts(), {"OCR off": 1, "queued": 1})
        job = a.pending([CID])
        self.assertEqual(job["message_id"], 14)
        self.fake.get_messages.return_value = photo(14)

        async def download(message, file):
            file.write(b"fake")

        self.fake.download_media.side_effect = download
        with patch.object(
            watch_sync, "recognize", return_value={"state": "read", "text": "Demo"}
        ):
            await watch_sync.photo_job(self.fake, a, self.fake.dialog, job, self.cfg)
        self.assertEqual(a.current(CID, 14)["photo_text"], "Demo")
        self.assertEqual(a.current(CID, 15)["image_status"], "OCR off")
        self.fake.download_media.assert_awaited_once()

    async def test_history_unavailable_without_watch_and_photo_allowlist(self):
        token = await self.open_history([self.past(4)])
        await self.post("save_history", page=token, post="4", photo_permission="yes")
        self.fake.get_messages.assert_not_awaited()
        await self.post("back")
        os.environ["MINI_LIVE_ONLY"] = "0"
        await self.post("history")
        self.assertIsNone(self.c.history)
        self.assertNotIn("Import history", (await self.web.get("/")).text)
