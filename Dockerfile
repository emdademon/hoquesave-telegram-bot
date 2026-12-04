FROM python:3.11-slim

# Deno is the JavaScript runtime yt-dlp uses for YouTube.
COPY --from=denoland/deno:bin /deno /usr/local/bin/deno

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
    && rm -rf /var/lib/apt/lists/*

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app
COPY requirements.txt .
RUN pip install --upgrade pip && pip install -r requirements.txt

COPY *.py ./

RUN useradd --create-home --uid 10001 bot
USER bot

ENV PORT=10000
EXPOSE 10000
CMD ["python", "main.py"]
