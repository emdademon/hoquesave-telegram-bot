"""Telegram handlers."""

from __future__ import annotations

import asyncio
import html
import logging
import tempfile
from pathlib import Path

from telegram import LinkPreviewOptions, Message, MessageEntity, Update
from telegram.constants import ChatAction, ChatType, ParseMode
from telegram.error import BadRequest, RetryAfter, TelegramError, TimedOut
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

from config import Settings
from downloader import DownloaderError, TooLargeError, VideoResult, fetch_video
from urls import find_supported_url, resolve_short_url

log = logging.getLogger(__name__)

HELP = (
    "Send me a video link from YouTube, Facebook, Instagram, TikTok, X (Twitter), "
    "Pinterest or Threads.\n\n"
    "Videos up to {mb} MB are sent here. For larger ones I reply with a direct link when the site provides one.\n"
    "Only download content you have the right to download."
)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    settings: Settings = context.bot_data["settings"]
    await update.effective_message.reply_text(HELP.format(mb=settings.max_bytes // 1_000_000))


async def _edit(status: Message, text: str) -> None:
    try:
        await status.edit_text(text)
    except TelegramError as exc:
        log.warning("Could not edit status message: %s", exc)


async def _delete(status: Message) -> None:
    try:
        await status.delete()
    except TelegramError as exc:
        log.warning("Could not delete status message: %s", exc)


async def _send_video(message: Message, result: VideoResult) -> None:
    for attempt in (1, 2):
        try:
            with result.path.open("rb") as handle:
                await message.reply_video(
                    video=handle,
                    filename="video.mp4",
                    caption=result.title[:900],
                    width=result.width,
                    height=result.height,
                    duration=result.duration,
                    supports_streaming=True,
                    read_timeout=120,
                    write_timeout=300,
                    connect_timeout=30,
                )
            return
        except RetryAfter as exc:
            if attempt == 2:
                raise
            delay = exc.retry_after
            seconds = delay.total_seconds() if hasattr(delay, "total_seconds") else float(delay)
            await asyncio.sleep(min(seconds + 1, 60))


async def _send_too_large(message: Message, exc: TooLargeError, limit_mb: int) -> None:
    head = f"This video is larger than {limit_mb} MB, so I cannot upload it."
    if not exc.direct_url:
        await message.reply_text(f"{head}\nThe site does not provide a single direct link with video and audio.")
        return
    note = (
        "The link is temporary. Some sites (YouTube in particular) bind it to the server's IP "
        "or require special headers, so it may not open on your device."
    )
    body = (
        f"{head}\n\n<b>{html.escape(exc.title[:200])}</b>\n"
        f'<a href="{html.escape(exc.direct_url, quote=True)}">Open direct video stream</a>\n\n{note}'
    )
    try:
        await message.reply_text(body, parse_mode=ParseMode.HTML, link_preview_options=LinkPreviewOptions(is_disabled=True))
    except BadRequest as err:
        log.warning("Direct link rejected by Telegram: %s", err)
        await message.reply_text(f"{head}\nThe direct link could not be delivered through Telegram.")


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is None or update.effective_user is None:
        return

    text = message.text or message.caption or ""
    entities = message.parse_entities([MessageEntity.TEXT_LINK]) if message.text else \
        message.parse_caption_entities([MessageEntity.TEXT_LINK])
    url = find_supported_url(text, [e.url for e in entities if e.url])

    if url is None:
        if message.chat.type == ChatType.PRIVATE:
            await message.reply_text("I did not find a supported video link. Send /help for the list.")
        return  # stay silent in groups

    settings: Settings = context.bot_data["settings"]
    active: set[int] = context.bot_data["active_users"]
    semaphore: asyncio.Semaphore = context.bot_data["semaphore"]
    user_id = update.effective_user.id

    if user_id in active:
        await message.reply_text("Your previous video is still being processed. Please wait.")
        return
    active.add(user_id)

    status: Message | None = None
    try:
        status = await message.reply_text("Fetching video...")
        async with semaphore:
            url = await resolve_short_url(url)
            # The directory and everything in it is removed when this block exits.
            with tempfile.TemporaryDirectory(prefix="tgdl-") as tmp:
                result = await asyncio.to_thread(
                    fetch_video,
                    url,
                    Path(tmp),
                    max_bytes=settings.max_bytes,
                    timeout=settings.download_timeout,
                    cookies_file=settings.cookies_file,
                )
                try:
                    await message.chat.send_action(ChatAction.UPLOAD_VIDEO)
                except TelegramError:
                    pass
                await _send_video(message, result)
        await _delete(status)

    except TooLargeError as exc:
        await _send_too_large(message, exc, settings.max_bytes // 1_000_000)
        await _delete(status)
    except DownloaderError as exc:
        await _edit(status, str(exc))
    except TimedOut:
        log.warning("Telegram request timed out")
        if status:
            await _edit(status, "Telegram timed out. If the video does not appear shortly, send the link again.")
    except Exception:
        log.exception("Unhandled error while processing a link")
        if status:
            await _edit(status, "Something went wrong while processing this video.")
    finally:
        active.discard(user_id)


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    log.error("Update handling error", exc_info=context.error)


def build_application(settings: Settings) -> Application:
    builder = (
        Application.builder()
        .token(settings.bot_token)
        .concurrent_updates(32)
        .connect_timeout(30)
        .read_timeout(60)
        .write_timeout(60)
        .media_write_timeout(300)
        .pool_timeout(30)
        .connection_pool_size(40)
    )
    if settings.webhook_base_url:
        builder = builder.updater(None)  # FastAPI receives the updates
    app = builder.build()
    app.bot_data.update(
        settings=settings,
        active_users=set(),
        semaphore=asyncio.Semaphore(settings.max_concurrent_downloads),
    )
    app.add_handler(CommandHandler(["start", "help"], start))
    app.add_handler(MessageHandler((filters.TEXT | filters.CAPTION) & ~filters.COMMAND, handle_message))
    app.add_error_handler(on_error)
    return app
