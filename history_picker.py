"""Owner-operated channel reader. One page per tap, no background history jobs."""

import secrets
import shutil
from contextlib import closing
from datetime import UTC, datetime, timedelta

from telethon import functions, types, utils

import inbox_auth as auth
from inbox import EASTERN, SetupError, dialogs, kind, utc
from watch_store import Archive, directory, media_id, permitted, settings

PAGE = 20
EXPIRED = "This page expired. Open Import history again."


async def channels(client, uid, allowed):
    remaining = set(allowed)
    async for d in dialogs(client, uid):
        if d.id not in remaining:
            continue
        remaining.remove(d.id)
        if (
            isinstance(d.input_entity, types.InputPeerChannel)
            and utils.get_peer_id(d.input_entity) == d.id
            and getattr(d.entity, "broadcast", False)
            and not any(
                getattr(d.entity, attr, None)
                for attr in ("noforwards", "ttl_period", "restricted", "left", "kicked")
            )
        ):
            yield d
        if not remaining:
            break


def cutoff(value):
    if not value:
        return None
    try:
        # The chosen day is inclusive, including 23- and 25-hour local days.
        end = datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=EASTERN) + timedelta(
            days=1
        )
        if end.year >= 2013 and end < datetime.now(EASTERN) + timedelta(days=1):
            return end.astimezone(UTC)
    except (ValueError, OverflowError):
        pass
    raise SetupError("Choose a date from 2013 through today.")


def snapshot(m):
    return (
        utc(m.date),
        m.edit_date,
        kind(m),
        m.message or "",
        media_id(m),
        m.grouped_id,
    )


def eligible(d, m, uid):
    return (
        isinstance(m, types.Message)
        and m.id > 0
        and permitted(d, m, uid)
        and isinstance(m.peer_id, types.PeerChannel)
        and not m.action
        and not any(isinstance(e, types.MessageEntitySpoiler) for e in m.entities or ())
    )


class Picker:
    def __init__(self, uid, names):
        self.uid = uid
        self.names = names
        self.token = secrets.token_urlsafe(18)
        self.channel = None
        self.items = {}
        self.before = None
        self.photo_option = False

    @classmethod
    async def open(cls, account):
        uid = account.user_id
        cfg = settings(uid)
        async with auth.connected(account) as client:
            names = {
                d.id: auth.clean(d.name or "Unnamed")
                async for d in channels(client, uid, cfg["chats"])
            }
        if not names:
            raise SetupError(
                "No watched channels allow this. Check the watch list and Telegram restrictions."
            )
        return cls(uid, names)

    async def act(self, account, action, fields):
        if account.user_id != self.uid or fields.get("page") != [self.token]:
            raise SetupError(EXPIRED)
        cfg = settings(self.uid)
        cid, before, until, selected = self.channel, 0, None, set()
        try:
            if action == "preview" and cid is None:
                (channel,) = fields["channel"]
                cid = int(channel)
                until = cutoff(fields.get("through", [""])[0])
            elif action == "older" and self.before:
                before = self.before
            elif action == "save_history" and cid is not None:
                selected = set(map(int, fields.get("post", [])))
                if not selected:
                    raise SetupError(
                        "Check the individual posts you want to import first."
                    )
                if not selected <= self.items.keys():
                    raise SetupError(EXPIRED)
            else:
                raise SetupError(EXPIRED)
        except (KeyError, ValueError):
            raise SetupError(EXPIRED) from None
        if cid not in self.names or cid not in cfg["chats"]:
            raise SetupError(EXPIRED)
        async with auth.connected(account) as client:
            d = await anext(channels(client, self.uid, [cid]), None)
            if not d:
                raise SetupError(
                    "This channel is unavailable or protected. Check Telegram."
                )
            if selected:
                allow = fields.get("photo_permission") == ["yes"]
                if allow and (not self.photo_option or cid not in cfg["ocr"]):
                    raise SetupError("Photo reading requires an authorized OCR source.")
                if shutil.disk_usage(directory(self.uid).parent).free < 64 * 1024**2:
                    raise SetupError("Storage is low. Check FadeHost before importing.")
                # Recheck edits and access. Never trust submitted post bodies or arbitrary IDs.
                fresh = await client.get_messages(d.input_entity, ids=sorted(selected))
                if settings(self.uid) != cfg:
                    raise SetupError(EXPIRED)
                added = 0
                with closing(Archive(directory(self.uid))) as archive:
                    for m in fresh:
                        if (
                            eligible(d, m, self.uid)
                            and m.id in selected
                            and self.items[m.id] == snapshot(m)
                            and archive.ingest(
                                self.uid,
                                d,
                                m,
                                cfg["ocr"] if allow else (),
                                historical=True,
                            )
                        ):
                            added += 1
                    archive.export()
                for mid in selected:
                    self.items.pop(mid)
                self.token = secrets.token_urlsafe(18)
                return (
                    f"Imported {added} of {len(selected)}. Existing, edited or unavailable posts are skipped. "
                    "See Excel reports on the dashboard."
                )
            result = await client(
                functions.messages.GetHistoryRequest(
                    peer=d.input_entity,
                    offset_id=before,
                    offset_date=until,
                    add_offset=0,
                    limit=PAGE,
                    max_id=0,
                    min_id=0,
                    hash=0,
                )
            )
            page = result.messages[:PAGE]
            ids = [m.id for m in page if m.id > 0 and (not before or m.id < before)]
            self.items = {
                m.id: snapshot(m)
                for m in page
                if m.id in ids
                and eligible(d, m, self.uid)
                and (not until or utc(m.date) < until)
            }
            self.channel = cid
            self.before = min(ids) if ids and len(page) == PAGE else None
            self.photo_option = cid in cfg["ocr"]
            self.token = secrets.token_urlsafe(18)
            return ""
