"""Offline tests with synthetic Telegram types and an in-process account double."""

import asyncio
import contextlib
import io
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, Mock, patch
from zipfile import ZipFile

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from telethon import errors, types

import direct
import inbox
import inbox_auth
import inbox_export
import inbox_mcp

SELF = 42
AT = datetime(2026, 7, 1, 5, 5, tzinfo=UTC)


def message(n, text="Hello", peer=20, **kw):
    return types.Message(id=n, peer_id=types.PeerUser(peer), date=AT, message=text, **kw)


def chat(uid):
    return Obj(
        id=uid,
        input_entity=uid,
        name=f"Chat {uid}",
        archived=uid == 20,
        is_user=True,
        unread_count=2,
        entity=Obj(noforwards=False),
    )


class Fake:
    def __init__(self, data=None):
        self.data = data or {20: [message(3), message(2, out=True), message(1, "Older")], 30: []}

    async def iter_dialogs(self, **kw):
        assert kw["limit"] is None and kw["folder"] is None
        for uid in [SELF, *self.data, 20]:
            yield chat(uid)

    async def iter_messages(self, peer, **kw):
        self.last = kw
        rows = self.data[peer]
        if isinstance(rows, Exception):
            raise rows
        rows = [m for m in rows if (not kw.get("offset_id") or m.id < kw["offset_id"])]
        rows = [m for m in rows if kw.get("search", "") in m.message]
        for row in rows[: kw["limit"]]:
            yield row


class PrivateInbox(unittest.IsolatedAsyncioTestCase):
    async def test_dialogs_include_archive_once_and_omit_saved(self):
        result = [d async for d in inbox.dialogs(Fake(), SELF)]
        self.assertEqual([d.id for d in result], [20, 30])
        self.assertTrue(result[0].archived)

    async def test_received_only(self):
        self.assertTrue(inbox.incoming(message(2), SELF))
        for m in [
            None,
            types.MessageEmpty(id=1, peer_id=types.PeerUser(20)),
            message(4, out=True),
            message(7, ttl_period=5),
            message(6, media=types.MessageMediaPhoto(ttl_seconds=5)),
            message(5, from_id=types.PeerUser(SELF)),
        ]:
            self.assertFalse(inbox.incoming(m, SELF))

    async def test_media_caption_timestamp_and_security(self):
        r = inbox.record(chat(20), message(2, "🌊\n<caption>", media=types.MessageMediaPhoto()))
        self.assertEqual((r["type"], r["text"]), ("Photo", "🌊\n<caption>"))
        self.assertEqual(r["received_et"], "2026-07-01T01:05:00-04:00")
        r = inbox.record(chat(777000), message(3, "sensitive", peer=777000))
        self.assertNotIn("sensitive", r["text"])

    async def test_paging_and_search(self):
        client = Fake()
        first = await inbox.page(client, SELF, chat(20), 1)
        self.assertEqual(first["messages"][0]["message_id"], "3")
        second = await inbox.page(client, SELF, chat(20), 5, first["next_before_id"])
        self.assertEqual([r["message_id"] for r in second["messages"]], ["1"])
        self.assertIsNone(second["next_before_id"])
        result = await inbox.page(client, SELF, chat(20), query="Older")
        self.assertEqual(result["messages"][0]["text"], "Older")
        self.assertEqual(client.last["search"], "Older")
        with self.assertRaises(inbox.SetupError):
            await inbox.page(client, SELF, chat(20), 101)

    async def test_all_outgoing_page_has_cursor(self):
        client = Fake({20: [message(i, out=i > 1) for i in range(301, 0, -1)]})
        a = await inbox.page(client, SELF, chat(20))
        self.assertEqual(a["messages"], [])
        self.assertEqual(a["next_before_id"], 2)
        b = await inbox.page(client, SELF, chat(20), before_id=2)
        self.assertEqual(len(b["messages"]), 1)

    async def test_media_access(self):
        client = Fake()
        client.download_media = AsyncMock(return_value=b"\xff\xd8\xffsample")
        for uid, protected in [(30, False), (20, True)]:
            client.get_messages = AsyncMock(
                return_value=message(
                    1, peer=uid, noforwards=protected, media=types.MessageMediaPhoto()
                )
            )
            with self.assertRaises(inbox.SetupError):
                await inbox.photo(client, SELF, chat(20), 1)
        client.download_media.assert_not_awaited()
        good = message(2, media=types.MessageMediaPhoto())
        client.get_messages = AsyncMock(return_value=good)
        with patch.object(type(good), "file", Obj(size=12)):
            self.assertEqual(await inbox.photo(client, SELF, chat(20), 2), b"\xff\xd8\xffsample")

    async def test_export_beyond_connector_limits(self):
        client = Fake(
            {
                20: [message(i, "=1+2\n🌊 & <test>") for i in range(215, 0, -1)],
                **{i: [] for i in range(100, 160)},
                31: [message(1, "peer", peer=31)],
            }
        )
        with tempfile.TemporaryDirectory() as tmp, patch.object(inbox_export, "MAX_RECORDS", 200):
            f, count, failed = await inbox_export.export(client, SELF, tmp, lambda _: None)
            self.assertEqual((count, failed), (216, 0))
            self.assertIsNone(client.last["limit"])
            with ZipFile(f) as archive:
                for name in archive.namelist():
                    ET.fromstring(archive.read(name))
                a, b, summary = [
                    ET.fromstring(archive.read(f"xl/worksheets/sheet{i}.xml")) for i in (1, 2, 3)
                ]
                self.assertEqual(len(a.findall(".//{*}row")), 201)
                self.assertEqual(len(b.findall(".//{*}row")), 17)
                self.assertEqual(len(summary.findall(".//{*}row")), 63)
                self.assertFalse(a.findall(".//{*}f"))
                self.assertEqual(a.find(".//{*}c[@r='D2']/{*}is/{*}t").text, "=1+2\n🌊 & <test>")
                self.assertEqual(a.find(".//{*}c[@r='H2']/{*}is/{*}t").text, "20")
                self.assertTrue(a.find("{*}autoFilter") is not None)

    async def test_chat_error_and_rate_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = Fake({20: errors.ChannelPrivateError(None), 30: [message(2, peer=30)]})
            f, count, failed = await inbox_export.export(client, SELF, tmp, lambda _: None)
            self.assertEqual((count, failed), (1, 1))
            self.assertIn("partial", f.name)
            with self.assertRaises(errors.FloodWaitError):
                await inbox_export.export(
                    Fake({20: errors.FloodWaitError(None, 100)}), SELF, tmp, lambda _: None
                )
            self.assertEqual(list(Path(tmp).iterdir()), [f])

    async def test_selection_and_private_scope(self):
        opt = [chat(20), chat(30)]
        self.assertEqual(inbox_auth.select_rows(opt, "1, 1, 2"), [20, 30])
        self.assertIsNone(inbox_auth.select_rows(opt, ""))
        self.assertEqual(inbox_auth.select_rows(opt, "none"), [])
        with self.assertRaises(inbox.SetupError):
            inbox_auth.select_rows(opt, "0")
        account = Obj(user_id=SELF, shared=[SELF, 777000])
        with (
            patch.object(inbox_mcp, "load", return_value=account),
            patch.object(inbox_mcp, "connected") as connect,
        ):
            self.assertEqual((await inbox_mcp.list_chats())["available"], 0)
            for uid in ("20", "777000", str(SELF), "@other"):
                with self.assertRaises(ValueError):
                    await inbox_mcp.read_messages(uid)
            connect.assert_not_called()

    async def test_mcp_selected_chats_and_revocation(self):
        @contextlib.asynccontextmanager
        async def live(_):
            yield Fake()

        account = Obj(user_id=SELF, shared=[20])
        with (
            patch.object(inbox_mcp, "load", return_value=account),
            patch.object(inbox_mcp, "connected", live),
        ):
            self.assertEqual((await inbox_mcp.list_chats())["available"], 1)
            self.assertEqual(len((await inbox_mcp.read_messages("20"))["messages"]), 2)
            self.assertEqual(len((await inbox_mcp.search_messages("20", "Older"))["messages"]), 1)
            account.shared.clear()
            with self.assertRaises(ValueError):
                await inbox_mcp.read_messages("20")

    async def test_mcp_protocol_discovery(self):
        # Launch the actual server over stdio without loading secrets or using Telegram.
        command = StdioServerParameters(command=sys.executable, args=["inbox_mcp.py"])
        async with (
            asyncio.timeout(25),
            stdio_client(command) as (rx, tx),
            ClientSession(rx, tx) as session,
        ):
            await session.initialize()
            tools = (await session.list_tools()).tools
            self.assertEqual(
                {t.name for t in tools},
                {"list_chats", "read_messages", "search_messages", "get_photo", "read_pick_queue"},
            )
            self.assertTrue(all(t.annotations.readOnlyHint for t in tools))

    async def test_wrong_account_disconnects(self):
        account = inbox_auth.Login(1, "", "", SELF)
        client = AsyncMock()
        client.get_me.return_value = Obj(bot=False, id=99)
        with (
            patch.object(inbox_auth, "make_client", return_value=client),
            self.assertRaises(inbox.SetupError),
        ):
            async with inbox_auth.connected(account):
                self.fail("Unverified account")
        client.disconnect.assert_awaited_once()

    async def test_private_qr_and_two_step(self):
        token = Obj(
            url="tg://login?token=mock",
            wait=AsyncMock(side_effect=errors.SessionPasswordNeededError(None)),
        )
        client = AsyncMock()
        client.qr_login.return_value = token
        captured = io.StringIO()
        with (
            contextlib.redirect_stdout(captured),
            patch("getpass.getpass", return_value="hidden-value"),
        ):
            await inbox_auth.authorize(client)
        self.assertNotIn("hidden-value", captured.getvalue())
        self.assertNotIn(token.url, captured.getvalue())
        client.sign_in.assert_awaited_once_with(password="hidden-value")

    async def test_login_keeps_session_out_of_console(self):
        client = AsyncMock()
        client.session = Mock()
        client.session.save.return_value = "synthetic-private-session"
        client.get_me.return_value = Obj(bot=False, id=SELF)
        store = Mock()
        store.get_password.return_value = None
        output = io.StringIO()
        with (
            contextlib.redirect_stdout(output),
            patch.object(output, "isatty", return_value=True),
            patch("sys.stdin.isatty", return_value=True),
            patch.object(inbox_auth, "vault", return_value=store),
            patch.object(inbox_auth, "make_client", return_value=client),
            patch.object(inbox_auth, "authorize", AsyncMock()),
            patch.dict("os.environ", {"TELEGRAM_API_ID": "123", "TELEGRAM_API_HASH": "a" * 32}),
        ):
            self.assertEqual(await direct.run("login"), 0)
        self.assertNotIn("synthetic-private-session", output.getvalue())
        self.assertNotIn("a" * 32, output.getvalue())
        store.set_password.assert_called_once()
        client.disconnect.assert_awaited_once()

    async def test_throttle_keeps_progress_and_stops_calls(self):
        data = {
            20: [message(7)],
            30: errors.FloodWaitError(None, 360),
            40: AssertionError("must stop"),
        }
        with tempfile.TemporaryDirectory() as tmp:
            path, count, failures = await inbox_export.export(Fake(data), SELF, tmp, lambda _: None)
            self.assertEqual((count, failures), (1, 2))
            with ZipFile(path) as f:
                summary = f.read("xl/worksheets/sheet2.xml")
                self.assertIn(b"360 seconds", summary)
                self.assertIn(b"Skipped after", summary)

    async def test_tunnel_launch_separates_secrets(self):
        with (
            contextlib.redirect_stdout(io.StringIO()),
            patch("sys.stdin.isatty", return_value=True),
            patch("sys.stdout.isatty", return_value=True),
            patch("shutil.which", return_value="/bin/tunnel-client"),
            patch("builtins.input", side_effect=["new", "tunnel_example"]),
            patch("getpass.getpass", return_value="mock-runtime-secret"),
            patch.dict("os.environ", {"TELEGRAM_API_HASH": "private-example"}),
            patch("subprocess.run") as run,
        ):
            direct.tunnel(Obj(shared=[20]))
        self.assertEqual([c.args[0][1] for c in run.call_args_list], ["init", "doctor", "run"])
        for call in run.call_args_list:
            self.assertNotIn("mock-runtime-secret", str(call.args))
        self.assertNotIn("TELEGRAM_API_HASH", run.call_args.kwargs["env"])
        self.assertEqual(
            run.call_args.kwargs["env"]["CONTROL_PLANE_API_KEY"], "mock-runtime-secret"
        )

    async def test_foreign_message_rejected(self):
        data = await inbox.page(Fake({20: [message(7, peer=30)]}), SELF, chat(20))
        self.assertFalse(data["messages"])
