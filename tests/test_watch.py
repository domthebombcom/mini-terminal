"""No Telegram account, cloud, external chats or login items needed for these tests."""

import asyncio
import csv
import io
import plistlib
import shutil
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, patch

from PIL import Image, ImageDraw, ImageFont
from telethon import errors, types, utils

import inbox_mcp
import watch
import watch_ocr
import watch_store as db
import watch_sync as sync

AT = datetime(2025, 8, 8, 21, 0, tzinfo=UTC)
PEER = types.PeerChannel(611)
CID = utils.get_peer_id(PEER)
D = Obj(
    id=CID, entity=Obj(noforwards=False), input_entity=CID, name="Demo", is_user=False
)
CFG = {"user": 8, "chats": [CID], "ocr": [CID], "since": ""}


def msg(mid, caption="Sample", peer=PEER, **kwargs):
    return types.Message(
        id=mid, date=AT, peer_id=peer, message=caption, post=True, **kwargs
    )


def photo(mid=1, key=555, **kwargs):
    size = types.PhotoSize("y", 600, 200, 512)
    return msg(
        mid,
        media=types.MessageMediaPhoto(photo=types.Photo(key, 123, b"", AT, [size], 2)),
        **kwargs,
    )


def doc(mid=2, mime="image/png", n=512):
    return msg(
        mid,
        media=types.MessageMediaDocument(
            document=types.Document(991, 23, b"", AT, mime, n, 4, [])
        ),
    )


class Client:
    def __init__(self, items=None):
        self.items = items or []
        self.downloads = 0
        self.fault = None
        self.raw = b""

    async def iter_messages(
        self, peer, limit, offset_id=0, min_id=0, reverse=False, **kw
    ):
        assert peer == CID
        found = [
            m
            for m in self.items
            if m.id > min_id and (not offset_id or m.id < offset_id)
        ]
        for i, item in enumerate(
            sorted(found, key=lambda x: x.id, reverse=not reverse)[:limit]
        ):
            if i == 1 and self.fault:
                raise self.fault
            yield item

    async def get_messages(self, peer, ids):
        return next((m for m in self.items if m.id == ids), None)

    async def download_media(self, m, file):
        self.downloads += 1
        file.write(self.raw)


class ArchiveTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        root = Path(t.name)
        self.cfg = CFG.copy()
        for key, value in {
            "ROOT": root,
            "CONFIG": root / "config.json",
            "STATUS": root / "state.json",
        }.items():
            p = patch.object(db, key, value)
            p.start()
            self.addCleanup(p.stop)
        db.write_json(db.CONFIG, self.cfg)
        self.a = db.Archive(db.directory(8))
        self.addCleanup(self.a.close)

    def accept(self, m):
        self.a.ingest(8, D, m, self.cfg["ocr"])

    async def run_job(self, client):
        await sync.photo_job(client, self.a, D, self.a.pending([CID]), self.cfg)

    async def test_first_sync_outage_backfill_then_resume(self):
        client = Client([msg(i) for i in range(1, 263)])
        await sync.sync_chat(client, self.a, D, CFG)
        self.assertEqual(self.a.cursor(CID), (262, 213, 0))
        self.accept(msg(450))
        self.a.close()
        self.a = db.Archive(db.directory(8))
        self.addCleanup(self.a.close)
        client.items.extend(msg(i) for i in range(263, 451))
        for _ in range(10):
            await sync.sync_chat(client, self.a, D, CFG)
        self.assertEqual(self.a.cursor(CID), (450, 1, 1))
        self.assertEqual(self.a.counts(), {"text or other": 450})

    async def test_broken_page_and_flood_recover(self):
        c = Client([msg(1), msg(2), msg(3)])
        c.fault = errors.FloodWaitError(request=None, capture=4)
        with self.assertRaises(errors.FloodWaitError):
            await sync.sync_chat(c, self.a, D, CFG)
        self.assertEqual(self.a.cursor(CID), (0, 0, 0))
        self.a.pause(3)
        self.assertGreater(self.a.waiting(), 2)
        c.fault = None
        await sync.sync_chat(c, self.a, D, CFG)
        self.assertEqual(self.a.counts(), {"text or other": 3})

    async def test_replay_does_not_undo_edit(self):
        old = msg(1, "Old")
        self.accept(old)
        edit = msg(1, "BOS +4.5 (-110)", edit_date=AT + timedelta(minutes=10))
        self.accept(edit)
        self.accept(edit)
        self.accept(old)
        self.assertEqual(self.a.current(CID, 1)["version"], 2)
        self.assertEqual(self.a.current(CID, 1)["caption"], edit.message)
        self.assertEqual(
            self.a.db.execute("select count(*) from posts").fetchone()[0], 2
        )
        self.assertEqual(db.classify(self.a.current(CID, 1))[0], "possible pick")
        self.a.erase(CID, 1)
        self.accept(old)
        self.assertEqual(self.a.current(CID, 1)["state"], "removed")
        self.assertFalse(
            self.a.db.execute("SELECT 1 FROM posts WHERE caption!=''").fetchone()
        )

    async def test_restricted_and_wrong_peer(self):
        for m in [
            photo(1, noforwards=True),
            msg(2, out=True),
            msg(3, ttl_period=10),
            msg(4, media=types.MessageMediaPhoto(ttl_seconds=3)),
            msg(5, peer=types.PeerChannel(500)),
            msg(6, from_id=types.PeerUser(777000)),
            msg(7, media=types.MessageMediaPhoto(spoiler=True)),
            msg(8, from_id=types.PeerUser(8)),
        ]:
            self.accept(m)
        self.assertEqual(self.a.counts(), {})
        self.accept(photo())
        client = Client([photo(noforwards=True)])
        await self.run_job(client)
        self.assertEqual(client.downloads, 0)
        self.assertEqual(self.a.counts(), {})

    async def test_ocr_disabled_and_reenabled(self):
        self.cfg["ocr"] = []
        self.accept(photo())
        self.assertIsNone(self.a.pending([CID]))
        self.a.reconcile(CFG)
        self.assertEqual(self.a.pending([CID])["message_id"], 1)
        self.a.reconcile(self.cfg)
        self.assertIsNone(self.a.pending([CID]))

    async def test_freshness_and_retry(self):
        m = photo()
        self.accept(m)
        c = Client([m])
        await self.run_job(c)
        self.assertEqual(self.a.current(CID, 1)["image_status"], "retry")
        self.assertIsNone(self.a.pending([CID]))
        with self.a.db:
            self.a.db.execute("UPDATE posts SET due=0")
        c.items = [photo(key=777, edit_date=AT + timedelta(minutes=5))]
        await self.run_job(c)
        self.assertEqual(self.a.current(CID, 1)["version"], 2)
        self.assertEqual(c.downloads, 1)
        c.items = []
        await self.run_job(c)
        self.assertIsNone(self.a.pending([CID]))

    async def test_scope_before_download(self):
        self.accept(photo())
        c = Client([photo()])
        p = self.a.pending([CID])
        await sync.photo_job(c, self.a, D, p, {**CFG, "ocr": []})
        self.assertEqual(c.downloads, 0)
        c.items = [msg(1, peer=types.PeerChannel(33))]
        await self.run_job(c)
        self.assertEqual(c.downloads, 0)
        self.assertEqual(self.a.current(CID, 1)["image_status"], "peer mismatch")

    async def test_stale_job_never_overwrites(self):
        self.accept(photo())
        row = self.a.pending([CID])
        self.a.erase(CID, 1)
        self.a.finish(row, "read", "private", "test")
        self.assertFalse(self.a.current(CID, 1)["photo_text"])

    async def test_bounded_decoding(self):
        self.accept(doc(n=watch_ocr.MAX_BYTES + 1))
        self.assertEqual(self.a.current(CID, 2)["image_status"], "oversize")
        self.accept(doc(3, "image/svg+xml"))
        self.assertEqual(self.a.current(CID, 3)["image_status"], "unsupported")
        self.assertEqual(watch_ocr.worker(b"<html>")["state"], "invalid image")
        with patch.object(watch_ocr, "MAX_BYTES", 8):
            buf = watch_ocr.CappedBytes()
            buf.write(b"12345")
            with self.assertRaises(watch_ocr.TooLarge):
                buf.write(b"6789")

    async def test_scope_pagination_and_untrusted_csv(self):
        self.accept(msg(1, ' =HYPERLINK("x")'))
        self.accept(msg(2, "+150"))
        self.a.export()
        path = self.a.root / "Review" / "2025-08.csv"
        with path.open(encoding="utf-8-sig", newline="") as fp:
            self.assertTrue(
                all(r["caption"].startswith("'") for r in csv.DictReader(fp))
            )
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        p = db.queue_page(8, CID, limit=1)
        q = db.queue_page(8, CID, p["next_before"], 1)
        self.assertNotEqual(p["rows"][0]["message_id"], q["rows"][0]["message_id"])
        with self.assertRaises(db.SetupError):
            db.queue_page(9, CID)
        with self.assertRaises(db.SetupError):
            db.queue_page(8, 777000)
        db.write_json(db.CONFIG, {**CFG, "ocr": []})
        with self.assertRaises(db.SetupError):
            db.queue_page(8, CID)
        with (
            patch.object(inbox_mcp, "load", return_value=Obj(shared=[], user_id=8)),
            self.assertRaises(ValueError),
        ):
            await inbox_mcp.read_pick_queue(str(CID))

    async def test_live_handlers_filter_and_delete(self):
        w = sync.Listener(self.a, CFG)
        ev = Obj(chat_id=CID, message=photo())
        await w.on_message(ev)
        self.assertIsNone(self.a.current(CID, 1))
        w.sources[CID] = D
        await w.on_message(ev)
        self.assertTrue(self.a.pending([CID]))
        await w.on_remove(Obj(chat_id=None, deleted_ids=[1]))
        self.assertTrue(self.a.pending([CID]))
        await w.on_remove(Obj(chat_id=CID, deleted_ids=[1]))
        self.assertIsNone(self.a.pending([CID]))
        self.assertIsNone(w.latest_error)

    async def test_limited_history(self):
        self.cfg["since"] = (AT + timedelta(days=1)).isoformat()
        await sync.sync_chat(Client([msg(10)]), self.a, D, self.cfg)
        self.assertEqual(self.a.counts(), {})
        self.assertEqual(self.a.cursor(CID), (10, 10, 1))

    async def test_history_change_pauses_without_deleting(self):
        self.accept(photo())
        self.accept(photo(2))
        self.cfg["since"] = (AT + timedelta(days=1)).isoformat()
        db.write_json(db.CONFIG, self.cfg)
        client = Client([photo(), photo(2)])
        await self.run_job(client)
        self.a.reconcile(self.cfg)
        self.assertEqual(self.a.counts(), {"outside window": 2})
        self.assertEqual(client.downloads, 0)
        self.assertEqual(self.a.current(CID, 1)["caption"], "Sample")
        self.assertFalse(db.queue_page(8, CID)["rows"])
        self.a.reconcile(CFG)
        self.assertEqual(self.a.counts(), {"queued": 2})

    async def test_daily_reviews_use_latest_revision_and_separate_recaps(self):
        self.accept(msg(1, "TEAM +5"))
        self.accept(msg(1, "TEAM +4.5", edit_date=AT + timedelta(seconds=1)))
        self.accept(msg(2, "Recap TEAM +5 cashed"))
        self.accept(photo(3))
        self.a.export()
        path = self.a.root / "Review" / "Daily" / "2025-08.csv"
        with path.open(encoding="utf-8-sig", newline="") as fp:
            [row] = csv.DictReader(fp)
        self.assertEqual(row["messages"], "3")
        self.assertEqual(row["possible_pick_posts"], "1")
        self.assertEqual(row["recap_posts"], "1")
        self.assertEqual(row["photos_pending"], "1")
        self.assertIn("TEAM +4.5", row["pick_excerpts"])
        self.assertNotIn("TEAM +5", row["pick_excerpts"])
        self.assertIn("cashed", row["recap_excerpts"])
        for mid in (1, 2, 3):
            self.a.erase(CID, mid)
        self.a.export()
        self.assertNotIn("TEAM", path.read_text())

    async def test_full_listener_and_shutdown(self):
        import json

        class Live(Client):
            def __init__(self):
                super().__init__([msg(1), photo(2)])
                self.handlers = []
                self.raw = b"synthetic"

            def add_event_handler(self, callback, event):
                self.handlers.append(callback)

            def remove_event_handler(self, callback):
                self.handlers = [h for h in self.handlers if h != callback]

            async def iter_dialogs(self, **kwargs):
                yield D

            def is_connected(self):
                return True

        client = Live()
        listener = sync.Listener(self.a, CFG)
        original_sleep = asyncio.sleep

        async def quick_tick(_):
            await original_sleep(0.01)

        with (
            patch.object(sync, "STATUS", db.STATUS),
            patch.object(sync.asyncio, "sleep", quick_tick),
            patch.object(
                sync, "recognize", return_value={"state": "read", "text": "TEAM +5"}
            ),
        ):
            task = asyncio.create_task(listener.listen(client))
            try:
                async with asyncio.timeout(5):
                    while not (
                        db.STATUS.exists()
                        and json.loads(db.STATUS.read_text())["archive"].get("read")
                    ):
                        await original_sleep(0.01)
                    self.assertEqual(
                        json.loads(db.STATUS.read_text())["state"], "connected"
                    )
                    self.assertEqual(len(client.handlers), 3)
                    await client.handlers[0](
                        Obj(chat_id=CID, message=msg(3, "New post"))
                    )
                    report = self.a.root / "Review" / "2025-08.csv"
                    while "New post" not in report.read_text():
                        await original_sleep(0.01)
                    self.assertIn("TEAM +5", report.read_text())
                    self.assertEqual(client.downloads, 1)
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
        self.assertFalse(client.handlers)

    @unittest.skipUnless(
        sys.platform == "darwin" or shutil.which("tesseract"),
        "Install a local OCR engine",
    )
    async def test_real_ocr_to_review_csv(self):
        self.assertTrue(await asyncio.to_thread(watch_ocr.check_engine))
        for n, m, fmt, bg, fg in [
            (1, photo(), "JPEG", "black", "white"),
            (2, doc(), "PNG", "white", "black"),
        ]:
            im = Image.new("RGB", (960, 260), bg)
            draw = ImageDraw.Draw(im)
            font = ImageFont.load_default(54)
            draw.text((30, 30), "RIVER CITY +4.5", fill=fg, font=font)
            draw.text((30, 130), "OVER 212.5", fill=fg, font=font)
            buf = io.BytesIO()
            im.save(buf, fmt)
            c = Client([m])
            c.raw = buf.getvalue()
            self.accept(m)
            await self.run_job(c)
            row = self.a.current(CID, n)
            self.assertEqual(row["image_status"], "read")
            self.assertIn("212.5", row["photo_text"])
            self.assertEqual(db.classify(row)[0], "possible pick")
            self.accept(m)
            self.assertIsNone(self.a.pending([CID]))
        self.a.export()
        self.assertIn("212.5", (self.a.root / "Review" / "2025-08.csv").read_text())
        self.assertEqual(self.a.counts(), {"read": 2})

    async def test_plist_keeps_secrets_out(self):
        p = plistlib.loads(plistlib.dumps(watch.plist()))
        self.assertTrue(p["RunAtLoad"])
        self.assertEqual(p["ProgramArguments"][-1], "service")
        self.assertEqual(p["Umask"], 0o077)
        self.assertEqual(set(p["EnvironmentVariables"]), {"PATH", "PYTHONNOUSERSITE"})

    async def test_persistent_connection_restarts(self):
        from contextlib import asynccontextmanager

        calls = []

        @asynccontextmanager
        async def fake(account, updates):
            calls.append(updates)
            if len(calls) == 1:
                raise ConnectionError()
            yield Client()

        with (
            patch.object(sync, "load", return_value=Obj(user_id=8)),
            patch.object(sync, "connected", fake),
            patch.object(sync, "STATUS", db.STATUS),
            patch.object(sync.asyncio, "sleep", new=AsyncMock()),
            patch.object(sync.Listener, "listen", side_effect=asyncio.CancelledError()),
            self.assertRaises(asyncio.CancelledError),
        ):
            await sync.run_service()
        self.assertEqual(calls, [True, True])
