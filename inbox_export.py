"""Stream Telegram history to an Excel workbook locally, without a message cache."""

import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile

from telethon import errors

from inbox import SetupError, dialogs, failure, incoming, record

MAX_RECORDS = 1_048_575  # One row is reserved for the header.
HEAD = (
    "Received (ET)",
    "Chat",
    "Type",
    "Message or caption",
    "Sender",
    "Message ID",
    "Received (UTC)",
    "Chat ID",
)
SUMMARY = ("Chat", "Chat ID", "Archived", "Received", "Coverage")
NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG = "http://schemas.openxmlformats.org/package/2006"
INVALID = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
ESCAPE = re.compile(r"_(?=x[0-9A-Fa-f]{4}_)")
STYLES = f"""<styleSheet xmlns="{NS}">
<numFmts count="1"><numFmt numFmtId="164" formatCode="yyyy-mm-dd hh:mm:ss"/></numFmts>
<fonts count="2"><font><sz val="10"/><name val="Helvetica Neue"/></font>
<font><b/><color rgb="FFFFFFFF"/><sz val="10"/><name val="Helvetica Neue"/></font></fonts>
<fills count="3"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill>
<fill><patternFill patternType="solid"><fgColor rgb="FF233B50"/><bgColor indexed="64"/></patternFill></fill></fills>
<borders count="1"><border/></borders>
<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
<cellXfs count="4">
<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>
<xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1"/>
<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>
<xf numFmtId="49" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1" applyNumberFormat="1">
<alignment vertical="top" wrapText="1"/></xf></cellXfs>
<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
</styleSheet>"""


def literal(text):
    # Text is always an inline string, including numeric IDs, URLs and formula-like input.
    return escape(ESCAPE.sub("_x005F_", INVALID.sub("\ufffd", text))).replace("\r", "&#13;")


def cell(ref, value, header=False):
    if isinstance(value, datetime):
        serial = (value.replace(tzinfo=None) - datetime(1899, 12, 30)).total_seconds() / 86400
        return f'<c r="{ref}" s="2"><v>{serial}</v></c>'
    if isinstance(value, int):
        return f'<c r="{ref}"><v>{value}</v></c>'
    style = 1 if header else 3
    return f'<c r="{ref}" t="inlineStr" s="{style}"><is><t xml:space="preserve">{literal(value)}</t></is></c>'


class Stream:
    def __init__(self, archive):
        self.archive, self.names, self.out = archive, [], None

    def start(self, title, headers, widths):
        self.end()
        self.names.append(title)
        self.out = self.archive.open(
            f"xl/worksheets/sheet{len(self.names)}.xml", "w", force_zip64=True
        )
        self.count, self.last = 0, chr(64 + len(headers))
        self.write(
            f'<worksheet xmlns="{NS}"><sheetViews><sheetView workbookViewId="0">'
            '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
            "</sheetView></sheetViews><cols>"
        )
        for i, width in enumerate(widths, 1):
            self.write(f'<col min="{i}" max="{i}" width="{width}" customWidth="1"/>')
        self.write("</cols><sheetData>")
        self.row(headers)

    def write(self, xml):
        self.out.write(xml.encode("utf-8"))

    def row(self, values):
        self.count += 1
        n = self.count
        body = "".join(cell(f"{chr(65 + i)}{n}", v, n == 1) for i, v in enumerate(values))
        self.write(f'<row r="{n}">{body}</row>')

    def end(self):
        if self.out is not None:
            try:
                self.write(
                    f'</sheetData><autoFilter ref="A1:{self.last}{self.count}"/></worksheet>'
                )
            finally:
                self.out.close()
                self.out = None

    def finish(self):
        self.end()
        types = f'<Types xmlns="{PKG}/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        rels = f'<Relationships xmlns="{PKG}/relationships">'
        book = f'<workbook xmlns="{NS}" xmlns:r="{REL}"><sheets>'
        mime = "application/vnd.openxmlformats-officedocument.spreadsheetml."
        for i, name in enumerate(self.names, 1):
            path = f"worksheets/sheet{i}.xml"
            types += f'<Override PartName="/xl/{path}" ContentType="{mime}worksheet+xml"/>'
            rels += f'<Relationship Id="r{i}" Type="{REL}/worksheet" Target="{path}"/>'
            book += f'<sheet name="{name}" sheetId="{i}" r:id="r{i}"/>'
        for name, kind in [("styles", "styles"), ("workbook", "sheet.main")]:
            types += f'<Override PartName="/xl/{name}.xml" ContentType="{mime}{kind}+xml"/>'
        rels += f'<Relationship Id="styles" Type="{REL}/styles" Target="styles.xml"/>'
        self.archive.writestr("[Content_Types].xml", types + "</Types>")
        self.archive.writestr(
            "_rels/.rels",
            f'<Relationships xmlns="{PKG}/relationships">'
            f'<Relationship Id="r1" Type="{REL}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        )
        self.archive.writestr("xl/workbook.xml", book + "</sheets></workbook>")
        self.archive.writestr("xl/_rels/workbook.xml.rels", rels + "</Relationships>")
        self.archive.writestr("xl/styles.xml", STYLES)


async def export(client, owner, directory=None, progress=print):
    """Full snapshot, grouped by chat, newest first. Never silently label partial data complete."""
    dest = Path(directory) if directory else Path.home() / "Mini Terminal Exports"
    dest.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Allow Telegram to pace a long export without blocking the interactive tools.
    client.flood_sleep_threshold = 300
    choices = [d async for d in dialogs(client, owner)]
    if not choices:
        raise SetupError("Telegram returned no chats to export.")
    fd, name = tempfile.mkstemp(prefix=".inbox-", suffix=".tmp", dir=dest)
    os.close(fd)
    temp = Path(name)
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%f")
    report, total, failed = [], 0, 0
    stopped = False
    try:
        with ZipFile(temp, "w", compression=ZIP_DEFLATED, compresslevel=4) as archive:
            book = Stream(archive)
            widths = (25, 34, 16, 85, 32, 19, 25, 26)
            book.start("Messages", HEAD, widths)
            try:
                for i, d in enumerate(choices, 1):
                    if stopped:
                        failed += 1
                        report.append(
                            [
                                d.name or str(d.id),
                                str(d.id),
                                "Yes" if d.archived else "No",
                                0,
                                "Skipped after Telegram requested a pause",
                            ]
                        )
                        continue
                    count, status = 0, "Reached end of available history"
                    progress(f"Chat {i} of {len(choices)}. {total:,} received messages so far.")
                    try:
                        async for m in client.iter_messages(
                            d.input_entity, limit=None, wait_time=1
                        ):
                            if not incoming(m, owner):
                                continue
                            r = record(d, m)
                            if book.count > MAX_RECORDS:
                                book.start(f"Messages {len(book.names) + 1}", HEAD, widths)
                            book.row(
                                [
                                    datetime.fromisoformat(r["received_et"]),
                                    r["chat"],
                                    r["type"],
                                    r["text"],
                                    r["sender"],
                                    r["message_id"],
                                    datetime.fromisoformat(r["received_utc"]),
                                    r["chat_id"],
                                ]
                            )
                            count += 1
                            total += 1
                            if count % 1000 == 0:
                                progress(f"{total:,} messages written.")
                    except errors.UnauthorizedError:
                        raise
                    except errors.FloodWaitError as exc:
                        if not total:
                            raise
                        stopped = True
                        failed += 1
                        status = "Incomplete. " + failure(exc)
                        progress(status)
                    except errors.RPCError as exc:
                        failed += 1
                        status = "Incomplete. " + failure(exc)
                    report.append(
                        [
                            d.name or str(d.id),
                            str(d.id),
                            "Yes" if d.archived else "No",
                            count,
                            status,
                        ]
                    )
                book.start("Chats", SUMMARY, (40, 26, 16, 16, 68))
                for line in report:
                    book.row(line)
                book.finish()
            finally:
                book.end()
        path = dest / f"Received-{stamp}{'-partial' if failed else ''}.xlsx"
        temp.replace(path)
        return path, total, failed
    finally:
        temp.unlink(missing_ok=True)
