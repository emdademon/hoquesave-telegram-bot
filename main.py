"""FastAPI server (health check + webhook) running the bot in the same event loop."""

from __future__ import annotations

import hmac
import logging
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, Header, HTTPException, Request, Response
from telegram import Update

from bot import build_application
from config import load_settings

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
# httpx logs full request URLs, which contain the bot token.
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("main")

WEBHOOK_PATH = "/telegram"

settings = load_settings()
telegram_app = build_application(settings)


@asynccontextmanager
async def lifespan(_: FastAPI):
    await telegram_app.initialize()
    await telegram_app.start()
    if settings.webhook_base_url:
        await telegram_app.bot.set_webhook(
            url=settings.webhook_base_url + WEBHOOK_PATH,
            secret_token=settings.webhook_secret,
            allowed_updates=["message"],
        )
        log.info("Webhook mode")
    else:
        await telegram_app.bot.delete_webhook()
        await telegram_app.updater.start_polling(allowed_updates=["message"])
        log.info("Polling mode")
    try:
        yield
    finally:
        # The webhook is intentionally left registered: an incoming update wakes a sleeping service.
        if telegram_app.updater and telegram_app.updater.running:
            await telegram_app.updater.stop()
        await telegram_app.stop()
        await telegram_app.shutdown()


api = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@api.api_route("/", methods=["GET", "HEAD"])
@api.api_route("/health", methods=["GET", "HEAD"])
async def health(response: Response) -> dict:
    ok = telegram_app.running and (bool(settings.webhook_base_url) or telegram_app.updater.running)
    if not ok:
        response.status_code = 503
    return {"status": "ok" if ok else "starting", "mode": "webhook" if settings.webhook_base_url else "polling"}


@api.post(WEBHOOK_PATH)
async def webhook(request: Request, x_telegram_bot_api_secret_token: str = Header(default="")) -> Response:
    if not settings.webhook_base_url:
        raise HTTPException(status_code=404)
    if not hmac.compare_digest(x_telegram_bot_api_secret_token.encode(), settings.webhook_secret.encode()):
        raise HTTPException(status_code=403)
    update = Update.de_json(await request.json(), telegram_app.bot)
    # Queue and return at once; slow replies would make Telegram redeliver the update.
    await telegram_app.update_queue.put(update)
    return Response(status_code=200)


if __name__ == "__main__":
    uvicorn.run(api, host="0.0.0.0", port=settings.port)
