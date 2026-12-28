"""Local sign-in. This module must never be imported by the public web service."""

import getpass
import json
import os
import re
import sys
import unicodedata
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, field

import keyring
import qrcode
from telethon import TelegramClient, errors
from telethon.sessions import StringSession

from inbox import SECURITY_CHAT, SetupError, dialogs

SERVICE = "mini-terminal.direct"
ACCOUNT = "private-inbox"


@dataclass(repr=False)
class Login:
    api_id: int
    api_hash: str
    session: str
    user_id: int
    shared: list[int] = field(default_factory=list)


def vault():
    if os.getenv("MINI_CLOUD") == "1":
        from cloud_vault import CloudVault

        return CloudVault()
    # Reject plaintext, fallback and plugin backends. Do not write a session file.
    if sys.platform == "darwin":
        from keyring.backends.macOS import Keyring

        return Keyring()
    backend = keyring.get_keyring()
    if type(backend).__module__ not in {
        "keyring.backends.macOS",
        "keyring.backends.Windows",
        "keyring.backends.SecretService",
    }:
        raise SetupError(
            "Use a desktop with an unlocked macOS Keychain, Windows Credential Manager or Secret Service."
        )
    return backend


def load():
    data = vault().get_password(SERVICE, ACCOUNT)
    if not data:
        raise SetupError("No local session. Run python direct.py login first.")
    return Login(**json.loads(data))


def save(login):
    vault().set_password(SERVICE, ACCOUNT, json.dumps(asdict(login), separators=(",", ":")))


def clear():
    store = vault()
    if store.get_password(SERVICE, ACCOUNT):
        store.delete_password(SERVICE, ACCOUNT)


def clean(s):
    """Never interpret escape sequences or direction overrides from chat names."""
    return "".join(c if not unicodedata.category(c).startswith("C") else " " for c in s)[:96]


def make_client(api_id, api_hash, session="", *, updates=False):
    return TelegramClient(
        StringSession(session),
        api_id,
        api_hash,
        device_model="Mini Terminal",
        app_version="1.0",
        receive_updates=updates or not bool(session),
        flood_sleep_threshold=15,
        request_retries=2,
        connection_retries=2,
    )


@asynccontextmanager
async def connected(login, *, updates=False):
    client = make_client(login.api_id, login.api_hash, login.session, updates=updates)
    try:
        await client.connect()
        user = await client.get_me()
        if not user or user.bot or user.id != login.user_id:
            raise SetupError("Authorization changed. Run logout, then login.")
        yield client
    finally:
        await client.disconnect()


async def authorize(client):
    print("On your phone open Telegram → Settings → Devices → Link Desktop Device.")
    print("Scan the QR code here. Keep this screen private.")
    for _ in range(6):
        token = await client.qr_login()
        code = qrcode.QRCode(border=2)
        code.add_data(token.url)
        code.make(fit=True)
        code.print_ascii(invert=True)
        try:
            await token.wait()
            return
        except TimeoutError:
            print("Refreshing the QR code…")
        except errors.SessionPasswordNeededError:
            await client.sign_in(
                password=getpass.getpass("Telegram two-step verification password (hidden) > ")
            )
            return
    raise SetupError("The QR code expired. Run login again.")


async def sign_in():
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise SetupError("Use a local, interactive terminal for sign-in.")
    if vault().get_password(SERVICE, ACCOUNT):
        raise SetupError(
            "A session is already saved. Check it with status, or sign out before switching."
        )
    print(
        "Mini Terminal uses Telegram’s API. Get your own app ID and hash at https://my.telegram.org/apps"
    )
    api_id = os.getenv("TELEGRAM_API_ID") or input("API ID > ").strip()
    api_hash = os.getenv("TELEGRAM_API_HASH") or getpass.getpass("API hash (hidden) > ").strip()
    if (
        not re.fullmatch("[0-9]{1,10}", api_id)
        or not 0 < int(api_id) < 2**31
        or not re.fullmatch("[a-fA-F0-9]{32}", api_hash)
    ):
        raise SetupError(
            "Check the numeric API ID and 32-character API hash at my.telegram.org/apps."
        )
    client = make_client(int(api_id), api_hash)
    try:
        await client.connect()
        await authorize(client)
        user = await client.get_me()
        if not user or user.bot:
            raise SetupError("Sign in with a personal Telegram account.")
        login = Login(int(api_id), api_hash, client.session.save(), user.id)
        try:
            save(login)
        except Exception:  # noqa: BLE001 - revoke an unsaved session on any backend failure.
            await client.log_out()
            raise SetupError(
                "Could not save the session in the OS credential store. Check that it is unlocked."
            ) from None
        print("Signed in. ChatGPT access starts with zero chats.")
        return login
    finally:
        await client.disconnect()


def select_rows(options, raw):
    if not raw.strip():
        return None
    if raw.strip().lower() == "none":
        return []
    if not re.fullmatch(r"\s*\d+(\s*,\s*\d+)*\s*", raw):
        raise SetupError("Enter numbers separated by commas or none.")
    indexes = list(dict.fromkeys(int(i) for i in raw.split(",")))
    if not all(1 <= i <= len(options) for i in indexes):
        raise SetupError("A selection is out of range. No permissions changed.")
    return [options[i - 1].id for i in indexes]


async def choose(login, client):
    options = [d async for d in dialogs(client, login.user_id) if d.id != SECURITY_CHAT]
    print("Only selected chats can be read over MCP. Local Excel export has separate access.")
    for i, d in enumerate(options, 1):
        status = "*" if d.id in login.shared else " "
        print(f"{i:>4}{status}  {clean(d.name or 'Unnamed')}  [{d.id}]")
    raw = input(
        "Replace the selection with numbers like 1,3,5. Enter keeps it. Type none to clear > "
    )
    selection = select_rows(options, raw)
    if selection is not None:
        login.shared = selection
        save(login)
    print(f"{len(login.shared)} chats enabled for MCP.")


async def logout(login):
    client = make_client(login.api_id, login.api_hash, login.session)
    try:
        await client.connect()
        if await client.is_user_authorized() and not await client.log_out():
            raise SetupError(
                "Sign-out failed. Revoke Mini Terminal in Telegram → Settings → Devices."
            )
    finally:
        await client.disconnect()
    clear()
    print("Signed out and removed the local session. Previously exported workbooks remain on disk.")
