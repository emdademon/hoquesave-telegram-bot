# Telegram Video Downloader Bot

YouTube, Facebook, Instagram, TikTok, X, Pinterest and Threads. `python-telegram-bot` + `yt-dlp` + FFmpeg + FastAPI.

## Files

| File | Purpose |
|---|---|
| `main.py` | FastAPI server, health check, webhook, bot lifecycle |
| `bot.py` | Telegram handlers |
| `downloader.py` | Format selection, download, FFmpeg remux, large-file fallback |
| `urls.py` | Domain allow-list and share-link resolution |
| `config.py` | Environment variables |

## Deploy on Render

1. Create a bot with [@BotFather](https://t.me/BotFather) and copy the token.
2. Push this folder to a GitHub repository (`Dockerfile` at the repository root).
3. In Render: **New > Web Service**, select the repository, runtime **Docker** (or **New > Blueprint** to use `render.yaml`).
4. Add the environment variable `BOT_TOKEN`.
5. Set the health check path to `/health` and deploy.

On Render the bot uses **webhook mode** automatically (`RENDER_EXTERNAL_URL`). Elsewhere it uses long polling.

## Run locally

Requires Python 3.11+, FFmpeg and Deno on `PATH`.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
export BOT_TOKEN=...  BOT_MODE=polling
python main.py
```

Or with Docker:

```bash
docker build -t video-bot .
docker run --rm -p 10000:10000 -e BOT_TOKEN=... -e BOT_MODE=polling video-bot
```

Local polling removes the registered webhook. Use a separate test token, or redeploy production afterwards.

## Environment variables

| Name | Default | Meaning |
|---|---|---|
| `BOT_TOKEN` | required | BotFather token |
| `PORT` | `10000` | HTTP port |
| `BOT_MODE` | `auto` | `auto`, `polling`, `webhook` |
| `WEBHOOK_URL` | `RENDER_EXTERNAL_URL` | Public HTTPS base URL |
| `WEBHOOK_SECRET` | derived from token | Webhook header secret |
| `MAX_FILE_MB` | `48` (capped at 49) | Upload limit, 1 MB = 1,000,000 bytes |
| `MAX_CONCURRENT_DOWNLOADS` | `2` | Use `1` on small instances |
| `DOWNLOAD_TIMEOUT` | `300` | Seconds, checked during download progress |
| `COOKIES_FILE` | empty | Netscape cookie file |

## Limitations

- **Render Free** spins down after 15 minutes without inbound traffic. In webhook mode a new message wakes it, with a delay. A restart during a download loses that job.
- **YouTube, Instagram, Facebook** often block datacenter IPs or require login. `COOKIES_FILE` can help. Use a throwaway account: it can be restricted, and the cookie file grants access to it.
- **Threads** depends on the third-party `yt-dlp-threads` plugin, which fetches pages with a crawler User-Agent. Public video posts only. Its author calls the method fragile. Remove the line in `requirements.txt` if you do not accept this.
- **Direct links** for large files are temporary and may be IP-bound or need headers.
- **One video per link.** For carousels the first video among the first five items is used.
- **No re-encoding.** H.264 is preferred; if a site offers only VP9/AV1, some Telegram clients may not play it inline.
- Downloading may breach a platform's terms of service or copyright. The operator is responsible.

## Updating yt-dlp

When a site stops working, use **Manual Deploy > Clear build cache & deploy** to install the newest `yt-dlp`.

## Larger than 50 MB

Running Telegram's [local Bot API server](https://github.com/tdlib/telegram-bot-api) raises the upload limit to 2000 MB. It is not included here.
