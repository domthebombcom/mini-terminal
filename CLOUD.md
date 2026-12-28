# Mini Terminal on a free Railway workspace

Run one Telegram Bot API reader and its Excel reports in a single small container. After setup you can close the browser and power off your computer. No ConnectChats, desktop launcher, external OCR service or paid AI key is required.

## Check access first

A [Telegram bot](https://core.telegram.org/bots/faq#what-messages-will-my-bot-get) receives messages sent to it, channel posts where it has been added, and eligible group messages subject to permissions. It cannot use your personal channel subscriptions, read unrelated private conversations or import account history. A channel owner or administrator must grant access. For sources you cannot add it to, you can send authorized screenshots to the bot yourself. Never bypass protected content. Use a dedicated new bot for this project.

[Railway Free](https://docs.railway.com/pricing/free-plan) is card-free and has a monthly usage allowance. Sign up with GitHub. Use only a workspace that lists zero subscription cost and no payment method. Do not select Hobby or add billing details. Never assume a free trial is the permanent free plan. Railway says new trials can require a manual switch to Free and redeploy when the trial ends. Limited trials can restrict networking. If access fails, check GitHub verification and your plan. Stop if a payment method is requested.

The reader calls Telegram's official getUpdates method with a long poll. That creates real outbound traffic while monitoring and normally keeps the service active. The free service can sleep during inactivity, pause at quota exhaustion, or restart. [Telegram holds pending bot updates for up to 24 hours](https://core.telegram.org/bots/api#getting-updates). A longer disruption can leave a permanent gap. This is a best-effort service, with no guarantee of continuous uptime.

## First run from a phone or browser

1. Open [@BotFather](https://t.me/BotFather) in Telegram. Use `/newbot` and keep its token private. Never paste the token into a message, issue, repository, command line, service URL or this conversation. Use a bot with no other consumer or active webhook.
2. Open [Railway](https://railway.com/new) and create an **empty project** in your personal Free workspace. Add one empty service. Use the service settings to connect the GitHub repository **mini-terminal**. Select **telegram-railway** as the branch and the repository root as the build directory. Verify the branch before adding credentials. Do not deploy the legacy catalog with your bot token. Disable pull request environments and automatic source updates for this service.
3. Add one **volume** to that service at exactly `/data`. The Free plan includes a 0.5 GB volume. Set the two private service variables in the table below. Keep a separate copy in a password manager and seal the variables in Railway where available.
4. Generate the Railway domain under Networking. Use port **8080** if prompted and set `PORT=8080` if an explicit port is needed. Deploy the staged changes. The service uses the root Dockerfile and starts a single worker. It refuses to launch without the volume and required secrets. If the domain was added after deployment, redeploy to pick up its environment variable.
5. Open only the HTTPS Railway address assigned to your service. It displays **Private watch**. Use your dashboard key to unlock. Send a harmless text to the new bot in Telegram. For channels, have the admin add the bot with the minimum necessary permissions and wait for an eligible post. Group privacy settings affect what the bot receives.
6. Select **Choose chats**. Check the chat title and numeric ID before selecting **Watch**. Enable **OCR** only for authorized sources. Confirm the choices and select **Start monitoring**. While monitoring, chat discovery records the names and IDs of sources contacting the bot, including unselected sources. Content from unselected sources is skipped. New sources require opt-in. Unselected updates are acknowledged and cannot be replayed later.
7. Test using a screenshot of a harmless phrase with a number. After a minute, refresh and check the photo count and **Messages & OCR** download. Lock or close the page. Send another test and check it from your phone. Dashboard sessions expire after 20 minutes. The worker keeps running independently.

| Service variable | Private value |
| --- | --- |
| `WATCH_BOT_TOKEN` | Token for the dedicated bot from BotFather |
| `WATCH_ADMIN_KEY` | A new random 40+ character ASCII password from a password manager. Keep it distinct from the bot token and all account passwords. |

No personal Telegram login, API hash or two-step password is used in the Railway bot deployment. The app makes read requests only. It cannot send, forward or delete Telegram posts. Pause stops collection. To fully disconnect, revoke the token in BotFather, then remove the service. Delete the attached volume separately if you want to remove its contents. Inspect provider data retention before relying on deletion.

## Reports and privacy

- Monthly **Daily summary** CSV files count current posts per chat and Eastern day, show up to three excerpts per category and separate likely picks from recap claims. **Messages & OCR** contains the source details, edits received, captions, recognized text and image status. Import IDs as text in Excel. Refresh and download again for changes. Keep private copies of important records.
- Incoming posts and derived text are stored in SQLite and CSV on the provider volume. They are not individually encrypted. The dashboard is reachable on the internet and protected by your key. People with project administration privileges can access the service and data. Use a private project and multifactor authentication. Do not share the dashboard key. No automatic upload to ChatGPT or write to an existing ledger occurs.
- Screenshot OCR uses English Tesseract on the worker. JPEG, PNG and static WebP images are limited to 8 MiB and 8 megapixels per file. Raw images are discarded. The queue retries transient transfers and flags unreadable photos. Check signs and decimals against the original. A post can contain multiple picks. No grades or returns are inferred. Telegram bot updates do not reliably notify the reader of deleted posts.
- Monitor the project's usage and exported files. Watch stops under 64 MiB free disk as a precaution. Exporting a copy does not release storage. Keep the existing volume until you have checked your backups. Use a fresh project volume only when ready to start with an empty archive.
- Only process and retain content you have permission to use. [Telegram's terms](https://core.telegram.org/api/terms) and [content licensing rules](https://telegram.org/tos/content-licensing) restrict AI and machine learning use. Enable text recognition only if authorized, including any required exception and specific ongoing consent. The checkbox does not grant rights.

## Separate option for personal account history

The code also supports a personal client on an existing, trusted, always-on Linux Docker host where this use is permitted. This can be a spare server or NAS you already operate without a Mac. It is a separate deployment with its own volume. [Railway guidance](https://station.railway.com/questions/clarification-regarding-railway-fair-use-3e9bff68) flags certain personal-account mirroring clients. The Railway deployment therefore requires a bot. Do not try to use the personal client on Railway.

On your own server, build the included Dockerfile, mount a private persistent volume at `/data`, expose port 8080 only behind your own trusted HTTPS reverse proxy and set the proxy to forward the original Host and replace X-Forwarded-Proto with https. Set `WATCH_HOST` to the exact lowercase hostname without a scheme or port, plus `WATCH_ADMIN_KEY`, `TELEGRAM_API_ID` and `TELEGRAM_API_HASH` from [Telegram](https://my.telegram.org/apps) as private environment variables. Leave the bot token unset. Use your container manager's restart-unless-stopped policy. Keep secrets out of shell history. Use only a host you control.

Open the private site and unlock it. Scan the QR from **Telegram → Settings → Devices → Link Desktop Device** on a second screen. For setup using a single phone, set `WATCH_PHONE` with your country code in the private server environment before starting, and complete the direct Telegram login only on your own secured server. The app stores a full-account session on the volume sealed using a key derived from your random admin secret. Retain that secret and revoke the session in Telegram before rotating it. A compromised server could still access the account. The chat selection controls what is saved. It does not limit the underlying Telegram session. Use a fresh volume for a different account.

Select a short import period to test, or zero for all eligible accessible history. Protected, disappearing and secret chats cannot be recovered. This mode checks for live messages and scans history to recover gaps. The desktop setup is unnecessary. Use the dashboard to pause or revoke authorization.

## Testing

The Docker build tests Tesseract on a generated sample. For the cloud tests in a Python 3.12 environment with English Tesseract run `python -m pip install -r requirements-cloud.txt` and `python -m unittest discover -s tests -p 'test_cloud.py' -v`. For the entire suite also install `requirements-watch.txt`. No live account or payment method is needed for the tests.
