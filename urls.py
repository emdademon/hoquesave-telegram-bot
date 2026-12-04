"""URL extraction, platform allow-listing and short-link resolution."""

from __future__ import annotations

import logging
import re
from urllib.parse import urljoin, urlsplit

import httpx

log = logging.getLogger(__name__)

_PLATFORM_DOMAINS: dict[str, tuple[str, ...]] = {
    "YouTube": ("youtube.com", "youtu.be", "youtube-nocookie.com"),
    "Facebook": ("facebook.com", "fb.watch", "fb.com"),
    "Instagram": ("instagram.com", "instagr.am"),
    "TikTok": ("tiktok.com",),
    "X": ("twitter.com", "x.com"),
    "Threads": ("threads.net", "threads.com"),
    "Pinterest": ("pin.it",),
}

# pinterest.com, in.pinterest.com, pinterest.co.uk, pinterest.com.au, pinterest.fr, ...
_PINTEREST_RE = re.compile(r"^(?:[a-z0-9-]+\.)?pinterest\.(?:com|[a-z]{2}|co\.[a-z]{2}|com\.[a-z]{2})$")

_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
_BARE_RE = re.compile(
    r"(?<![\w@./-])(?:www\.|m\.|vm\.|vt\.)?"
    r"(?:youtube\.com|youtu\.be|facebook\.com|fb\.watch|instagram\.com|tiktok\.com|"
    r"twitter\.com|x\.com|threads\.net|threads\.com|pinterest\.com|pin\.it)"
    r"/[^\s<>\"']+",
    re.IGNORECASE,
)


def platform_of(url: str) -> str | None:
    """Return the platform name if the URL's host is allow-listed, else None."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower().rstrip(".")
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not host:
        return None
    if parts.username or parts.password or port not in (None, 80, 443):
        return None
    for platform, domains in _PLATFORM_DOMAINS.items():
        if any(host == d or host.endswith("." + d) for d in domains):
            return platform
    if _PINTEREST_RE.match(host):
        return "Pinterest"
    return None


def find_supported_url(text: str, extra: list[str] | None = None) -> str | None:
    """Return the first supported URL found in the text or in hidden text links."""
    candidates = _URL_RE.findall(text or "")
    candidates += ["https://" + m for m in _BARE_RE.findall(text or "")]
    candidates += extra or []
    for raw in candidates:
        url = raw.rstrip(".,;:!?)]}")
        if platform_of(url):
            return url
    return None


def _needs_resolving(url: str) -> bool:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if host in ("pin.it", "fb.watch"):
        return True
    return host.endswith("facebook.com") and parts.path.startswith("/share/")


async def resolve_short_url(url: str, max_hops: int = 5) -> str:
    """Follow redirects for share links, never leaving the allow-listed domains.

    The generic yt-dlp extractor is disabled, so these redirects are handled here.
    """
    if not _needs_resolving(url):
        return url
    current = url
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
            for _ in range(max_hops):
                async with client.stream("GET", current, headers={"User-Agent": "Mozilla/5.0"}) as resp:
                    location = resp.headers.get("location")
                    if not resp.is_redirect or not location:
                        break
                nxt = urljoin(current, location)
                if not platform_of(nxt) or "/login" in urlsplit(nxt).path:
                    break
                current = nxt
    except httpx.HTTPError as exc:
        log.warning("Short-link resolution failed: %s", type(exc).__name__)
    return current
