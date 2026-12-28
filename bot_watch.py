"""Telegram Bot API only. No personal account session, webhook, send or forward operations."""

import asyncio
import json
import os
import re
import shutil
import time
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
from telethon import types, utils

from inbox import SECURITY_CHAT, SetupError
from inbox_auth import clean
from watch_ocr import MAX_BYTES, CappedBytes, TooLarge, recognize
from watch_store import STATUS, Archive, directory, folder, now, settings, write_json

EVENTS = ("message", "channel_post", "edited_message", "edited_channel_post")


def identity():
    token = os.getenv("WATCH_BOT_TOKEN", "")
    if not re.fullmatch(r"[1-9][0-9]{4,14}:[a-zA-Z0-9_-]{25,100}", token):
        raise SetupError("Set a dedicated Telegram bot token in WATCH_BOT_TOKEN.")
    return int(token.split(":")[0])


class Bot:
    def __init__(self, client):
        self.uid = identity()
        self.client = client
        self.root = folder(directory(self.uid))
        self.offset = self.root / "bot-offset.json"
        self.known = self.root / "bot-sources.json"
        self.token = os.environ["WATCH_BOT_TOKEN"]

    async def call(self, method, **data):
        if method not in ("getMe", "getUpdates", "getFile"):
            raise SetupError("Unsupported bot request.")
        r = await self.client.post(
            f"https://api.telegram.org/bot{self.token}/{method}", json=data
        )
        if r.status_code == 429:
            await asyncio.sleep(
                max(1, int(r.json().get("parameters", {}).get("retry_after", 60)))
            )
            raise ConnectionError()
        if r.status_code in (401, 409, 404) and method != "getFile":
            raise SetupError(
                "Check your bot token and make sure no webhook or other bot consumer is active."
            )
        if not r.is_success:
            raise ConnectionError()
        return r.json()["result"]

    async def poll(self, timeout):
        pos = json.loads(self.offset.read_text()) if self.offset.exists() else {}
        offset = pos.get("next", 0) if time.time() - pos.get("at", 0) < 6 * 86400 else 0
        return await self.call(
            "getUpdates",
            offset=offset,
            timeout=timeout,
            allowed_updates=list(EVENTS),
            limit=100,
        )

    def sources(self):
        data = json.loads(self.known.read_text()) if self.known.exists() else {}
        return {int(k): v for k, v in data.items()}

    @staticmethod
    def message(event):
        m = next((event.get(k) for k in EVENTS if event.get(k)), {})
        chat = m.get("chat", {})
        cid = chat.get("id")
        if (
            not cid
            or cid == SECURITY_CHAT
            or not m.get("message_id")
            or not m.get("date")
        ):
            return None
        return m

    def discover(self, events):
        names = self.sources()
        old = names.copy()
        for event in events:
            m = self.message(event)
            if m:
                c = m["chat"]
                if m.get("has_protected_content"):
                    names.pop(c["id"], None)
                elif len(names) < 500 or c["id"] in names:
                    names[c["id"]] = clean(
                        c.get("title") or c.get("first_name") or str(c["id"])
                    )
        if names != old:
            write_json(self.known, names)
        return names

    async def download(self, file_id):
        meta = await self.call("getFile", file_id=file_id)
        path = meta.get("file_path", "")
        if (
            not re.fullmatch(r"[A-Za-z0-9_./-]+", path)
            or ".." in path
            or path.startswith("/")
        ):
            raise ValueError()
        if meta.get("file_size", 0) > MAX_BYTES:
            raise TooLarge()
        async with self.client.stream(
            "GET", f"https://api.telegram.org/file/bot{self.token}/{path}"
        ) as response:
            if not response.is_success:
                raise ConnectionError()
            buf = CappedBytes()
            async for chunk in response.aiter_bytes(65536):
                buf.write(chunk)
        return buf.getvalue()

    async def capture(self, event, archive, cfg, names):
        m = self.message(event)
        if not m:
            return
        cid = m["chat"]["id"]
        mid = m["message_id"]
        if cid not in cfg["chats"]:
            return
        if (
            m.get("has_protected_content")
            or m.get("has_media_spoiler")
            or m.get("paid_media")
        ):
            if archive.current(cid, mid):
                archive.erase(cid, mid)
            return
        text = m.get("text") or m.get("caption") or ""
        photo = (m.get("photo") or [None])[-1]
        doc = m.get("document")
        if not (text or photo or doc):
            return
        sender = m.get("from", {})
        if (
            sender.get("id") in (self.uid, SECURITY_CHAT)
            or text.split(" ", 1)[0] == "/start"
        ):
            return
        peer = utils.get_peer(cid)
        stamp = datetime.fromtimestamp(m["date"], UTC)
        item = photo or doc
        media = None
        if item:
            key = item.get("file_unique_id") or str(mid)
            size = item.get("file_size", 0)
            if photo:
                sizes = [types.PhotoSize("y", photo["width"], photo["height"], size)]
                media = types.MessageMediaPhoto(
                    photo=types.Photo(key, 0, b"", stamp, sizes, 1)
                )
            else:
                media = types.MessageMediaDocument(
                    document=types.Document(
                        key, 0, b"", stamp, doc.get("mime_type", ""), size, 1, []
                    )
                )
        update = types.Message(
            id=mid,
            peer_id=peer,
            date=stamp,
            message=text,
            post=isinstance(peer, types.PeerChannel),
            post_author=m.get("author_signature") or sender.get("first_name"),
            from_id=types.PeerUser(sender["id"]) if sender.get("id") else None,
            grouped_id=m.get("media_group_id"),
            media=media,
            edit_date=datetime.fromtimestamp(m["edit_date"], UTC)
            if m.get("edit_date")
            else None,
        )
        d = SimpleNamespace(
            id=cid,
            name=names.get(cid, str(cid)),
            is_user=cid > 0,
            entity=SimpleNamespace(),
        )
        archive.ingest(self.uid, d, update, cfg["ocr"])
        row = archive.current(cid, mid)
        if (
            not row
            or row["state"] != "current"
            or row["image_status"] != "queued"
            or not item
            or cid not in cfg["ocr"]
        ):
            return
        for attempt in range(3):
            try:
                raw = await self.download(item["file_id"])
                result = await asyncio.to_thread(recognize, raw)
                archive.finish(
                    row,
                    result["state"],
                    result.get("text", ""),
                    result.get("engine", ""),
                )
                return
            except TooLarge:
                archive.finish(row, "oversize")
                return
            except Exception:  # noqa: BLE001 - keep the bot token out of logs and isolate transfer failures
                if attempt == 2:
                    archive.finish(row, "failed")
                else:
                    await asyncio.sleep(2**attempt)

    async def process(self, events, archive, cfg):
        names = self.discover(events)
        for event in events:
            await self.capture(event, archive, cfg, names)
            # Do not acknowledge before the post and its photo result have committed.
            write_json(self.offset, {"next": event["update_id"] + 1, "at": time.time()})
        if events:
            archive.export()
        write_json(
            STATUS,
            {
                "at": now(),
                "state": "connected",
                "selected": len(cfg["chats"]),
                "available": len(set(cfg["chats"]) & names.keys()),
                "archive": archive.counts(),
            },
        )


async def discover(active):
    async with httpx.AsyncClient(timeout=45, trust_env=False) as client:
        bot = Bot(client)
        if active:
            return bot.sources()
        if (await bot.call("getMe"))["id"] != bot.uid:
            raise SetupError("The bot does not match its token.")
        return bot.discover(await bot.poll(0))


async def run():
    async with httpx.AsyncClient(timeout=50, trust_env=False) as client:
        bot = Bot(client)
        cfg = settings(bot.uid)
        archive = Archive(bot.root)
        try:
            archive.export()
            while True:
                if shutil.disk_usage(bot.root).free < 64 * 1024 * 1024:
                    raise SetupError(
                        "Storage low. Save the reports and review disk usage."
                    )
                events = await bot.poll(25)
                await bot.process(events, archive, cfg)
        finally:
            archive.close()
