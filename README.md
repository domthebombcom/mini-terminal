# Mini Terminal · Personal live watch

This branch runs a personal Telegram reader in a single FadeHost **Free** app. You can set it up on a phone. It runs without a Mac, a Telegram bot, channel administrator access, ConnectChats or a paid AI service. Only authorize your own account. Reports are for personal review.

## Before connecting

- The [free plan](https://fadehost.com/docs/app-hosting/) provides one app, 256 MB memory and 3 GB of persistent storage under `/data`. The daily traffic allowance is 1 GB in and out combined. Traffic over the limit pauses the app until midnight UTC. Keep your owner account active, watch the usage panel and keep private backups. There is no guaranteed uptime. Stop if the provider requests a card or a paid subscription.
- [FadeHost allows personal Telegram sessions](https://fadehost.com/telegram-bot-hosting/telethon-and-pyrogram-bots/) and prohibits group and channel scraping. This branch listens for new events delivered to your Telegram client. There is no bulk history crawl, member harvesting, sending, betting, reacting or auto-forwarding. Messages missed during downtime or before startup may be missing.
- **Trust decision.** Signing in gives this server a full Telegram session. Limiting the watch list limits saved content, not the underlying authorization. The session file is encrypted using a key derived from your private dashboard password, but the server has access to that password at runtime. Message text, chat names and reports are saved in readable files on its persistent disk. Use only an account and service you trust. Never give anyone your keys, login code, password, device QR or session file. Use multifactor authentication for your hosting account. No messages are sent to ChatGPT.
- [Telegram's API terms](https://core.telegram.org/api/terms) and [content terms](https://telegram.org/tos/content-licensing) restrict AI and machine learning use. Only enable OCR where authorized, including any applicable exception and continuing consent specific to that content. If unsure, leave OCR off. Respect content restrictions and remove sources when access changes.

## Set up once

1. Open [FadeHost](https://fadehost.com/), sign in and verify your account. In the panel select **Apps → Host an app → Web app or API → Your own repository**. A web address is needed temporarily for private setup. There is no BotFather token.
2. Choose **Free**. Use the settings below. Select the correct branch before adding credentials. Do not use a default-branch deployment of the old catalog.
3. In **Environment variables**, set the private values from the second table. Get your own API credentials from [Telegram API development tools](https://my.telegram.org/apps). Use a password manager to create a random 40-character dashboard key. Save a copy privately. A changed key cannot open the existing session.
4. Deploy. Keep web access enabled temporarily. Turn off automatic deployment from GitHub after setup or pin the reviewed deployment if available. Open only your assigned HTTPS address under `fadehost.app`. Unlock with the dashboard key. If it does not show **Private watch**, stop and verify the branch and deployment. 
5. Under **Sign in by phone**, enter your Telegram number including the plus sign and country code. Tap **Send login code** once. Follow the delivery instructions and return to the same tab to enter the code and, if prompted, your Telegram two-step password. Keep both private. The dashboard holds the entered number in memory during sign-in without adding it to settings or the saved session record. Signing in gives this server a full Telegram session. If needed, expand **Use a QR code instead** on another private screen and scan in **Telegram → Settings → Devices → Link Desktop Device**.
6. Select **Choose chats**, then **Watch** for each authorized source. Select **OCR** alongside Watch to read eligible screenshots. Confirm the permissions and start monitoring. The app tests the English OCR engine before activating it. Refresh after a minute. Check that the status is **Connected** and the expected chats were found.
7. **For background operation, disable Web address in the app's Settings and restart the app.** FadeHost can put free web apps to sleep. Workers without an address stay running. Check the app console for **Background mode. No web listener.** followed by **Personal reader connected**. Closing the dashboard alone does not disable the web address. If it still announces dashboard mode, check the web address switch and restart. Do not add a keep-alive service.
8. Test with a new, permitted incoming screenshot in a selected chat. An outgoing test from your own account is skipped. Check the report and compare numbers with the original.

| Deployment field | Value |
| --- | --- |
| Repository | `https://github.com/domthebombcom/mini-terminal` |
| Git branch | `telegram-cloud` |
| Language | Python 3.13 |
| Start command | `python main.py` |
| Build command | Leave empty for automatic requirements installation |
| Plan | Free, one instance |

| Private variable | Value |
| --- | --- |
| `WATCH_ADMIN_KEY` | New random password of at least 32 printable ASCII characters. Use 40 or more. |
| `TELEGRAM_API_ID` | Your numeric app ID |
| `TELEGRAM_API_HASH` | Your private Telegram API hash |
| `WATCH_PHONE` | Leave unset to enter your number on the dashboard or use QR. Setting a number here restricts sign-in to that number. |

The host supplies `APP_URL` while web access is enabled. Do not set it manually. The host also supplies `PORT`. Do not commit a configuration file with credentials.

## Troubleshooting sign-in

The dashboard can start while Telegram settings need correction. Unlock it first to see any setup warning. A running web app alone does not indicate a Telegram connection. The background worker still requires configuration.

If the saved hash looks unusual, compare it privately with the entire **App api_hash** at [Telegram API development tools](https://my.telegram.org/apps). Use the ID from that same application. The reader trims outer whitespace and never guesses missing characters. Only confirm the warning if the two values match their originals. Confirmation allows a sign-in request to Telegram. Linking the account still requires Telegram authorization. If Telegram rejects the credentials, fix them in FadeHost under **Settings → Environment variables** and save. Do not send your credentials in chat.

## Review earlier posts on your phone

1. Unlock the personal dashboard and choose **Import history**. Only currently watched, eligible broadcast channels appear. Choose a channel and optionally set **Through date** to the last day you want to see in Eastern time.
2. Tap **Review posts**. The app requests one page of up to 20 posts for you to read. Tap **View original** to check a photo or full text in Telegram. No posts are preselected. Previews are temporary and leave the app's memory on return to the dashboard, lock or expiry.
3. Check the posts you want to keep, then tap **Import selected** before changing pages. Photo OCR requires a channel already enabled for OCR and a separate permission checkbox for these posts. Otherwise only captions, metadata and links are saved. Image files are never archived. The OCR queue runs while monitoring is active.
4. Use **Older posts** for another page or **Change channel or date** for a different starting point. Select **Dashboard** to see live and imported counts and download monthly reports. The detailed CSV labels earlier selections as `manual history` in the `capture` column. Post dates remain the original publication dates. A later edit is not evidence of what the post said at publication.

This screen never runs in the background. It uses your existing Telegram session, with no forwarding or separate sign-in. Protected, disappearing, outgoing and unavailable posts are excluded. Saving rechecks access and skips changed or previously archived posts, including observed deletions. Manual imports leave the watch list, live start time and pause setting alone. Capture is limited to the history Telegram lets you view.

## View reports, change chats or stop

Temporarily enable Web address, restart the app and use the assigned HTTPS dashboard. Sessions lock after 20 minutes. Select **Daily summary** or **Messages & OCR** for monthly, Excel-compatible CSVs. **Pause** stops collection. **Choose chats** replaces the selection and requires you to reconfirm OCR. Old files remain private to the hosting account. When done, disable the web address and restart to resume background operation. A restart can cause a short gap.

Under **Account controls** revoke the Telegram session to disconnect. If you lose access, use **Telegram → Settings → Devices** to terminate the Mini Terminal session. To delete saved data, stop the app, save any wanted reports privately, then remove the app and storage in the provider panel. Verify retention with the provider.

Daily reports use Eastern time. They count current posts and separate apparent picks from claimed recaps, with excerpts and message IDs. The detailed CSV records incoming text, captions, recognized text, edit revisions and source links where available. These files contain unverified evidence. Check signs, decimal points, names and parlay grouping before entering a ticket. There is no automatic grading or ledger change.

Only eligible JPEG, PNG and static WebP images up to 6 MiB and 6 megapixels are processed. Low-confidence text gets a second read at another scale. This is English text recognition, not general image description. Original photo bytes are discarded. Protected content, temporary media, spoilers, your own posts, Telegram login notifications, Saved Messages and secret chats are excluded. Deletions are not always signaled. An old CSV copy will not reflect later edits or removal.

## Technical checks

Python 3.13 installs its OCR engine and English data from the requirements. Run `python -m unittest discover -s tests -v` with `MINI_CLOUD=1` to test the cloud adapter. Synthetic tests cannot establish provider network access or verify a live Telegram sign-in. Main runs one process with an exclusive lock. If credentials, disk space or permissions fail, check the console and dashboard status. Never paste secrets into support requests.
