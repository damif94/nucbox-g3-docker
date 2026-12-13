FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

# ffmpeg cuts/joins audiobook parts under Telegram's 50 MB cap (stream copy, no re-encode)
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

COPY app/requirements.txt /tmp/requirements.txt
RUN pip install -r /tmp/requirements.txt && rm /tmp/requirements.txt

COPY app/ /app/
WORKDIR /app
# uid 1000 = damian:damian on the host, same as qBittorrent's PUID/PGID
USER 1000:1000
CMD ["python", "main.py"]
