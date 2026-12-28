# Continuous private watch

Watch connects your own Telegram account to a background process on your Mac. It collects incoming messages from chats you choose and can read text in screenshots. Everything needed for capture runs on the computer. No ConnectChats account, public server, bot or OpenAI API key is needed.

## Connect once

1. Install [Python 3.11 or newer for macOS](https://www.python.org/downloads/macos/). Download the branch that contains **Watch.command**, unzip it and open the resulting folder. A download of the default branch might not include the watcher yet.
2. Double-click **Watch.command**. If Finder does not start it, use Terminal. Type `cd ` with a trailing space, drag the unzipped folder onto the window, press Return, then run `bash Watch.command`. The launcher installs private dependencies under your home folder. It never needs administrator privileges.
3. If this computer already has a working Mini Terminal private sign-in, Watch reuses it. Otherwise use [Telegram API development tools](https://my.telegram.org/apps) to get your own numeric API ID and API hash. Enter them in the local terminal. On your phone go to **Telegram → Settings → Devices → Link Desktop Device** and scan the QR in the terminal. Type any two-step password only in that terminal. Accept the Keychain prompt for this application. **Never paste the QR, API hash, session, verification code or password into a chat, repository or issue.**
4. Select chat numbers separated by commas or type **ALL** to select every chat displayed, including personal chats. The list is fixed until you change it. Then select where you have permission to perform local text recognition. The second list is numbered again. Enter `none` for text and captions only. To authorize OCR in the entire second list, enter `ALLOW`. To authorize fewer sources, enter the numbers from that list and confirm. Keep personal conversations outside the selection unless you intend to process them.
5. Choose how many days to import. The default **0** includes all accessible history. A positive number sets the earliest date once. The local OCR test runs before activation if enabled. Type **START** to install the per-user login agent. This is the only step that enables background operation.

[Telegram's API terms](https://core.telegram.org/api/terms) and [content terms](https://telegram.org/tos/content-licensing) restrict AI and machine-learning use. Local OCR uses trained recognition models. Only enable it for the specific content and chats where use is authorized, with any applicable exception and ongoing consent. Selecting ALLOW records your choice and cannot grant rights. Stop or change the selection if permission changes.

## Confirm it works

Open **Watch.command** again for status. A healthy watcher reports **connected**, the number of accessible chats and the latest completed scan. Check the selected count against the available count and read any per-chat issues. The history count measures message scanning. A separate image queue can take longer. A stale timestamp may indicate sleep, a rate limit or a stalled service.

For a full test, ask someone in an authorized chat to send a screenshot of a harmless phrase and some numbers. Your own outgoing messages are skipped. Confirm the row appears in **Open private CSV folder** and compare the photo text against the original. The local test option verifies the OCR engine without needing a Telegram message.

The watcher runs while your Mac is awake, online and signed in. You can close Terminal after the background connection starts. It starts again at login. It uses live updates plus recurring scans, persists its progress and respects Telegram wait requests. If the Mac sleeps, it catches up on history that Telegram still makes available. It cannot collect messages deleted during an outage or guarantee every edit. An always-on machine is needed for uninterrupted collection.

## Review the results

Open **Watch.command** and choose **3** to open the **Review** folder. Open a monthly UTF-8 CSV in Excel. These are regenerated snapshots. Save edits to your own copy and reopen the original for new data. Captures are also stored in a local SQLite database. There is no fixed overall message or photo count. Your free disk space, Telegram availability and processing speed matter.

- Start in **Review/Daily** for a daily digest by chat in Eastern time. It counts current posts, potential pick posts, apparent recaps and image status. It shows excerpts from the three latest nonempty posts in each category, with the post times and message IDs. These are rule-based summaries. A post may contain several tickets. Open the parent folder for all messages, revisions and full recognized text.
- Filter `state` to `current` and check `review`. The watcher flags potential picks, apparent recaps, queued images and other posts. It preserves captions and image text separately. A free-form post can describe a parlay, several picks, an advertisement or a claimed result. **No candidate receives a win, loss or profit automatically.**
- Check the posted Eastern time, first-seen UTC time and edit time. Historical first-seen times can be much later than publication. A visible edit may predate initial capture. An observed edit creates a revision if the text or media changes. Explicit chat-scoped deletion events clear the local message text and leave a removal marker. Unscoped deletion notices cannot reliably identify a chat. Older exported copies do not change.
- Use `sender` where Telegram provides it. An anonymous or signed channel post may only identify the channel or signature. Identify messages by the pair `chat_id` and `message_id`. Album IDs connect separate posts in an album. The source link opens an eligible channel or supergroup post for members. For long numeric IDs use **Data → From Text/CSV** and import ID fields as text to avoid rounding. Formula-like text gets a protective apostrophe.
- Old exports from a relay can use different message IDs. Match them manually by channel, timestamp and original evidence. The watcher leaves existing performance workbooks untouched.
- Full-size Telegram photos and JPEG, PNG or static WebP image attachments are decoded locally, up to 16 MiB and 24 megapixels each. Apple Vision performs English OCR on macOS. Tesseract with English data is the Linux engine and Mac fallback. Original image bytes are discarded after processing. No image descriptions, video analysis or hidden selections behind links are inferred.
- Check `image_status`. An empty value means no eligible image. `read` means text was recognized, not that the odds are correct. Verify plus and minus signs, decimals, player names and parlay grouping against Telegram. Review `no text`, `invalid image`, `oversize`, `unsupported` or `failed` in the original chat. Transient image failures retry with a delay up to three times. The launcher can requeue failures.

## Privacy and controls

The sign-in is a full Telegram user session stored in the OS credential store. Watch provides no functions to send, bet, react, mark read or delete posts on Telegram. Protected content, temporary media, spoiler images, outgoing posts, Saved Messages, service actions and Telegram login messages are skipped. Secret chats are not accessible through this client.

- Local files live under `~/Library/Application Support/Mini Terminal/`. The launcher copies its client to the `client` subfolder so the job can start after Downloads moves. The per-account directory contains `watch.sqlite3` and monthly reports. Local files are private to your OS user by default and are **not individually encrypted**. Protect the Mac, disk and backups.
- Use **Disable background watching** to unload the job and remove `~/Library/LaunchAgents/local.miniterminal.telegram-watch.plist`. Selecting a new watch list stops the previous agent before setup. Previously saved files remain. Reducing the history window pauses older pending photos and limits the private review tool. Local files still include earlier captures. Rerun setup to add or drop chats. For a code update, open the new launcher and choose **Start with saved selection**.
- To revoke login, stop Watch and use **Inbox.command → 6** or terminate Mini Terminal in **Telegram → Settings → Devices**. Revocation also affects other Mini Terminal tools sharing this session. To remove local history, stop Watch, quit the other tools, and delete the appropriate per-account folder, including its database side files and exported copies.
- ChatGPT access is optional. Follow [the private tunnel instructions](DIRECT.md) only for sources that may be shared. Enable each chat separately in the private MCP selection. The `read_pick_queue` tool requires all three permissions for that chat, namely local monitoring, OCR and MCP access. It rechecks Telegram visibility. It does not automatically send data to ChatGPT. The live MCP server and Watch must use the same OS account on the same computer.
- Do not run a personal session in a public web app. Never commit local configuration, databases, reports or credentials.

## Terminal and development

From the downloaded folder on macOS, run `bash Watch.command status`, `bash Watch.command test` or `bash Watch.command stop`. For diagnosis, stop the login agent before starting `bash Watch.command run` in a foreground terminal. Use Control-C to stop. If Keychain is locked at login, unlock it and start with the saved selection.

For a manual foreground install on macOS or Linux, provide a supported unlocked system credential store and Python 3.11+. On Linux install Tesseract with English data. Use a private virtual environment and run these commands from the project root.

```sh
python3 -m venv .venv-watch
.venv-watch/bin/python -m pip install -r requirements-watch.txt
.venv-watch/bin/python watch.py test
.venv-watch/bin/python watch.py setup
```

For repeat runs use `watch.py run`. Run `python -m unittest discover -s tests -v` inside the environment. The tests use synthetic messages, a simulated outage and generated screenshots. They do not authenticate to Telegram or register a login item.
