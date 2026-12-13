"""Telegram bot: send a magnet link (or a .torrent file), get the book back.

The torrent goes to the homelab qBittorrent under the `books` category. Only
the book files are downloaded (one format per book, see books.select); when
they finish, the bot uploads them to the chat that asked. An audiobook comes
back as playable audio parts under Telegram's 50 MB cap (see audio.py).

All job state lives in qBittorrent itself, as a tag on the torrent:
`tg_<chat>_<request msg>_<status msg>`. A restart therefore loses nothing: the
watcher just picks the tagged torrents up again.
"""
import asyncio
import html
import logging
import os
import re
import signal
import time
from contextlib import aclosing

import audio
import books
import config
from qbit import Qbit, QbitError, magnet_hash, torrent_hash
from telegram import Telegram

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)-8s %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("bot")
logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per poll otherwise

MAGNET_RE = re.compile(r"magnet:\?[^\s<>\"']+", re.I)
DONE_STATES = {"uploading", "stalledUP", "pausedUP", "stoppedUP", "queuedUP", "forcedUP"}
BAD_STATES = {"error", "missingFiles"}

COMMANDS: list[tuple[str, str]] = [
    ("start", "Cómo usar el bot"),
    ("estado", "Descargas en curso"),
    ("cancelar", "Respondiendo a un mensaje: cancela esa descarga"),
]


def help_text() -> str:
    prefer = ", ".join(config.PREFER[:4])
    return (
        "<b>Libros y audiolibros por torrent</b>\n\n"
        "Mandame un <b>magnet</b> o un archivo <b>.torrent</b> y te devuelvo el libro "
        "cuando termine de bajar.\n\n"
        "• Solo bajo los libros del torrent, no el resto (portadas, .nfo, etc).\n"
        f"• Si un libro viene en varios formatos, te mando uno (preferencia: {html.escape(prefer)}…).\n"
        f"• Packs grandes: te mando hasta {config.MAX_FILES} archivos.\n"
        "• Telegram no deja mandar archivos de más de 50 MB.\n"
        "• <b>Audiolibros</b>: te llegan como audios reproducibles, en partes de menos de 50 MB "
        f"(corto los archivos grandes y junto los capítulos chicos), hasta {config.MAX_AUDIO_PARTS} partes.\n\n"
        "<b>Comandos</b>\n"
        "• <code>/estado</code> — descargas en curso\n"
        "• <code>/cancelar</code> — respondiendo al mensaje de una descarga, la cancela"
    )


def parse_tag(tag: str) -> tuple[int, int, int] | None:
    if not tag.startswith(config.TAG_PREFIX):
        return None
    try:
        chat, req, status = tag[len(config.TAG_PREFIX):].split("_")
        return int(chat), int(req), int(status)
    except ValueError:
        return None


def our_tags(t: dict) -> list[str]:
    return [x.strip() for x in t.get("tags", "").split(",")
            if parse_tag(x.strip())]


def fmt_eta(s: int) -> str:
    if s <= 0 or s >= 8640000:  # qBittorrent's "infinity"
        return "∞"
    h, m = divmod(s // 60, 60)
    return f"{h}h{m:02d}m" if h else f"{m}m"


class Bot:
    def __init__(self) -> None:
        self.tg = Telegram(config.BOT_TOKEN)
        self.qb = Qbit(config.QBIT_URL, config.QBIT_USERNAME, config.QBIT_PASSWORD)
        self.selection: dict[str, tuple[list[int], str]] = {}  # hash → (indices, kind)
        self.last_edit: dict[str, tuple[float, str]] = {}      # tag → (when, text)
        self.missing_since: dict[str, float] = {}               # hash → first time files absent
        self._stop = asyncio.Event()

    # --- Telegram side ----------------------------------------------------
    async def poll(self) -> None:
        while not self._stop.is_set():
            for u in await self.tg.get_updates():
                msg = u.get("message") or u.get("edited_message")
                if not msg:
                    continue
                try:
                    await self.handle(msg)
                except Exception:  # one bad message must not kill the loop
                    log.exception("handling message failed")

    async def handle(self, msg: dict) -> None:
        chat = msg["chat"]["id"]
        mid = msg["message_id"]
        if chat not in config.ALLOWED_CHAT_IDS:
            log.warning("ignored chat %s", chat)
            await self.tg.send(chat, f"No autorizado. Tu chat id es <code>{chat}</code>.")
            return
        text = msg.get("text") or msg.get("caption") or ""
        cmd = text.split(maxsplit=1)[0].split("@")[0].lower() if text.startswith("/") else ""

        if cmd in ("/start", "/help", "/ayuda"):
            await self.tg.send(chat, help_text())
            return
        if cmd == "/estado":
            await self.cmd_status(chat)
            return
        if cmd == "/cancelar":
            await self.cmd_cancel(chat, msg)
            return

        doc = msg.get("document")
        if doc and (doc.get("file_name", "").lower().endswith(".torrent")
                    or doc.get("mime_type") == "application/x-bittorrent"):
            blob = await self.tg.download_file(doc["file_id"])
            await self.start_job(chat, mid, torrent=blob)
            return

        magnets = MAGNET_RE.findall(text)
        if not magnets:
            await self.tg.send(chat, "Mandame un link <code>magnet:?…</code> o un archivo "
                                     ".torrent. /start para más info.", reply_to=mid)
            return
        for m in dict.fromkeys(magnets):  # dedupe, keep order
            await self.start_job(chat, mid, magnet=m)

    async def start_job(self, chat: int, mid: int, *, magnet: str | None = None,
                        torrent: bytes | None = None) -> None:
        status = await self.tg.send(chat, "⏳ Agregando a qBittorrent…", reply_to=mid)
        sid = status["message_id"]
        tag = f"{config.TAG_PREFIX}{chat}_{mid}_{sid}"
        h = magnet_hash(magnet) if magnet else torrent_hash(torrent)
        try:
            existing = await self.qb.torrents(hashes=h) if h else []
            if existing:
                # qBittorrent silently refuses a duplicate add: hook onto it instead
                await self.qb.add_tag(h, tag)
                await self.tg.edit(chat, sid, "📚 Ya estaba en qBittorrent; te lo mando cuando esté.")
                return
            await self.qb.add(tag=tag, category=config.CATEGORY, save_path=config.SAVE_PATH,
                              magnet=magnet, torrent=torrent)
            for _ in range(10):  # an unparsable magnet is "accepted" and then dropped
                if await self.qb.torrents(tag=tag):
                    await self.tg.edit(chat, sid, "🔎 Agregado. Buscando metadata…")
                    return
                await asyncio.sleep(1)
            await self.tg.edit(chat, sid, "❌ qBittorrent no aceptó el torrent (¿magnet inválido?).")
        except QbitError as exc:
            log.error("add failed: %s", exc)
            await self.tg.edit(chat, sid, f"❌ Error de qBittorrent: {html.escape(str(exc))}")

    async def cmd_status(self, chat: int) -> None:
        lines = []
        for t in await self.qb.torrents():
            if any(parse_tag(tag)[0] == chat for tag in our_tags(t)):
                lines.append(f"• {html.escape(t['name'][:60])} — {t['progress'] * 100:.0f}% "
                             f"({t['state']})")
        await self.tg.send(chat, "\n".join(lines) if lines else "No hay descargas en curso.")

    async def cmd_cancel(self, chat: int, msg: dict) -> None:
        target = (msg.get("reply_to_message") or {}).get("message_id")
        if not target:
            await self.tg.send(chat, "Respondé con /cancelar al mensaje de la descarga.",
                               reply_to=msg["message_id"])
            return
        for t in await self.qb.torrents():
            for tag in our_tags(t):
                c, req, sid = parse_tag(tag)
                if c == chat and target in (req, sid):
                    await self.release(t, tag, purge=True)
                    await self.tg.edit(chat, sid, f"🚫 Cancelado: {html.escape(t['name'])}")
                    return
        await self.tg.send(chat, "No encontré esa descarga (¿ya terminó?).",
                           reply_to=msg["message_id"])

    # --- qBittorrent side -------------------------------------------------
    async def release(self, t: dict, tag: str, purge: bool = False,
                      keep_files: bool = False) -> None:
        """Drop our claim on a torrent; delete it if nothing else wants it.

        Only torrents the bot itself filed under its category are ever deleted:
        one that was already in qBittorrent (a movie, say) just loses the tag.
        `keep_files` downgrades BOOKS_AFTER_SEND=purge to remove: something was
        not sent, and the copy on disk is the only one left.
        """
        h = t["hash"]
        await self.qb.remove_tag(h, tag)
        self.last_edit.pop(tag, None)
        t["tags"] = ",".join(x for x in our_tags(t) if x != tag)  # keep the snapshot honest
        if t["category"] != config.CATEGORY or our_tags(t):
            return
        if purge or config.AFTER_SEND in ("remove", "purge"):
            await self.qb.delete(h, delete_files=purge or (config.AFTER_SEND == "purge"
                                                           and not keep_files))
            self.selection.pop(h, None)

    async def watch(self) -> None:
        while not self._stop.is_set():
            try:
                for t in await self.qb.torrents():
                    if our_tags(t):
                        await self.check(t)
            except QbitError as exc:
                log.warning("watch: %s", exc)
            except Exception:
                log.exception("watch loop error")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=config.POLL_S)
            except asyncio.TimeoutError:
                pass

    async def notify(self, t: dict, text: str, force: bool = False) -> None:
        now = time.time()
        for tag in our_tags(t):
            chat, _, sid = parse_tag(tag)
            when, last = self.last_edit.get(tag, (0.0, ""))
            if text != last and (force or now - when >= config.EDIT_EVERY_S):
                await self.tg.edit(chat, sid, text)
                self.last_edit[tag] = (now, text)

    async def check(self, t: dict) -> None:
        h, name = t["hash"], html.escape(t["name"])
        files = await self.qb.files(h)

        if not files:  # still resolving the magnet
            if time.time() - t["added_on"] > config.METADATA_TIMEOUT_S:
                for tag in our_tags(t):
                    chat, _, sid = parse_tag(tag)
                    await self.tg.edit(chat, sid, "❌ No encontré peers para este magnet "
                                                  f"en {config.METADATA_TIMEOUT_S // 60} min. Lo descarto.")
                    await self.release(t, tag, purge=True)
            return

        if h not in self.selection:
            idx, kind = books.select(files, config.PREFER, config.AUDIO_PREFER,
                                     config.AUDIO_MIN_BYTES)
            self.selection[h] = (idx, kind)
            # Only reshape torrents we filed; a pre-existing one is left alone.
            if t["category"] == config.CATEGORY:
                keep = set(idx)
                skip = [f["index"] for f in files if f["index"] not in keep and f["priority"] != 0]
                if skip:
                    await self.qb.file_priority(h, skip, 0)
                    log.info("%s: skipping %d of %d files", t["name"], len(skip), len(files))
                return  # let qBittorrent recompute progress first
        idx, kind = self.selection[h]

        if t["state"] in BAD_STATES:
            for tag in our_tags(t):
                chat, _, sid = parse_tag(tag)
                await self.tg.edit(chat, sid, f"❌ {name}: qBittorrent reporta «{t['state']}».")
                await self.qb.remove_tag(h, tag)
            return

        by_index = {f["index"]: f for f in files}
        wanted = [by_index[i] for i in idx if i in by_index]
        if t["category"] != config.CATEGORY:  # not ours: only what it already downloads
            wanted = [f for f in wanted if f["priority"] != 0]
        ready = all(f["progress"] >= 1 for f in wanted)
        if not ready:
            size = sum(f["size"] for f in wanted)
            done = sum(f["size"] * f["progress"] for f in wanted)
            pct = 100 * done / size if size else 0
            what = {"books": f"{len(wanted)} libro(s)", "audio": f"audiolibro · {len(wanted)} archivo(s)",
                    "archives": f"{len(wanted)} archivo(s) comprimido(s)",
                    "all": "todo el torrent (no vi libros)"}[kind]
            await self.notify(t, (
                f"⬇️ <b>{name}</b>\n{what} · {books.human(size)}\n"
                f"{pct:.0f}% · ↓ {books.human(t['dlspeed'])}/s · {t['num_seeds']} seeds · "
                f"ETA {fmt_eta(t['eta'])}"))
            return
        if t["state"] == "moving":  # leaving the incomplete dir
            return
        await self.deliver(t, wanted, kind)

    async def deliver(self, t: dict, wanted: list[dict], kind: str) -> None:
        h, name = t["hash"], html.escape(t["name"])
        root = t["save_path"]
        paths = [(f, os.path.join(root, f["name"])) for f in wanted]
        missing = [p for _, p in paths if not os.path.isfile(p)]
        if missing:
            # Just finished: the move out of the incomplete dir may still be running
            first = self.missing_since.setdefault(h, time.time())
            if time.time() - first < 120:
                return
            log.error("%s: not visible here: %s", t["name"], missing[:3])
        self.missing_since.pop(h, None)

        present = [(f, p) for f, p in paths if os.path.isfile(p)]
        tracks = [p for f, p in present if kind == "audio" and books.ext(p) in books.AUDIO]
        docs = [(f, p) for f, p in present if p not in tracks]
        sendable = [(f, p) for f, p in docs if f["size"] <= config.MAX_UPLOAD]
        too_big = [f for f, p in docs if f["size"] > config.MAX_UPLOAD]
        extra = sendable[config.MAX_FILES:]
        sendable = sendable[:config.MAX_FILES]

        for tag in our_tags(t):
            chat, req, sid = parse_tag(tag)
            await self.tg.edit(chat, sid, f"📤 <b>{name}</b>\nSubiendo {len(sendable)} archivo(s)…")
            for f, p in sendable:
                await self.tg.action(chat)
                with open(p, "rb") as fh:
                    blob = fh.read()
                fname = os.path.basename(p)
                try:
                    await self.tg.send_document(chat, fname, blob, reply_to=req,
                                                mime=books.MIME.get(books.ext(fname), "application/octet-stream"))
                except Exception as exc:
                    log.error("upload %s failed: %s", fname, exc)
                    await self.tg.send(chat, f"❌ No pude subir {html.escape(fname)}: {html.escape(str(exc))}")
            parts_sent, failed, left = 0, [], False
            if tracks:
                parts_sent, failed, left = await self.send_audiobook(t, chat, req, sid, tracks)
            sent = f"{len(sendable)} archivo(s)"
            if tracks:
                sent = f"{parts_sent} parte(s) de audio" + (f" y {sent}" if sendable else "")
            notes = [f"✅ <b>{name}</b>: {sent} enviado(s)."]
            if too_big:
                notes.append("Más de 50 MB, quedaron en el servidor (/srv/data/downloads/books):\n"
                             + "\n".join(f"• {html.escape(f['name'])} ({books.human(f['size'])})"
                                         for f in too_big[:10]))
            if extra:
                notes.append(f"El pack tiene {len(extra)} archivo(s) más; quedaron en el servidor.")
            if failed:
                notes.append("No pude mandar (quedaron en el servidor):\n"
                             + "\n".join(f"• {html.escape(x)}" for x in failed[:10]))
            if left:
                notes.append(f"El audiolibro pasa de {config.MAX_AUDIO_PARTS} partes; "
                             "el resto quedó en el servidor.")
            if missing:
                notes.append(f"{len(missing)} archivo(s) no los encontré en disco.")
            await self.tg.edit(chat, sid, "\n\n".join(notes))
            await self.release(t, tag, keep_files=bool(too_big or extra or missing or failed or left))
        log.info("delivered %s (%d files, %d audio tracks)", t["name"], len(sendable), len(tracks))

    async def send_audiobook(self, t: dict, chat: int, req: int, sid: int,
                             tracks: list[str]) -> tuple[int, list[str], bool]:
        """Upload an audiobook as numbered audio parts.
        Returns (parts sent, what could not be sent, whether parts were left over)."""
        name = html.escape(t["name"])
        stem = re.sub(r'[\\/:*?"<>|]+', " ", t["name"]).strip()[:80] or "audiolibro"
        work = os.path.join(config.WORK_DIR, f"audio_{t['hash'][:12]}_{sid}")
        n = sent = 0
        failed: list[str] = []
        left = False
        async with aclosing(audio.parts(tracks, config.AUDIO_PART_BYTES, config.MAX_UPLOAD,
                                        work)) as stream:
            async for part, src in stream:
                if part is None:
                    failed.append(os.path.relpath(src, t["save_path"]))
                    continue
                if n >= config.MAX_AUDIO_PARTS:
                    left = True
                    break
                n += 1
                e = audio.out_ext(audio.ext(part))
                fname = f"{stem} - {n:02d}.{e}"
                await self.tg.edit(chat, sid, f"📤 <b>{name}</b>\nSubiendo audiolibro: parte {n}…")
                await self.tg.action(chat, "upload_voice")
                with open(part, "rb") as fh:
                    blob = fh.read()
                mime = books.MIME.get(e, "application/octet-stream")
                try:
                    if e in audio.PLAYABLE:
                        await self.tg.send_audio(chat, fname, blob, title=f"Parte {n:02d}",
                                                 performer=t["name"], duration=await audio.duration(part),
                                                 reply_to=req, mime=mime)
                    else:
                        await self.tg.send_document(chat, fname, blob, reply_to=req, mime=mime)
                    sent += 1
                except Exception as exc:
                    log.error("upload part %d of %s failed: %s", n, t["name"], exc)
                    failed.append(f"parte {n} ({os.path.basename(src)}…)")
        return sent, failed, left

    # --- lifecycle --------------------------------------------------------
    async def run(self) -> None:
        if not config.ALLOWED_CHAT_IDS:
            log.warning("no BOOKS_ALLOWED_CHAT_IDS / TELEGRAM_CHAT_ID: everyone will be refused")
        await self.qb.login()
        log.info("qBittorrent %s", await self.qb.version())
        await self.qb.ensure_category(config.CATEGORY, config.SAVE_PATH)
        me = await self.tg.me()
        log.info("bot @%s up", me.get("username"))
        await self.tg.set_my_commands(COMMANDS)
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, self._stop.set)
        tasks = [asyncio.create_task(self.poll()), asyncio.create_task(self.watch())]
        await self._stop.wait()
        for task in tasks:
            task.cancel()
        await self.tg.close()
        await self.qb.close()


if __name__ == "__main__":
    asyncio.run(Bot().run())
