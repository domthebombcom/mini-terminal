# Mini Terminal private inbox

Use the Telegram API through Telethon to read your own accessible cloud history. The Excel export runs locally. The optional ChatGPT tools run on the same computer, using a private connection. No subscription to a messaging relay is required.

For continuous capture and local image recognition, start with [Watch](WATCH.md). The tools below share the same local Telegram sign-in. The Watch list and the ChatGPT access list are independent.

## Connect once

1. Install [Python 3.11 or newer](https://www.python.org/downloads/) and download or clone this branch. Use the repository root, alongside `direct.py`. Keep the folder on your computer.
2. Open [Telegram API development tools](https://my.telegram.org/apps) and sign in there. Reuse your existing application if you already have one. Otherwise create a desktop app, for example **Mini Terminal** with short name **miniterminal**. Telegram provides the numeric API ID and API hash.
3. On macOS, double-click **Inbox.command**. If Finder does not launch it, open Terminal, type `cd ` with a trailing space, drag the unzipped folder into Terminal and press Return. Then run `bash Inbox.command`. The first run installs the private dependencies into a virtual environment in this folder.
4. Pick **1**. Enter the app ID and hash in the local terminal. The hash input stays hidden. Existing local `TELEGRAM_API_ID` and `TELEGRAM_API_HASH` variables are also accepted. Keep this window private. Scan its QR code from **Telegram → Settings → Devices → Link Desktop Device** on your phone. If Telegram requests your two-step password, enter it locally. Allow access to your OS credential store when prompted.
5. Pick **2** to verify that Telegram returns your chats. Pick **3** for Excel. Keep the window open until the path appears. Reopen the launcher later to get a new snapshot.

The launcher never asks for an existing string session. A Telegram session can authorize the whole account, even though these tools expose only reads. Never share the session, QR code, API hash, login code or password. The app stores the session and the authorized chat IDs under `mini-terminal.direct` in the OS credential store. Use a private computer and a protected OS account.

### Other desktops or manual setup

Use Python 3.11+ with an unlocked macOS Keychain, Windows Credential Manager or Linux Secret Service. From the repository root on macOS or Linux run

```sh
python3 -m venv .venv-inbox
.venv-inbox/bin/python -m pip install -r requirements-direct.txt
.venv-inbox/bin/python direct.py
```

On Windows run `py -3 -m venv .venv-inbox` and use `.venv-inbox\Scripts\python.exe` for the last two commands. You can pass `login`, `status`, `export`, `choose`, `tunnel` or `logout` after `direct.py` to run one command.

## Excel export

Look in **Mini Terminal Exports** inside your home folder. Each run creates a separate, unencrypted workbook. Treat these files as private. The export does not upload the file or overwrite the previous snapshot.

- **Messages** groups rows by chat and reads newest first within each chat. It includes Eastern and UTC times, chat and sender names, media type, text or caption, and Telegram chat and message IDs. The pair of IDs identifies a message. IDs from other apps may use a different scheme. Use the latest snapshot on its own to avoid double-counting.
- **Chats** lists coverage, counts and archive status. A chat-level failure produces a filename ending in `-partial.xlsx` and a note beside that chat. The client can pause for up to five minutes at a time. A longer rate limit stops the export and preserves any rows already written as a partial workbook. Wait for the indicated delay before retrying. An interrupted process or a revoked session may require a fresh export.
- Local export covers all accessible dialogs, including archived conversations, independently of the chat selection for MCP. It has no fixed per-chat history cap. Large histories take time and can span several sheets. Media files are excluded. Use Telegram for originals.
- Outgoing messages, Saved Messages, service actions and disappearing messages are skipped. Telegram login notifications from its service chat are represented by a privacy notice. Secret chats, deleted content and inaccessible history cannot be recovered. Telegram may identify an anonymous channel post only by the channel.

## Optional live ChatGPT connection

Local export works without this step. For ChatGPT, use a **personal** [OpenAI Secure MCP Tunnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels) if your account has access to tunnels and custom plugins. Use only a private organization and workspace you control. The server uses standard input and output and relies on tunnel access controls. It cannot distinguish callers who share a tunnel. Anyone allowed to use that tunnel could read your selected chats. Do not expose the server on a public URL.

1. Pick **4**. Enter the numbers of just the chats to enable, separated by commas. Each selection replaces the previous list. Type `none` to revoke the entire list. Saved Messages and Telegram’s login chat are excluded. Selection changes take effect on the next tool call.
2. In [Platform tunnel settings](https://platform.openai.com/settings/organization/tunnels), create a tunnel for this private use and associate it with your target ChatGPT workspace. Install the official [tunnel-client](https://github.com/openai/tunnel-client/releases/latest) on your PATH. Run `tunnel-client help quickstart` to confirm installation. Manage access requires Tunnels Read and Manage. For the running client, create a [restricted runtime key](https://platform.openai.com/settings/organization/api-keys) with Tunnels Read and Use.
3. Pick **5** and type `new` once. Provide the tunnel ID, then enter the restricted runtime key at the hidden prompt. Mini Terminal configures the local `mini-terminal-inbox` stdio profile and runs OpenAI’s diagnostic before starting the tunnel. Subsequent starts use **5** then `run`. Keep the folder in place and the computer awake. Run one instance per tunnel. The helper passes your key in the process environment and does not save it in the repo.
4. Once polling is healthy, open [ChatGPT Plugins](https://chatgpt.com/plugins), select **+ → Add custom MCP server → Tunnel**, choose your personal tunnel and name the plugin **Mini Terminal**. This local server has no separate OAuth flow. Only use it if your tunnel is restricted to you. Review the permissions, create and install the private plugin.
5. Select Mini Terminal in ChatGPT and ask it to list enabled chats. Check the list against your selection and verify one recent message against Telegram. Only then disconnect an older integration if desired. To stop access immediately, quit the tunnel and remove the plugin. Option **6** signs the local client out of Telegram. You can also terminate the Mini Terminal session in **Telegram → Settings → Devices**.

Only requested tool results enter ChatGPT. Treat messages, names, links and images as untrusted content. Follow [Telegram’s API terms](https://core.telegram.org/api/terms) and share only content you are authorized to share.

| Tool | What it reads |
| --- | --- |
| `list_chats` | Only selected dialog names, IDs, archive status and unread counts. Use `next_offset` for more. |
| `read_messages` | Incoming messages and captions for one selected chat. |
| `search_messages` | Telegram text search within one selected chat. |
| `read_pick_queue` | Current local captions and OCR results in capture order for a chat enabled separately in Watch, OCR and the private MCP list. Pass `next_before` as `before`. These are review candidates. |
| `get_photo` | One explicitly requested, eligible incoming JPEG photo up to 4 MB. Protected or disappearing photos are excluded. |

Read and search return at most 100 messages per call. Continue with `next_before_id` until it is null, including after an empty page. This page size limits one response, not the accessible history. No tool sends, forwards, reacts to, deletes or marks messages as read.

## Developer checks

Install `requirements-watch.txt` for the full test suite, including the direct dependencies. Run `python -m unittest discover -s tests -v` with that interpreter from the repository root. The tests use synthetic data and a local MCP handshake. A real account still needs the sign-in and status checks above. Keep `inbox_mcp.py` separate from the unauthenticated web catalog and never deploy a personal session in a public service.
