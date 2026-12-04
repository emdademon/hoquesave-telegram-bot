"""Runtime configuration, loaded from environment variables."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass


def _int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    return int(raw) if raw else default


@dataclass(frozen=True)
class Settings:
    bot_token: str
    port: int
    webhook_base_url: str  # empty string => long polling
    webhook_secret: str
    max_bytes: int
    max_concurrent_downloads: int
    download_timeout: int
    cookies_file: str


def load_settings() -> Settings:
    token = os.getenv("BOT_TOKEN", "").strip()
    if not token:
        raise RuntimeError("BOT_TOKEN environment variable is not set")

    mode = os.getenv("BOT_MODE", "auto").strip().lower()
    if mode not in {"auto", "polling", "webhook"}:
        raise RuntimeError("BOT_MODE must be auto, polling or webhook")

    # Render sets RENDER_EXTERNAL_URL automatically on web services.
    base_url = (os.getenv("WEBHOOK_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").strip().rstrip("/")
    if mode == "polling":
        base_url = ""
    elif mode == "webhook" and not base_url:
        raise RuntimeError("BOT_MODE=webhook requires WEBHOOK_URL or RENDER_EXTERNAL_URL")

    secret = os.getenv("WEBHOOK_SECRET", "").strip()
    if not secret:
        secret = hashlib.sha256(f"webhook:{token}".encode()).hexdigest()

    # Decimal megabytes: 48,000,000 bytes stays under the 50 MB limit under either MB definition.
    max_mb = min(_int("MAX_FILE_MB", 48), 49)

    return Settings(
        bot_token=token,
        port=_int("PORT", 10000),
        webhook_base_url=base_url,
        webhook_secret=secret,
        max_bytes=max_mb * 1_000_000,
        max_concurrent_downloads=max(1, _int("MAX_CONCURRENT_DOWNLOADS", 2)),
        download_timeout=_int("DOWNLOAD_TIMEOUT", 300),
        cookies_file=os.getenv("COOKIES_FILE", "").strip(),
    )
