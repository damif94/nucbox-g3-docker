# book-torrent-bot

Telegram bot: send a **magnet link** or a **.torrent file**, get the book (or
the **audiobook**) back in the chat once qBittorrent has downloaded it.

## How it works

1. The torrent is added to the homelab qBittorrent (`http://qbittorrent:8080`,
   `media` network) with category `books`, saved to `/data/downloads/books`
   (`/srv/data/downloads/books` on the host).
2. Once the metadata arrives, only the book files are kept: every file whose
   extension is not in `BOOKS_PREFER` gets priority 0, and when one book comes
   in several formats only the first one in `BOOKS_PREFER` is downloaded
   (`books.select`). A torrent with no books falls back to its zip/rar/7z, then
   to everything.

   File types are recognised **by extension only**. A torrent is an
   **audiobook** when its audio adds up to `BOOKS_AUDIO_MIN_MB` (30) or it has
   audio and no book: then only one audio format is downloaded (the first in
   `BOOKS_AUDIO_PREFER`, m4b > mp3 > m4a > …, so an m4b + mp3 torrent only
   brings the m4b), plus any book next to it (a companion PDF). A smaller mp3
   next to an epub is a sample and is skipped.
3. The status message is edited with progress; when done the files are uploaded
   as replies to the original message (max 50 MB each, Bot API limit; max
   `BOOKS_MAX_FILES` per torrent — the rest stays on disk).
   Audiobooks go out as playable audio messages (`sendAudio`), in chapter order
   (natural sort, so 2 before 10), as parts under 45 MB (`audio.py`): a bigger
   file is cut into time segments and consecutive small chapters are joined,
   both with `ffmpeg -c copy` (no re-encoding). Parts are built in the
   container's `/tmp`, one group at a time, and deleted after upload. Up to
   `BOOKS_MAX_AUDIO_PARTS` (60) parts. Only MP3 and M4A/M4B play inline; other
   formats (flac, ogg…) are sent as files.
4. Then the torrent keeps seeding (`BOOKS_AFTER_SEND=seed`), or is removed
   (`remove` keeps the files, `purge` deletes them too). If anything could not
   be sent (over 50 MB, over the file/part limits, an upload or ffmpeg error),
   `purge` acts as `remove`: the files on disk are the only copy left.

All job state is a qBittorrent tag on the torrent, `tg_<chat>_<request msg>_<status msg>`:
the bot keeps nothing of its own and a restart resumes where it was.

A magnet already in qBittorrent (any category) is not re-added: it just gets
the tag, and its files are never reprioritised or deleted by the bot.

## Commands

- `/start` — help
- `/estado` — downloads in progress
- `/cancelar` — as a reply to a download's message: cancels it (removes torrent and files)

## Deploy

```bash
# .env: BOOKS_BOT_TOKEN (new bot from @BotFather), QBIT_USERNAME, QBIT_PASSWORD
docker compose --env-file ../.env up -d --build
docker compose logs -f
```

No host port, no UFW rule: Telegram is reached by outbound long polling.
