"""Live Telegram intake with independent durable history and OCR queues."""

import asyncio
import logging
import os
import shutil
import time
from datetime import datetime

from telethon import errors, events, types

from inbox import SetupError, dialogs, failure, utc
from inbox_auth import connected, load
from watch_ocr import CappedBytes, TooLarge, recognize
from watch_store import (
    STATUS,
    Archive,
    directory,
    media_id,
    now,
    permitted,
    settings,
    write_json,
)

BATCH = 50


def wanted(cfg, m):
    return bool(getattr(m, "date", None)) and (
        not cfg["since"] or utc(m.date) >= datetime.fromisoformat(cfg["since"])
    )


async def sync_chat(client, archive, d, cfg):
    """An event never moves hi. Only an entirely received page advances a scan."""
    hi, lo, done = archive.cursor(d.id)
    uid = cfg["user"]

    async def read(**kwargs):
        rows = []
        async for m in client.iter_messages(
            d.input_entity, limit=BATCH, wait_time=1, **kwargs
        ):
            if getattr(m, "chat_id", None) != d.id:
                continue
            if wanted(cfg, m):
                archive.ingest(uid, d, m, cfg["ocr"])
            rows.append(m)
        return rows

    if not hi:
        page = await read()
        if page:
            ids = [m.id for m in page]
            archive.checkpoint(
                d.id,
                max(ids),
                min(ids),
                any(m.date and not wanted(cfg, m) for m in page),
            )
        else:
            archive.checkpoint(d.id, 0, 0, True)
        return
    page = await read(min_id=hi, reverse=True)
    if page:
        hi = max(hi, max(m.id for m in page))
        archive.checkpoint(d.id, hi, lo, done)
    if not done and lo:
        rows = await read(offset_id=lo)
        smaller = [m.id for m in rows if m.id < lo]
        archive.checkpoint(
            d.id,
            hi,
            min(smaller, default=lo),
            not smaller or any(m.date and not wanted(cfg, m) for m in rows),
        )


async def photo_job(client, archive, d, row, cfg):
    """Recheck identity, policy, visibility and media at download time. Never follow links."""
    cid, mid = row["chat_id"], row["message_id"]
    if d.id != cid or cid not in cfg["ocr"] or cid not in cfg["chats"]:
        return
    try:
        async with asyncio.timeout(120):
            m = await client.get_messages(d.input_entity, ids=mid)
            if not m or isinstance(m, types.MessageEmpty):
                archive.erase(cid, mid)
                return
            if m.chat_id != cid or m.id != mid:
                archive.finish(row, "peer mismatch")
                return
            if not permitted(d, m, cfg["user"]):
                archive.erase(cid, mid)
                return
            permission = archive.history_permission(cid, mid)
            if permission is False:
                archive.finish(row, "OCR off")
                return
            if not wanted(cfg, m) and permission is not True:
                archive.finish(row, "outside window")
                return
            archive.ingest(cfg["user"], d, m, cfg["ocr"])
            curr = archive.current(cid, mid)
            if curr["seq"] != row["seq"] or curr["state"] != "current":
                return
            if media_id(m) != row["media_id"]:
                archive.finish(row, "changed media")
                return
            buf = CappedBytes()
            await client.download_media(m, file=buf)
            if not buf.tell():
                raise OSError("download empty")
            result = await asyncio.to_thread(recognize, buf.getvalue())
            archive.finish(
                row, result["state"], result.get("text", ""), result.get("engine", "")
            )
    except (errors.FloodWaitError, errors.UnauthorizedError, ConnectionError):
        raise
    except TooLarge:
        archive.finish(row, "oversize")
    except Exception:  # noqa: BLE001 - isolate decoder, transfer and worker failures by image
        # A poison image must not stop other chats or vanish without a status.
        attempt = row["tries"]
        archive.finish(
            row,
            "failed" if attempt >= 3 else "retry",
            delay=(30, 120, 600, 0)[min(3, attempt)],
        )


class Listener:
    def __init__(self, a, cfg):
        self.a = a
        self.cfg = cfg
        self.sources = {}
        self.warnings = {}
        self.scanned = {}
        self.latest_error = None
        self.last_message = None

    def publish(self, state, detail=""):
        write_json(
            STATUS,
            {
                "state": state,
                "at": now(),
                "detail": detail,
                "selected": len(self.cfg["chats"]),
                "available": len(self.sources),
                "ocr_chats": len(self.cfg["ocr"]),
                "latest_update": self.last_message,
                "last_scan": self.scanned,
                "issues": self.warnings,
                "archive": self.a.counts(),
                "backfill_complete": sum(
                    bool(self.a.cursor(c)[2]) for c in self.cfg["chats"]
                ),
            },
        )

    async def refresh(self, client):
        selected = set(self.cfg["chats"])
        found = {}
        async for d in dialogs(client, self.cfg["user"]):
            if (
                d.id in selected
                and not getattr(d.entity, "noforwards", False)
                and not getattr(d.entity, "ttl_period", None)
            ):
                found[d.id] = d
                if len(found) == len(selected):
                    break
        self.sources = found
        for cid in selected - set(found):
            self.warnings[cid] = (
                "Unavailable or protected. Check Telegram and your selection."
            )

    async def on_message(self, event):
        try:
            d = self.sources.get(event.chat_id)
            if d and wanted(self.cfg, event.message):
                self.a.ingest(self.cfg["user"], d, event.message, self.cfg["ocr"])
                self.last_message = now()
        except Exception as exc:  # noqa: BLE001 - propagate handler errors to the service loop
            self.latest_error = exc

    async def on_remove(self, event):
        try:
            cid = event.chat_id
            if cid in self.sources:
                for mid in event.deleted_ids:
                    self.a.erase(cid, mid)
            # No chat ID on some deletion notifications. Never guess the source.
        except Exception as exc:  # noqa: BLE001 - propagate handler errors to the service loop
            self.latest_error = exc

    async def catch_edits(self, client, d):
        # Check a recent window at reconnect/refresh. An absent ID is not proof of deletion.
        if not self.a.cursor(d.id)[0]:
            return
        async for m in client.iter_messages(d.input_entity, limit=BATCH, wait_time=1):
            if wanted(self.cfg, m):
                self.a.ingest(self.cfg["user"], d, m, self.cfg["ocr"])

    async def scan(self, client):
        if os.getenv("MINI_LIVE_ONLY") == "1":
            # A personal live client, with no bulk history requests or channel scraping.
            while True:
                async with asyncio.timeout(180):
                    await self.refresh(client)
                for cid in self.sources:
                    self.scanned[cid] = now()
                    self.warnings.pop(cid, None)
                await asyncio.sleep(600)
        refresh_due = 0
        while True:
            refresh = time.monotonic() >= refresh_due
            if refresh:
                async with asyncio.timeout(180):
                    await self.refresh(client)
                refresh_due = time.monotonic() + 600
            for cid, d in list(self.sources.items()):
                try:
                    async with asyncio.timeout(150):
                        if refresh:
                            await self.catch_edits(client, d)
                        await sync_chat(client, self.a, d, self.cfg)
                    self.scanned[cid] = now()
                    self.warnings.pop(cid, None)
                except (
                    errors.FloodWaitError,
                    errors.UnauthorizedError,
                    ConnectionError,
                ):
                    raise
                except (errors.RPCError, TimeoutError) as exc:
                    self.warnings[cid] = failure(exc)
                await asyncio.sleep(0.75)
            await asyncio.sleep(45)

    async def images(self, client):
        while True:
            job = self.a.pending(set(self.sources).intersection(self.cfg["ocr"]))
            if job:
                await photo_job(
                    client, self.a, self.sources[job["chat_id"]], job, self.cfg
                )
            await asyncio.sleep(1 if job else 3)

    async def monitor(self, client):
        while True:
            if self.latest_error:
                raise self.latest_error
            if not client.is_connected():
                raise ConnectionError()
            if settings(self.cfg["user"]) != self.cfg:
                raise SetupError("Watch settings changed. Restart the watcher.")
            if (
                os.getenv("MINI_CLOUD") == "1"
                and shutil.disk_usage(self.a.root).free < 64 * 1024 * 1024
            ):
                self.publish("low storage", "Export reports. Less than 64 MiB is free.")
                raise SetupError(
                    "Storage is low. Monitoring stopped before the disk filled."
                )
            self.a.export()
            self.publish(
                "connected"
                if self.scanned and self.sources
                else "checking selected chats"
            )
            await asyncio.sleep(12)

    async def listen(self, client):
        client.add_event_handler(self.on_message, events.NewMessage(incoming=True))
        client.add_event_handler(self.on_message, events.MessageEdited())
        client.add_event_handler(self.on_remove, events.MessageDeleted())
        tasks = [
            asyncio.create_task(fn(client))
            for fn in (self.scan, self.images, self.monitor)
        ]
        try:
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            for handler in (self.on_message, self.on_remove):
                client.remove_event_handler(handler)


async def run_service():
    logging.getLogger("telethon").setLevel(logging.CRITICAL)
    account = load()
    cfg = settings(account.user_id)
    archive = Archive(directory(account.user_id))
    delay = 5
    try:
        archive.reconcile(cfg)
        while True:
            listener = Listener(archive, cfg)
            start = time.monotonic()
            try:
                if archive.waiting():
                    listener.publish(
                        "Telegram rate limit",
                        f"Waiting {int(archive.waiting()) + 1} seconds.",
                    )
                    await asyncio.sleep(archive.waiting())
                account = load()
                if settings(account.user_id) != cfg:
                    raise SetupError("Settings changed. Restart Watch.")
                listener.publish("connecting")
                async with connected(account, updates=True) as client:
                    await listener.listen(client)
            except errors.FloodWaitError as exc:
                archive.pause(exc.seconds)
            except (SetupError, errors.UnauthorizedError, errors.AuthKeyError):
                raise SetupError(
                    "Account or settings changed. Open Watch to check local authorization."
                ) from None
            except (ConnectionError, TimeoutError, errors.RPCError, OSError) as exc:
                if time.monotonic() - start > 120:
                    delay = 5
                listener.publish("reconnecting", failure(exc))
                await asyncio.sleep(delay)
                delay = min(delay * 2, 300)
    finally:
        try:
            archive.export()
        finally:
            archive.close()
