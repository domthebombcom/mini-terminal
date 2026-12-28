"""Mini Terminal private commands. No secrets in arguments, URLs or repository files."""

import argparse
import asyncio
import getpass
import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from inbox import SetupError, dialogs, failure
from inbox_auth import choose, connected, load, logout, sign_in
from inbox_export import export

PROFILE = "mini-terminal-inbox"
MENU = {
    "login": "Connect this computer with a Telegram QR code",
    "status": "Check the live Telegram connection",
    "export": "Export received messages from all accessible chats to Excel",
    "choose": "Choose which chats the private MCP tools may read",
    "tunnel": "Connect to ChatGPT through a personal OpenAI tunnel",
    "logout": "Revoke this computer’s Mini Terminal session",
}


def tunnel(login):
    if not login.shared:
        raise SetupError("Choose at least one chat before starting the tunnel.")
    binary = shutil.which("tunnel-client")
    if not binary:
        raise SetupError(
            "Install OpenAI tunnel-client on PATH from https://platform.openai.com/settings/organization/tunnels"
        )
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise SetupError("Start the tunnel from an interactive terminal.")
    print(
        "Only use a personal tunnel with no other users. Every caller can read the selected chats."
    )
    answer = input(
        "Type new to initialize a personal tunnel profile, or run for the existing profile > "
    ).strip()
    if answer not in {"new", "run"}:
        raise SetupError("Cancelled.")
    if answer == "new":
        tunnel_id = input("Personal tunnel ID from OpenAI Platform > ").strip()
        if not re.fullmatch(r"tunnel_[A-Za-z0-9_-]+", tunnel_id):
            raise SetupError("Check the tunnel ID in Platform settings.")
        command = shlex.join(
            [sys.executable, str(Path(__file__).with_name("inbox_mcp.py").resolve())]
        )
        subprocess.run(
            [
                binary,
                "init",
                "--sample",
                "sample_mcp_stdio_local",
                "--profile",
                PROFILE,
                "--tunnel-id",
                tunnel_id,
                "--mcp-command",
                command,
            ],
            check=True,
        )
    secret = getpass.getpass(
        "Restricted OpenAI runtime key with Tunnels Read and Use (hidden) > "
    ).strip()
    if not secret or secret.startswith("sk-admin"):
        raise SetupError("Use a restricted runtime key.")
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("TELEGRAM_", "OPENAI_", "CONTROL_PLANE_", "MCP_"))
    }
    env["CONTROL_PLANE_API_KEY"] = secret
    subprocess.run([binary, "doctor", "--profile", PROFILE, "--explain"], env=env, check=True)
    print(
        "Keep this window open. Once polling is healthy, add this tunnel at https://chatgpt.com/plugins"
    )
    subprocess.run([binary, "run", "--profile", PROFILE], env=env, check=True)


async def run(command):
    if command == "login":
        await sign_in()
        return 0
    account = load()
    if command == "logout":
        if sys.platform == "darwin":
            from watch import PLIST, stop
            if PLIST.exists():
                stop()
        await logout(account)
        return 0
    if command == "tunnel":
        tunnel(account)
        return 0
    async with connected(account) as client:
        if command == "choose":
            await choose(account, client)
        elif command == "status":
            options = [d async for d in dialogs(client, account.user_id)]
            enabled = sum(d.id in account.shared for d in options)
            print(
                f"Telegram connected. {len(options)} chats, including {sum(bool(d.archived) for d in options)} archived."
            )
            print(f"{enabled} available to the private MCP tools.")
        elif command == "export":
            print(
                "This can take time. Leave the window open. Excel includes captions and media types."
            )
            path, count, failed = await export(client, account.user_id)
            print(f"Saved {count:,} received messages to {path}")
            if failed:
                print(f"{failed} incomplete chats. See the Chats tab for details.")
                return 2
    return 0


def main():
    os.umask(0o077)
    logging.getLogger("telethon").setLevel(logging.CRITICAL)
    parser = argparse.ArgumentParser(
        description="Personal Mini Terminal client using the Telegram API"
    )
    parser.add_argument("command", nargs="?", choices=MENU)
    args = parser.parse_args()
    while True:
        command = args.command
        if not command:
            print(
                "\nMini Terminal uses the Telegram API. Your session stays in your OS credential store."
            )
            for n, caption in enumerate(MENU.values(), 1):
                print(f"  {n}. {caption}")
            choice = input("Select a number, or press Enter to quit > ").strip()
            if not choice:
                return 0
            if choice not in map(str, range(1, len(MENU) + 1)):
                continue
            command = list(MENU)[int(choice) - 1]
        try:
            result = asyncio.run(run(command))
        except Exception as exc:  # noqa: BLE001 - redact all third-party errors at the user boundary.
            print(failure(exc), file=sys.stderr)
            result = 1
        if args.command:
            return result


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyboardInterrupt, EOFError):
        sys.exit(130)
