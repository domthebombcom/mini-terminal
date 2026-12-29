"""Private, per-account watch database. Only derived review files leave SQLite, locally."""

import csv
import json
import os
import re
import sqlite3
import tempfile
import time
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path

from telethon import types

from inbox import SECURITY_CHAT, SetupError, incoming, record, utc

ROOT = (
    Path("/data/private")
    if os.getenv("MINI_CLOUD") == "1"
    else Path.home() / "Library" / "Application Support" / "Mini Terminal"
)
CONFIG = ROOT / "watch.json"
STATUS = ROOT / "watch-status.json"

SIGNAL = re.compile(
    r"(?i)(?<!\w)(?:ml|money\s*line|spread|parlay|teaser|btts|puck\s*line|"
    r"(?:over|under|[ou])\s*\d+(?:\.\d+)?|\d+(?:\.\d+)?\s*\+\s*(?:pts|points|yards|rebounds|assists))\b"
    r"|(?<!\d)[+\-−–]\s*\d{1,4}(?:\.\d+)?\b"
)
RECAP = re.compile(
    r"(?i)\b(?:recap|cashed|results?|swept|sweep|yesterday|last night)\b|[✅❌]"
)
FIELDS = [
    "chat",
    "sender",
    "posted_ET",
    "first_seen_UTC",
    "review",
    "possible_pick_lines",
    "caption",
    "photo_text",
    "image_status",
    "engine",
    "edited_UTC",
    "source",
    "chat_id",
    "sender_id",
    "message_id",
    "album",
    "media_id",
    "version",
    "revision_seen_UTC",
    "state",
    "type",
    "capture",
]


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def folder(path):
    path.mkdir(exist_ok=True, parents=True, mode=0o700)
    if path.is_symlink() or path.stat().st_uid != os.getuid():
        raise SetupError("Use an owner-controlled local data folder.")
    path.chmod(0o700)
    return path


def directory(uid):
    return ROOT / ("account-" + str(int(uid)))


@contextmanager
def atomic(path):
    folder(path.parent)
    tmp = tempfile.NamedTemporaryFile(  # noqa: SIM115 - context and cleanup below
        mode="w",
        encoding="utf-8",
        newline="",
        dir=path.parent,
        prefix=".new-",
        delete=False,
    )
    try:
        with tmp:
            yield tmp
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def write_json(path, obj):
    with atomic(path) as f:
        json.dump(obj, f)


def settings(uid):
    if not CONFIG.exists():
        raise SetupError("Choose chats in the Watch launcher first.")
    cfg = json.loads(CONFIG.read_text())
    if (
        cfg["user"] != uid
        or not cfg["chats"]
        or not set(cfg["ocr"]) <= set(cfg["chats"])
    ):
        raise SetupError(
            "Watch selection missing or for another account. Configure again."
        )
    if any(type(i) is not int or i in (0, uid, SECURITY_CHAT) for i in cfg["chats"]):
        raise SetupError("Invalid watch selection.")
    return cfg


def permitted(d, m, uid):
    return (
        d.id not in (uid, SECURITY_CHAT)
        and incoming(m, uid)
        and m.chat_id == d.id
        and m.sender_id != SECURITY_CHAT
        and not m.noforwards
        and not getattr(d.entity, "noforwards", False)
        and not getattr(d.entity, "ttl_period", None)
        and not getattr(m.media, "spoiler", False)
        and not getattr(m, "restriction_reason", None)
    )


def media_id(m):
    obj = getattr(m.media, "photo", None) or getattr(m.media, "document", None)
    return str(getattr(obj, "id", "") or "")


def image_status(d, m, enabled):
    if not isinstance(m.media, (types.MessageMediaPhoto, types.MessageMediaDocument)):
        return ""
    if isinstance(m.media, types.MessageMediaDocument):
        if m.sticker or m.gif or m.video:
            return ""
        mime = getattr(m.document, "mime_type", "") or ""
        if not mime.startswith("image/"):
            return ""
        if mime not in ("image/png", "image/jpeg", "image/webp"):
            return "unsupported"
    if d.id not in enabled:
        return "OCR off"
    if not media_id(m):
        return "unavailable"
    from watch_ocr import MAX_BYTES

    size = getattr(m.file, "size", None)
    return "oversize" if size and size > MAX_BYTES else "queued"


def classify(row):
    parts = [row["caption"], row["photo_text"]]
    seen = {}
    for part in parts:
        for line in part.splitlines():
            s = " ".join(line.split())
            if SIGNAL.search(s):
                seen.setdefault(s.casefold(), s)
    if row["state"] != "current":
        label = row["state"]
    elif RECAP.search("\n".join(parts)):
        label = "check recap"
    elif seen:
        label = "possible pick"
    elif row["image_status"] in ("queued", "retry"):
        label = "pending image"
    elif row["image_status"]:
        label = "review image"
    else:
        label = "other"
    return label, "\n".join(seen.values())


def review(row):
    available = set(row.keys())
    item = {k: row[k] for k in FIELDS if k in available}
    item["review"], item["possible_pick_lines"] = classify(row)
    return item


def daily_add(groups, item):
    """Summarize current posts once. Keep recap claims out of the pick examples."""
    if item["state"] != "current":
        return
    day = item["posted_ET"][:10]
    group = groups.setdefault(
        (day, item["chat_id"]),
        {
            "date_ET": day,
            "chat": item["chat"],
            "chat_id": item["chat_id"],
            "messages": 0,
            "possible_pick_posts": 0,
            "recap_posts": 0,
            "photos_read": 0,
            "photos_pending": 0,
            "photos_unread": 0,
            "pick_excerpts": [],
            "recap_excerpts": [],
            "other_excerpts": [],
        },
    )
    group["messages"] += 1
    status = item["image_status"]
    if status == "read":
        group["photos_read"] += 1
    elif status in ("retry", "queued"):
        group["photos_pending"] += 1
    elif status:
        group["photos_unread"] += 1
    text = item["caption"] + " " + item["photo_text"]
    if item["review"] == "possible pick":
        group["possible_pick_posts"] += 1
        dest = group["pick_excerpts"]
        text = item["possible_pick_lines"]
    elif item["review"] == "check recap":
        group["recap_posts"] += 1
        dest = group["recap_excerpts"]
    else:
        dest = group["other_excerpts"]
    if len(dest) < 3 and text.strip():
        preview = " ".join(text.split())
        if len(preview) > 200:
            preview = preview[:199] + "…"
        dest.append(f"{item['posted_ET'][11:16]}  #{item['message_id']}  {preview}")


def daily_write(path, groups):
    with atomic(path) as f:
        f.write("\ufeff")
        writer = csv.writer(f)
        for i, group in enumerate(groups.values()):
            if not i:
                writer.writerow(group.keys())
            writer.writerow(
                [
                    safe("\n".join(value) if isinstance(value, list) else value)
                    for value in group.values()
                ]
            )


def safe(value):
    if isinstance(value, str):
        value = value.replace("\x00", "")
        if value.lstrip(" \t\r\n\ufeff").startswith(("=", "+", "-", "@")):
            return "'" + value
    return value


SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=FULL;
PRAGMA secure_delete=ON;
CREATE TABLE IF NOT EXISTS posts (
 seq INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER, message_id INTEGER, version INTEGER,
 chat TEXT, sender TEXT, sender_id TEXT, posted_ET TEXT, first_seen_UTC TEXT, revision_seen_UTC TEXT, edited_UTC TEXT,
 caption TEXT, type TEXT, media_id TEXT, album TEXT, source TEXT, state TEXT,
 image_status TEXT, engine TEXT DEFAULT '', photo_text TEXT DEFAULT '',
 tries INTEGER DEFAULT 0, due REAL DEFAULT 0, fingerprint TEXT,
 UNIQUE(chat_id,message_id,version)
);
CREATE INDEX IF NOT EXISTS work ON posts(state,image_status,due);
CREATE INDEX IF NOT EXISTS month ON posts(substr(posted_ET,1,7));
CREATE TABLE IF NOT EXISTS cursors(chat_id INTEGER PRIMARY KEY, hi INTEGER, lo INTEGER, done INTEGER);
CREATE TABLE IF NOT EXISTS dirty(month TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS control(id INTEGER PRIMARY KEY, resume_at REAL);
CREATE TABLE IF NOT EXISTS erased(chat_id INTEGER, message_id INTEGER, PRIMARY KEY(chat_id,message_id));
CREATE TABLE IF NOT EXISTS history_imports(
 chat_id INTEGER, message_id INTEGER, allow_ocr INTEGER NOT NULL,
 PRIMARY KEY(chat_id,message_id)
);
"""


class Archive:
    def __init__(self, root):
        self.root = folder(root)
        self.db = sqlite3.connect(root / "watch.sqlite3", timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def close(self):
        self.db.close()

    def touch(self, stamp):
        self.db.execute("INSERT OR IGNORE INTO dirty VALUES (?)", (stamp[:7],))

    def current(self, cid, mid):
        return self.db.execute(
            "SELECT * FROM posts WHERE chat_id=? AND message_id=? ORDER BY version DESC LIMIT 1",
            (cid, mid),
        ).fetchone()

    def erase(self, cid, mid):
        # An observed deletion cannot be resurrected by an older in-flight page.
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO erased VALUES(?,?)", (cid, mid))
            prev = self.current(cid, mid)
            if prev and prev["state"] != "removed":
                self.db.execute(
                    """UPDATE posts SET caption='',photo_text='',image_status='',
                 state='removed',source='',fingerprint='',media_id='',engine='',sender='',sender_id='' WHERE chat_id=? AND message_id=?""",
                    (cid, mid),
                )
                self.touch(prev["posted_ET"])

    def history_permission(self, cid, mid):
        """None for normal captures, otherwise the owner's decision at import."""
        row = self.db.execute(
            "SELECT allow_ocr FROM history_imports WHERE chat_id=? AND message_id=?",
            (cid, mid),
        ).fetchone()
        return bool(row[0]) if row else None

    def ingest(self, uid, d, m, ocr, *, historical=False):
        cid = d.id
        if not m or getattr(m, "chat_id", None) != cid or not getattr(m, "id", None):
            return
        mid = m.id
        prev = self.current(cid, mid)
        if historical and prev:
            return
        if not permitted(d, m, uid):
            if prev:
                self.erase(cid, mid)
            return
        if self.db.execute(
            "SELECT 1 FROM erased WHERE chat_id=? AND message_id=?", (cid, mid)
        ).fetchone():
            return
        x = record(d, m)
        edit = utc(m.edit_date).isoformat(timespec="seconds") if m.edit_date else ""
        media = media_id(m)
        fp = json.dumps([x["text"], x["type"], media], ensure_ascii=False)
        if prev and self.history_permission(cid, mid) is False:
            ocr = ()
        status = image_status(d, m, ocr)
        with self.db:
            if prev:
                if prev["edited_UTC"] > edit:
                    return
                if prev["fingerprint"] == fp:
                    if (
                        prev["image_status"] in ("OCR off", "outside window")
                        and status == "queued"
                    ):
                        self.db.execute(
                            "UPDATE posts SET image_status='queued' WHERE seq=?",
                            (prev["seq"],),
                        )
                        self.touch(x["received_et"])
                    return
                self.db.execute(
                    "UPDATE posts SET state='superseded' WHERE seq=?", (prev["seq"],)
                )
            source = ""
            if isinstance(m.peer_id, types.PeerChannel):
                source = f"https://t.me/c/{m.peer_id.channel_id}/{mid}"
            stamp = now()
            self.db.execute(
                """INSERT INTO posts(chat_id,message_id,version,chat,sender,sender_id,posted_ET,first_seen_UTC,
              revision_seen_UTC,edited_UTC,caption,type,media_id,album,source,state,image_status,fingerprint)
              VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'current',?,?)""",
                (
                    cid,
                    mid,
                    1 if not prev else prev["version"] + 1,
                    x["chat"],
                    x["sender"],
                    str(m.sender_id or ""),
                    x["received_et"],
                    stamp if not prev else prev["first_seen_UTC"],
                    stamp,
                    edit,
                    x["text"],
                    x["type"],
                    media,
                    str(m.grouped_id or ""),
                    source,
                    status,
                    fp,
                ),
            )
            self.touch(x["received_et"])
            if historical:
                self.db.execute(
                    "INSERT INTO history_imports VALUES(?,?,?)",
                    (cid, mid, int(cid in ocr)),
                )
        return True

    def reconcile(self, cfg):
        with self.db:
            for r in self.db.execute("SELECT DISTINCT chat_id FROM posts"):
                cid = r[0]
                # Changing the history window pauses jobs, never erases prior evidence.
                eligible = """state='current' AND chat_id=:cid
                    AND image_status IN ('OCR off','queued','retry','outside window')"""
                target = """CASE WHEN :disabled THEN 'OCR off'
                    WHEN EXISTS(SELECT 1 FROM history_imports h WHERE h.chat_id=posts.chat_id
                      AND h.message_id=posts.message_id AND h.allow_ocr=0) THEN 'OCR off'
                    WHEN EXISTS(SELECT 1 FROM history_imports h WHERE h.chat_id=posts.chat_id
                      AND h.message_id=posts.message_id) THEN
                      CASE WHEN image_status='retry' THEN 'retry' ELSE 'queued' END
                    WHEN julianday(posted_ET) < julianday(:since) THEN 'outside window'
                    WHEN image_status='retry' THEN 'retry' ELSE 'queued' END"""
                params = {
                    "disabled": cid not in cfg["ocr"],
                    "cid": cid,
                    "since": cfg["since"],
                }
                changed = f"{eligible} AND image_status != ({target})"
                self.db.execute(
                    f"""INSERT OR IGNORE INTO dirty SELECT DISTINCT substr(posted_ET,1,7)
                    FROM posts WHERE {changed}""",
                    params,
                )
                self.db.execute(
                    f"UPDATE posts SET image_status=({target}),due=0,tries=0 WHERE {changed}",
                    params,
                )

    def finish(self, row, state, text="", engine="", delay=0):
        with self.db:
            self.db.execute(
                """UPDATE posts SET image_status=?,photo_text=?,engine=?,tries=tries+1,due=?
              WHERE seq=? AND state='current' AND image_status IN ('queued','retry')""",
                (state, text, engine, time.time() + delay, row["seq"]),
            )
            self.touch(row["posted_ET"])

    def pending(self, ids):
        ids = tuple(ids)
        if not ids:
            return None
        return self.db.execute(
            """SELECT * FROM posts WHERE state='current' AND image_status IN ('queued','retry')
          AND due<=? AND chat_id IN ("""
            + ",".join("?" for _ in ids)
            + ") ORDER BY tries DESC, posted_ET DESC,seq DESC LIMIT 1",
            (time.time(), *ids),
        ).fetchone()

    def pause(self, seconds):
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO control VALUES(1,?)",
                (time.time() + seconds + 1,),
            )

    def waiting(self):
        row = self.db.execute("SELECT resume_at FROM control WHERE id=1").fetchone()
        return max(0, row[0] - time.time()) if row else 0

    def cursor(self, cid):
        c = self.db.execute(
            "SELECT hi,lo,done FROM cursors WHERE chat_id=?", (cid,)
        ).fetchone()
        return tuple(c) if c else (0, 0, 0)

    def checkpoint(self, cid, hi, lo, done):
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO cursors VALUES(?,?,?,?)",
                (cid, hi, lo, int(done)),
            )

    def export(self):
        # One snapshot per month. Write only months changed since the last flush.
        for (month,) in self.db.execute("SELECT month FROM dirty").fetchall():
            groups = {}
            with atomic(self.root / "Review" / (month + ".csv")) as f:
                f.write("\ufeff")
                out = csv.writer(f)
                out.writerow(FIELDS)
                for row in self.db.execute(
                    """SELECT posts.*, CASE WHEN h.chat_id IS NULL THEN 'watch'
                       ELSE 'manual history' END AS capture FROM posts
                       LEFT JOIN history_imports h USING(chat_id,message_id)
                       WHERE substr(posted_ET,1,7)=? ORDER BY posted_ET DESC,seq DESC""",
                    (month,),
                ):
                    obj = review(row)
                    out.writerow([safe(obj[k]) for k in FIELDS])
                    daily_add(groups, obj)
            daily_write(self.root / "Review" / "Daily" / (month + ".csv"), groups)
            with self.db:
                self.db.execute("DELETE FROM dirty WHERE month=?", (month,))

    def counts(self):
        return {
            s or "text or other": n
            for s, n in self.db.execute(
                "SELECT image_status,count(*) FROM posts WHERE state='current' GROUP BY image_status"
            )
        }


def dashboard_counts(root, status):
    """Read the current snapshot even if live intake is paused between heartbeats."""
    path = root / "watch.sqlite3"
    if not path.is_file() or path.is_symlink():
        return status
    with closing(
        sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)
    ) as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='history_imports'"
        ).fetchone():
            return status
        rows = db.execute(
            """SELECT image_status,count(*),count(h.chat_id) FROM posts
               LEFT JOIN history_imports h USING(chat_id,message_id)
               WHERE state='current' GROUP BY image_status"""
        ).fetchall()
    return {
        **status,
        "archive": {k or "text or other": n for k, n, _ in rows},
        "imported": sum(n for _, _, n in rows),
    }


def queue_page(uid, cid, before=0, limit=30):
    """A second scope check is required by the MCP adapter before calling this."""
    cfg = settings(uid)
    if (
        cid not in cfg["chats"]
        or cid not in cfg["ocr"]
        or not 1 <= limit <= 100
        or before < 0
    ):
        raise SetupError("Choose a watched, OCR-enabled chat and request 1–100 rows.")
    path = directory(uid) / "watch.sqlite3"
    if not path.is_file():
        raise SetupError("Start the watcher first.")
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=3)
    db.row_factory = sqlite3.Row
    try:
        rows = []
        length = 0
        it = db.execute(
            """SELECT * FROM posts WHERE chat_id=? AND state='current'
             AND (?='' OR julianday(posted_ET)>=julianday(?))
             AND (?=0 OR seq<?) ORDER BY seq DESC LIMIT ?""",
            (cid, cfg["since"], cfg["since"], before, before, limit + 1),
        )
        for row in it:
            if len(rows) >= limit or length >= 24000:
                return {"rows": rows, "next_before": rows[-1]["sequence"]}
            obj = review(row)
            for key in ("caption", "photo_text", "possible_pick_lines"):
                if len(obj[key]) > 8000:
                    obj[key] = (
                        obj[key][:8000] + "\n[See full text in local review file]"
                    )
            length += sum(len(str(s)) for s in obj.values())
            rows.append({**obj, "sequence": row["seq"]})
        return {"rows": rows, "next_before": None}
    finally:
        db.close()
