"""Configuration, read from the environment (see project .env)."""
import os

PLACEHOLDERS = {"changeme", "change-me", "todo", "xxx", "yourtoken"}


def _env(name: str, *fallbacks: str, default: str = "") -> str:
    for key in (name, *fallbacks):
        val = os.environ.get(key, "").strip()
        if val and val.lower() not in PLACEHOLDERS:
            return val
    return default


BOT_TOKEN = _env("BOOKS_BOT_TOKEN")
ALLOWED_CHAT_IDS = {
    int(c) for c in _env("BOOKS_ALLOWED_CHAT_IDS", "TELEGRAM_CHAT_ID").replace(" ", "").split(",") if c
}

QBIT_URL = _env("QBIT_URL", default="http://qbittorrent:8080")
QBIT_USERNAME = _env("QBIT_USERNAME")
QBIT_PASSWORD = _env("QBIT_PASSWORD")

CATEGORY = _env("BOOKS_CATEGORY", default="books")
SAVE_PATH = _env("BOOKS_SAVE_PATH", default="/data/downloads/books")
PREFER = [e.strip().lower().lstrip(".")
          for e in _env("BOOKS_PREFER", default="epub,pdf,azw3,mobi,azw,fb2,djvu,cbz,cbr,docx,doc,rtf").split(",")
          if e.strip()]
MAX_FILES = int(_env("BOOKS_MAX_FILES", default="20"))
# Audiobooks: one audio format per torrent, first match wins
AUDIO_PREFER = [e.strip().lower().lstrip(".")
                for e in _env("BOOKS_AUDIO_PREFER", default="m4b,mp3,m4a,aac,ogg,opus,flac,wma,wav").split(",")
                if e.strip()]
# Less audio than this next to a book is a sample/extra, not an audiobook
AUDIO_MIN_BYTES = int(_env("BOOKS_AUDIO_MIN_MB", default="30")) * 1024 * 1024
MAX_AUDIO_PARTS = int(_env("BOOKS_MAX_AUDIO_PARTS", default="60"))
WORK_DIR = _env("BOOKS_WORK_DIR", default="/tmp")
AFTER_SEND = _env("BOOKS_AFTER_SEND", default="seed").lower()  # seed | remove | purge

# Bot API refuses uploads over 50 MB
MAX_UPLOAD = 50 * 1024 * 1024
# Audio parts are cut/joined to stay under this (ffmpeg's cuts land on frames, not bytes)
AUDIO_PART_BYTES = 45 * 1024 * 1024
POLL_S = 5
EDIT_EVERY_S = 15
# A magnet nobody can resolve: give up after this long without metadata
METADATA_TIMEOUT_S = int(_env("BOOKS_METADATA_TIMEOUT_S", default="1800"))

TAG_PREFIX = "tg_"
