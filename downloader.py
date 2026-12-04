"""yt-dlp + FFmpeg logic. Everything here is blocking; call it from a worker thread."""

from __future__ import annotations

import copy
import json
import logging
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yt_dlp
from yt_dlp.utils import DownloadCancelled, DownloadError

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
MAX_PLAYLIST_ITEMS = 5


@dataclass
class VideoResult:
    path: Path
    title: str
    width: int | None
    height: int | None
    duration: int | None


@dataclass
class Candidate:
    spec: str
    est_size: int | None
    height: int
    h264: bool
    watermarked: bool
    tbr: float


class DownloaderError(Exception):
    """An error with a message that is safe to show to the user."""


class TooLargeError(DownloaderError):
    def __init__(self, direct_url: str | None, title: str) -> None:
        super().__init__("Video exceeds the upload limit")
        self.direct_url = direct_url
        self.title = title


class _SizeExceeded(DownloadCancelled):
    msg = "Size limit exceeded"


class _TimedOut(DownloadCancelled):
    msg = "Download timed out"


class _QuietLogger:
    def debug(self, msg: str) -> None:
        pass

    def info(self, msg: str) -> None:
        pass

    def warning(self, msg: str) -> None:
        log.warning("yt-dlp: %s", msg)

    def error(self, msg: str) -> None:
        log.error("yt-dlp: %s", msg)


# --------------------------------------------------------------------------- formats

def _has_video(f: dict) -> bool:
    if f.get("vcodec") == "none" or f.get("ext") in ("mhtml", "jpg", "jpeg", "png", "webp", "m4a", "mp3"):
        return False
    return f.get("protocol") != "mhtml"


def _has_audio(f: dict) -> bool:
    # None means "unknown"; Facebook, X and others often omit codec data on muxed files.
    return f.get("acodec") != "none"


def _size(f: dict, duration: float | None) -> int | None:
    size = f.get("filesize") or f.get("filesize_approx")
    if size:
        return int(size)
    if f.get("tbr") and duration:
        return int(f["tbr"] * 1000 / 8 * duration)
    return None


def _is_h264(f: dict) -> bool:
    codec = (f.get("vcodec") or "").lower()
    return codec.startswith(("avc", "h264"))


def _formats_of(info: dict) -> list[dict]:
    if info.get("formats"):
        return info["formats"]
    return [info] if info.get("url") else []


def build_candidates(info: dict, max_bytes: int) -> tuple[list[Candidate], bool]:
    """Return (candidates in the order to try, whether any video format exists)."""
    formats = [f for f in _formats_of(info) if f.get("format_id") is not None or f.get("url")]
    duration = info.get("duration")
    videos = [f for f in formats if _has_video(f)]
    audios = [f for f in formats if f.get("vcodec") == "none" and _has_audio(f)]

    audio = None
    if audios:
        # Prefer AAC/m4a, then the highest bitrate that is still modest (<= 160 kbps).
        def audio_key(f: dict) -> tuple:
            abr = f.get("abr") or f.get("tbr") or 0
            return (f.get("ext") == "m4a", abr <= 160, abr if abr <= 160 else -abr)

        audio = max(audios, key=audio_key)

    found: list[Candidate] = []
    for v in videos:
        fid = str(v.get("format_id") or "best")
        size = _size(v, duration)
        spec = fid
        if not _has_audio(v) and audio is not None:
            spec = f"{fid}+{audio['format_id']}"
            audio_size = _size(audio, duration)
            size = size + audio_size if size is not None and audio_size is not None else None
        note = f"{v.get('format_note') or ''} {fid}".lower()
        found.append(
            Candidate(
                spec=spec,
                est_size=size,
                height=int(v.get("height") or 0),
                h264=_is_h264(v),
                watermarked="watermark" in note or fid == "download",
                tbr=float(v.get("tbr") or 0),
            )
        )

    def rank(c: Candidate) -> tuple:
        return (not c.watermarked, c.h264, c.height, c.tbr)

    fitting = sorted((c for c in found if c.est_size is not None and c.est_size <= max_bytes), key=rank, reverse=True)
    unknown = sorted((c for c in found if c.est_size is None), key=rank, reverse=True)
    # Known-to-fit first, then unknown sizes (guarded by the progress hook).
    return fitting + unknown, bool(found)


def direct_url_of(info: dict) -> str | None:
    """Best single URL that contains both video and audio, if the site exposes one."""
    usable = [
        f for f in _formats_of(info)
        if f.get("url", "").startswith(("http://", "https://")) and _has_video(f) and _has_audio(f)
    ]
    if not usable:
        return None

    def key(f: dict) -> tuple:
        progressive = f.get("protocol") in (None, "http", "https")
        return (progressive, f.get("ext") == "mp4", f.get("height") or 0, f.get("tbr") or 0)

    return max(usable, key=key)["url"]


# --------------------------------------------------------------------------- yt-dlp

def _base_opts(workdir: Path, cookies_file: str) -> dict[str, Any]:
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": False,
        "noprogress": True,
        "logger": _QuietLogger(),
        "noplaylist": True,
        "playlist_items": f"1-{MAX_PLAYLIST_ITEMS}",
        "socket_timeout": 30,
        "retries": 3,
        "fragment_retries": 3,
        "cachedir": False,
        # No generic extractor: prevents the bot being used to fetch arbitrary pages.
        "allowed_extractors": ["default", "-generic"],
        "outtmpl": {"default": str(workdir / "source.%(ext)s")},
    }
    if cookies_file and Path(cookies_file).is_file():
        # yt-dlp rewrites the cookie file, and Render secret files are not for writing.
        private = workdir / "cookies.txt"
        shutil.copyfile(cookies_file, private)
        opts["cookiefile"] = str(private)
    return opts


def _friendly(exc: Exception) -> str:
    text = str(exc).lower()
    if "not a bot" in text:
        return "The site blocked this server as a suspected bot. The operator may need to supply cookies."
    if any(k in text for k in ("login", "log in", "private", "cookies", "sign in", "age-restricted", "confirm your age")):
        return "This post needs a login (private, age-restricted or blocked for servers)."
    if "unsupported url" in text:
        return "This link type is not supported. Send a direct link to a single video post."
    if "no video" in text:
        return "No video was found in this post."
    if "not available" in text or "unavailable" in text or "removed" in text:
        return "This video is unavailable (removed, region-locked or restricted)."
    return "Could not fetch this video. The site may have changed or blocked the request."


def probe(url: str, workdir: Path, cookies_file: str) -> dict:
    try:
        with yt_dlp.YoutubeDL(_base_opts(workdir, cookies_file)) as ydl:
            info = ydl.extract_info(url, download=False)
            info = ydl.sanitize_info(info)
    except DownloadError as exc:
        log.warning("Probe failed: %s", exc)
        raise DownloaderError(_friendly(exc)) from exc

    if info and info.get("entries") is not None:
        info = next((e for e in info["entries"] if e and build_candidates(e, 1)[1]), None)
    if not info:
        raise DownloaderError("No video was found in this post.")
    if info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming"):
        raise DownloaderError("Live and upcoming streams are not supported.")
    # Drop the probe's own format selection so it cannot override the one chosen later.
    info.pop("requested_formats", None)
    info.pop("requested_downloads", None)
    return info


def _download_one(info: dict, spec: str, workdir: Path, cookies_file: str, max_bytes: int, deadline: float) -> Path:
    sizes: dict[str, int] = {}

    def hook(d: dict) -> None:
        if time.monotonic() > deadline:
            raise _TimedOut()
        name = d.get("filename") or ""
        sizes[name] = int(d.get("downloaded_bytes") or 0)
        if sum(sizes.values()) > max_bytes:
            raise _SizeExceeded()

    opts = _base_opts(workdir, cookies_file)
    opts.update({"format": spec, "merge_output_format": "mp4", "progress_hooks": [hook]})
    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.process_ie_result(copy.deepcopy(info), download=True)

    files = [
        p for p in workdir.glob("source.*")
        if p.is_file() and p.suffix not in (".part", ".ytdl")
    ]
    if not files:
        raise DownloadError("yt-dlp produced no output file")
    return max(files, key=lambda p: p.stat().st_size)


# --------------------------------------------------------------------------- ffmpeg

def finalize_mp4(source: Path, workdir: Path) -> Path:
    """Remux (no re-encode) to MP4 with the index at the front so Telegram can stream it."""
    target = workdir / "video.mp4"
    cmd = [
        "ffmpeg", "-nostdin", "-y", "-loglevel", "error", "-i", str(source),
        "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy", "-movflags", "+faststart", str(target),
    ]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=120)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        log.warning("Remux failed: %s", getattr(exc, "stderr", b"")[-500:] if getattr(exc, "stderr", None) else exc)
        if source.suffix.lower() == ".mp4":
            return source
        raise DownloaderError("The downloaded file could not be converted to MP4.") from exc
    source.unlink(missing_ok=True)
    return target


def media_metadata(path: Path) -> tuple[int | None, int | None, int | None]:
    """Return (width, height, duration) using ffprobe; None where unknown."""
    cmd = [
        "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=width,height:format=duration", "-of", "json", str(path),
    ]
    try:
        data = json.loads(subprocess.run(cmd, check=True, capture_output=True, timeout=30).stdout)
        stream = (data.get("streams") or [{}])[0]
        duration = data.get("format", {}).get("duration")
        return stream.get("width"), stream.get("height"), round(float(duration)) if duration else None
    except (subprocess.SubprocessError, OSError, ValueError):
        return None, None, None


# --------------------------------------------------------------------------- entry point

def fetch_video(url: str, workdir: Path, *, max_bytes: int, timeout: int, cookies_file: str = "") -> VideoResult:
    deadline = time.monotonic() + timeout
    info = probe(url, workdir, cookies_file)
    title = (info.get("title") or "Video").strip()
    candidates, has_video = build_candidates(info, max_bytes)

    if not has_video:
        raise DownloaderError("No video was found in this post.")

    oversized = not candidates  # every format has a known size above the limit
    last_error: Exception | None = None

    for cand in candidates[:MAX_ATTEMPTS]:
        attempt = workdir / "attempt"
        shutil.rmtree(attempt, ignore_errors=True)
        attempt.mkdir()
        try:
            source = _download_one(info, cand.spec, attempt, cookies_file, max_bytes, deadline)
            final = finalize_mp4(source, attempt)
        except _SizeExceeded:
            oversized = True
            continue
        except _TimedOut as exc:
            raise DownloaderError("The download took too long and was cancelled.") from exc
        except (DownloadError, DownloaderError, OSError) as exc:
            log.warning("Format %s failed: %s", cand.spec, exc)
            last_error = exc
            continue
        if final.stat().st_size > max_bytes:
            oversized = True
            continue
        width, height, duration = media_metadata(final)
        return VideoResult(final, title, width, height, duration)

    if oversized:
        raise TooLargeError(direct_url_of(info), title)
    raise DownloaderError(_friendly(last_error or Exception()))
