"""Server-rendered owner console. No scripts, trackers or external assets."""

import html
import os
import re
from pathlib import Path

from starlette.responses import HTMLResponse

from inbox import EASTERN


def e(value):
    return html.escape(str(value), quote=True)


STYLE = """
*{box-sizing:border-box}body{margin:0;background:#f4f6f5;color:#19342e;font:16px/1.5 system-ui,sans-serif}
main{margin:36px auto;padding:0 18px 32px;max-width:730px}header{display:flex;align-items:center;
justify-content:space-between;gap:10px;margin:0 0 26px}strong{letter-spacing:.03em}header strong:before{
content:"";display:inline-block;background:#197655;border-radius:4px;width:14px;height:14px;margin-right:9px}
h1{font-size:clamp(1.65rem,5vw,2.2rem);line-height:1.18;letter-spacing:-.035em;margin:12px 0}
h2{font-size:1.1rem;margin:0 0 12px}p{margin:10px 0;color:#49615b}
article{background:white;border-radius:14px;border:1px solid #d6e0dc;padding:20px;margin:14px 0}
button,a{font:inherit;font-weight:600}a{color:#12674b}button{cursor:pointer;padding:11px 17px;
color:white;border:0;border-radius:9px;background:#155842}button.sub{color:#274e42;background:#e6ede9}
label{display:block;margin:12px 0}input:not([type=checkbox]){width:100%;padding:12px;font:inherit;
border:1px solid #93aca2;border-radius:8px;margin:6px 0}input[type=checkbox]{accent-color:#145a42;
width:19px;height:19px;vertical-align:middle}small{color:#506962}aside{background:#fef3d5;padding:14px;
border-radius:8px;margin:14px 0}.row{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.grid{display:grid;grid-template-columns:repeat(3,1fr);gap:10px}.grid b{font-size:1.48em;display:block}
.entry{display:grid;grid-template-columns:minmax(0,1fr) 62px 58px;align-items:center;gap:6px;padding:8px 0;
border-top:1px solid #e8eeeb;overflow-wrap:anywhere}.entry label{text-align:center;margin:4px 0}
img{display:block;max-width:100%;width:290px;margin:auto}code{overflow-wrap:anywhere}
details{border-top:1px solid #d6e0dc;padding-top:16px;margin-top:20px}
summary{cursor:pointer;color:#12674b;font-weight:600}details form{margin-top:12px}
aside label:last-child{margin-bottom:0}
.post{border-top:1px solid #d6e0dc;padding:12px 0;overflow-wrap:anywhere}
.post span{display:block;white-space:pre-wrap;margin:6px 0}
"""


def page(body, csrf="", notice=""):
    link = form(csrf, "lock", "Lock", subtle=True) if csrf else ""
    note = f"<aside>{e(notice)}</aside>" if notice else ""
    return HTMLResponse(
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="referrer" content="same-origin">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>Mini Terminal · Private watch</title><style>{STYLE}</style></head>"
        f"<body><main><header><strong>Mini Terminal</strong>{link}</header>"
        f"{note}{body}<small>Private workspace · Telegram API · Eastern time for reports</small>"
        "</main></body></html>"
    )


def form(csrf, action, label, fields="", subtle=False):
    css = "sub" if subtle else "primary"
    return (
        '<form method="post" action="/" enctype="application/x-www-form-urlencoded" autocomplete="off">'
        f'<input type="hidden" name="csrf" value="{e(csrf)}">'
        f'<input type="hidden" name="action" value="{e(action)}">{fields}'
        f'<button class="{css}" type="submit">{e(label)}</button></form>'
    )


def form_error(reason):
    response = page(
        "<h1>Form wasn’t submitted</h1><article>"
        f"<p>{e(reason)}</p>"
        '<a href="/">Reopen dashboard</a></article>'
    )
    response.status_code = 403
    return response


def secret(name, label):
    return f'<label>{e(label)}<input type="password" name="{name}" maxlength="200" required autocomplete="off"></label>'


def locked(notice=""):
    return page(
        "<h1>Private watch</h1><article><h2>Unlock your dashboard</h2>"
        "<p>Use the private <code>WATCH_ADMIN_KEY</code> saved in FadeHost. "
        "Keep your Google and Telegram passwords separate.</p>"
        + form("", "unlock", "Unlock", secret("key", "Dashboard key"))
        + "</article>",
        notice=notice,
    )


def setup_help():
    return (
        "<h1>Check the Telegram settings</h1><article>"
        "<p>Open API development tools at "
        '<a href="https://my.telegram.org/apps" target="_blank" rel="noreferrer">my.telegram.org</a>. '
        "Copy the app ID and hash from the same application.</p>"
        "<p>In FadeHost, open Settings → Environment variables. Save the corrected values "
        "and reopen this page after the app restarts. Keep your dashboard key unchanged.</p></article>"
    )


def signin(csrf, stage, image, phone, *, check_hash=False, hint=""):
    head = "<h1>Link your Telegram account</h1><article>"
    if stage == "code":
        body = f"<h2>Enter your login code</h2><p>{e(hint)}</p>"
        body += (
            "<p>Return to this tab. Enter the code only here and keep it private.</p>"
        )
        body += form(
            csrf,
            "code",
            "Verify",
            '<label>One-time code<input type="password" name="value" required '
            'maxlength="200" autocomplete="one-time-code" autocapitalize="none" spellcheck="false"></label>',
        )
    elif stage == "password":
        body = "<h2>Two-step verification</h2><p>Telegram requires the password you set for two-step verification.</p>"
        body += form(
            csrf,
            "password",
            "Complete sign-in",
            secret("value", "Telegram two-step password"),
        )
    elif stage == "qr":
        body = (
            "<p>In Telegram open Settings → Devices → Link Desktop Device. Scan this private QR and check the connection.</p>"
            f'<img alt="Temporary Telegram device authorization" src="data:image/png;base64,{image}">'
            + form(csrf, "check", "Check connection")
        )
    else:
        body = "<h2>Sign in by phone</h2><p>Signing in gives this server a full Telegram session. Only continue on your own private deployment.</p>"
        confirm = ""
        if check_hash:
            confirm = (
                "<aside>The saved app hash has an unusual format. Check it against the complete "
                '<b>App api_hash</b> in <a href="https://my.telegram.org/apps" target="_blank" rel="noreferrer">Telegram API development tools</a>. '
                "If different, correct TELEGRAM_API_HASH in FadeHost first."
                '<label><input type="checkbox" name="confirm_hash" value="yes" required> '
                "I checked the saved hash and want Telegram to verify these app credentials.</label></aside>"
            )
        if phone:
            body += form(csrf, "phone", "Send a code to my configured number", confirm)
        else:
            number = (
                '<label>Telegram phone number<input type="tel" name="value" '
                'autocomplete="tel" inputmode="tel" placeholder="+1 202 555 0123" '
                'maxlength="48" aria-describedby="phone-help" required></label>'
                '<small id="phone-help">Include + and your country code. For the US, enter +1 and your ten-digit number.</small>'
            )
            body += form(csrf, "phone", "Send login code", number + confirm)
            body += "<p><small>Telegram may deliver your code inside the Telegram app. Never share your code or password.</small></p>"
            body += "<details><summary>Use a QR code instead</summary>"
            body += form(csrf, "qr", "Show sign-in QR", confirm, subtle=True)
            body += "</details>"
    if stage:
        body += "<br>" + form(csrf, "cancel", "Cancel sign-in", subtle=True)
    return head + body + "</article>"


def choices(csrf, dialogs, config, nonce, bot=False):
    fields = f'<input type="hidden" name="round" value="{e(nonce)}">'
    fields += '<div class="entry"><b>Source</b><b>Watch</b><b>OCR</b></div>'
    for cid, name in dialogs.items():
        fields += f'<div class="entry"><span dir="auto">{e(name)}<br><small>{cid}</small></span>'
        for key in ("chats", "ocr"):
            checked = (
                " checked" if key == "chats" and cid in config.get("chats", []) else ""
            )
            fields += (
                f'<label><input type="checkbox" name="{key}" value="{cid}"'
                f' aria-label="{e(key)} for {e(name)}"{checked}></label>'
            )
        fields += "</div>"
    fields += (
        "<p>Watch saves incoming text. OCR reads text in eligible images on this server. Select both boxes for photos. Confirm OCR again whenever you change sources.</p>"
        '<label>Days of history, 0 for all available<input type="number" min="0" max="100000" value="7" name="days" required></label>'
        "<small>Start with 7 days to check free usage. Older captures remain on disk.</small>"
        '<p><a href="https://telegram.org/tos/content-licensing" target="_blank" rel="noreferrer">Telegram restricts AI and machine learning use.</a></p>'
        '<label><input type="checkbox" name="permit" value="yes"> I have permission for the selected OCR, including any required exception and ongoing participant consent.</label>'
        '<label><input type="checkbox" name="confirm" value="yes" required> Store selected messages and reports on my private volume and run in the background.</label>'
    )
    if bot or os.getenv("MINI_LIVE_ONLY") == "1":
        fields = (
            fields[: fields.index("<label>Days of history")]
            + '<input type="hidden" name="days" value="0"><p>Monitoring captures eligible new messages only. It does not automatically import older posts.</p>'
            + fields[fields.index('<p><a href="https://telegram.org') :]
        )
    return (
        "<h1>Choose your chats</h1><article>"
        + form(csrf, "start", "Start monitoring", fields)
        + "<br>"
        + form(csrf, "back", "Cancel", subtle=True)
        + "</article>"
    )


def history(csrf, picker):
    page = f'<input type="hidden" name="page" value="{e(picker.token)}">'
    body = "<h1>Import history</h1>"
    if picker.channel is None:
        body += "<p>Choose a watched channel to review up to 20 posts. Only the posts you check and save enter your monthly reports.</p>"
        for cid, name in picker.names.items():
            fields = page + f'<input type="hidden" name="channel" value="{cid}">'
            fields += '<label>Through date · Eastern time<input type="date" name="through"></label><p><small>Leave blank for the latest posts.</small></p>'
            body += (
                f'<article><h2 dir="auto">{e(name)}</h2>'
                + form(csrf, "preview", "Review posts", fields)
                + "</article>"
            )
    else:
        body += f'<article><h2 dir="auto">{e(picker.names[picker.channel])}</h2>'
        if picker.items:
            fields = (
                page
                + "<p>Choose posts to save. Times are Eastern. Previously saved posts are skipped.</p>"
            )
            photos = False
            for mid, (stamp, edit, media, caption, _, _) in picker.items.items():
                photos |= media in ("Image", "Photo")
                date = stamp.astimezone(EASTERN).strftime("%b %d, %Y · %I:%M %p %Z")
                edit_label = " · edited" if edit else ""
                preview = caption[:360] + ("…" if len(caption) > 360 else "")
                link = f"https://t.me/c/{-picker.channel - 10**12}/{mid}"
                fields += (
                    f'<div class="post"><label><input type="checkbox" name="post" value="{mid}"> '
                    f"<b>{e(media)}</b>{edit_label}<br><small>{e(date)}</small>"
                    f'<span dir="auto">{e(preview)}</span></label>'
                    f'<a href="{link}" rel="noreferrer" target="_blank">View original #{mid}</a></div>'
                )
            if photos and picker.photo_option:
                fields += '<label><input type="checkbox" name="photo_permission" value="yes"> Read selected photos on this server. I have the required permission and consent for OCR on these posts.</label>'
            if photos:
                fields += "<p><small>With OCR off, photos keep their captions and links only. Image files are never archived.</small></p>"
            body += form(csrf, "save_history", "Import selected", fields)
        else:
            body += "<p>No more eligible posts on this page.</p>"
        body += '</article><div class="row">'
        if picker.before:
            body += form(csrf, "older", "Older posts", page, True)
        body += (
            form(csrf, "history", "Change channel or date", subtle=True) + "</div><br>"
        )
    return body + form(csrf, "back", "Dashboard", subtle=True)


def reports(root):
    path = Path(root) / "Review"
    out = []
    for f in sorted(path.glob("????-??.csv"), reverse=True):
        if re.fullmatch(r"\d{4}-\d{2}", f.stem):
            out.append(
                f'<p class="row"><b>{e(f.stem)}</b> <a href="/daily/{f.name}">Daily summary</a>'
                f' <a href="/posts/{f.name}">Messages &amp; OCR</a></p>'
            )
    return "".join(out) or "<p>Monthly files appear after the first capture.</p>"


def dashboard(csrf, status, root, running, free, configured, bot=False):
    counts = status.get("archive", {})
    waiting = counts.get("queued", 0) + counts.get("retry", 0)
    state = status.get("state", "Ready to select chats")
    body = f"<h1>{e(state.capitalize())}</h1>"
    if status.get("detail"):
        body += f"<aside>{e(status['detail'])}</aside>"
    if configured:
        body += f"""<article><div class="grid">
          <div><small>Messages</small><b>{sum(counts.values()):,}</b></div>
          <div><small>Photos read</small><b>{counts.get("read", 0):,}</b></div>
          <div><small>In queue</small><b>{waiting:,}</b></div></div>
          <p>{status.get("available", 0)} / {status.get("selected", 0)} sources known · {free} MiB free</p>
          <small>Last update {e(status.get("at", "pending"))} UTC</small>"""
        if "imported" in status:
            body += f"<p>{sum(counts.values()) - status['imported']:,} live · {status['imported']:,} imported</p>"
        if status.get("issues"):
            body += "<aside>Some sources need attention. Check their availability in Telegram.</aside>"
        body += "</article>"
    body += '<article><div class="row">' + form(csrf, "choose", "Choose chats")
    if configured:
        body += form(
            csrf,
            "pause" if running else "resume",
            "Pause" if running else "Resume",
            subtle=True,
        )
    body += '<a href="/">Refresh</a></div></article>'
    if configured and not bot and os.getenv("MINI_LIVE_ONLY") == "1":
        body += "<article><h2>Earlier posts</h2><p>Review individual channel posts and save them to Excel reports without changing your monitoring settings.</p>"
        body += form(csrf, "history", "Import history") + "</article>"
    body += "<article><h2>Excel reports</h2>" + reports(root)
    body += "<small>Open a CSV in Excel. Review odds and results against the original posts.</small></article>"
    if bot:
        return (
            body
            + "<p>Telegram Bot API · Send a message to your bot or add it to a chat you manage. After the first post, select Choose chats. To revoke the token use BotFather.</p>"
        )
    if os.getenv("MINI_LIVE_ONLY") == "1":
        body += "<aside>After the connection is confirmed, turn off Web address in FadeHost Settings and restart the app. This lets the worker run without a browser. Enable it again temporarily to download reports.</aside>"
    body += "<details><summary>Account controls</summary><article>"
    body += form(
        csrf,
        "logout",
        "Revoke Telegram session",
        '<label><input type="checkbox" required name="confirm" value="yes"> Stop monitoring and sign out of Telegram. Existing files will remain.</label>',
        True,
    )
    return body + "</article></details><br>"
