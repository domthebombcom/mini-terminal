# Mini Terminal

## Continuous private watch on Mac

Open **Watch.command** to connect Telegram, select chats and start local screenshot recognition. The watcher resumes at login, catches up on accessible history and writes monthly review files you can open in Excel. It does not use the hosted web app. [Setup, permissions, status and stop instructions](WATCH.md).

## Private inbox

[Connect your Telegram account](DIRECT.md) to export received messages to Excel or to read selected chats through private MCP tools. Mini Terminal talks to the Telegram API through Telethon. The local launcher stores sign-in material in your OS credential store. It does not start the web catalog, send messages or require a messaging relay.

On a Mac with Python 3.11 or later, open a terminal in this folder and run `bash Inbox.command`. Choose **1** to sign in, **2** to check the connection and **3** to export. ChatGPT access is optional and starts with no selected chats.

## Existing web catalog

The original web app below is a separate channel catalog. Its HTTP endpoints have no built-in user authentication. Keep account credentials off public deployments, including Render. For the private inbox, use only the setup above. The web catalog uses its own environment variables and does not read the private inbox credential store.

Web app to scrape Telegram channel posts that your own account can access, then analyze and catalog those posts in a sortable/filterable table with CSV export.

### Features
- Scrape posts from multiple Telegram channels/usernames/links.
- Capture UTC timestamp, post text, word counts, media type, and image previews (base64).
- Sort/filter the table by timestamp, channel, post ID, media type, and text fields.
- Export the catalog data to CSV.
- Use a reusable Telethon string session instead of saving a Telegram session file to disk.

### Setup
1. Create and activate a virtual environment.
2. Install dependencies:
   - `pip install -r requirements.txt`
3. Set Telegram credentials in environment variables:
   - `TELEGRAM_API_ID` (integer)
   - `TELEGRAM_API_HASH`
   - `TELEGRAM_STRING_SESSION` (required)


For an existing private deployment, inject the session through its secrets manager. A session grants account access. Keep it out of shell history, logs, commits and chat.

### Run
- `uvicorn app:app --reload --port 8000`
- Open `http://localhost:8000`

### Notes
- This app uses your own Telegram account string session; separate account authorization/setup is required.
- Scraping is limited to channels that your account can access.
- The app does not fall back to a local Telegram session file, so `TELEGRAM_STRING_SESSION` must be present for scraping.
