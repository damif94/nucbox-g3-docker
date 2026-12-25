"""WhatsApp through Evolution API: look up contacts and groups, send text and files.

Only the accounts in WHATSAPP_INSTANCES can be used (the first one is the
default). Evolution also holds other people's accounts, and its API key opens
all of them, so the limit is enforced here.
"""

import base64
import binascii
import mimetypes
import os
import re
import unicodedata
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

import httpx
from fastmcp import FastMCP

OUTBOX = Path("/outbox")  # read-only mount, see docker-compose.yml
MAX_BYTES = 60 * 1024 * 1024
COUNTRY = "598"  # for numbers written the local way (099 123 456)
JID = re.compile(r"^[\d-]+@(s\.whatsapp\.net|g\.us|lid)$")
KINDS = ("auto", "image", "video", "audio", "document", "voice")


def _fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).lower()


def _recipient(to: str) -> str:
    """A JID as is, or a phone number as digits with country code. Names are refused."""
    to = to.strip()
    if JID.match(to):
        return to
    if not re.fullmatch(r"\+?[\d\s().-]+", to):
        raise ValueError(f"{to!r} is not a phone number or chat id; look the name up with find_contact")
    digits = re.sub(r"\D", "", to)
    if to.startswith("+"):
        pass
    elif digits.startswith("00"):
        digits = digits[2:]
    elif re.fullmatch(r"0?9\d{7}", digits):
        digits = COUNTRY + digits.lstrip("0")
    if not 10 <= len(digits) <= 15 or digits.startswith("0"):
        raise ValueError(f"{to!r} is not a full phone number; include the country code (e.g. +598...)")
    return digits


def _kind(mime: str) -> str:
    if mime in ("image/jpeg", "image/png"):
        return "image"
    if mime == "video/mp4":
        return "video"
    if mime in ("audio/mpeg", "audio/mp4", "audio/ogg", "audio/aac"):
        return "audio"
    return "document"


def register(mcp: FastMCP) -> None:
    base = os.environ["EVOLUTION_URL"].rstrip("/")
    key = os.environ["EVOLUTION_API_KEY"]
    allowed = [i.strip() for i in os.environ["WHATSAPP_INSTANCES"].split(",") if i.strip()]
    if not key or not allowed:
        raise RuntimeError("EVOLUTION_API_KEY and WHATSAPP_INSTANCES must not be empty")

    def pick(account: str | None) -> str:
        if account is None:
            return allowed[0]
        for name in allowed:
            if name.lower() == account.lower():
                return name
        raise ValueError(f"account must be one of {allowed}")

    async def call(method: str, path: str, account: str, body: dict | None = None,
                   timeout: float = 30.0):
        async with httpx.AsyncClient(timeout=timeout) as c:
            r = await c.request(method, f"{base}{path}/{quote(account)}", json=body,
                                headers={"apikey": key})
        if r.is_error:
            raise RuntimeError(f"Evolution API answered {r.status_code}: {r.text[:400]}")
        return r.json()

    # Status is normally PENDING here: delivery receipts arrive later, over the websocket.
    async def send(path: str, account: str, body: dict, timeout: float) -> dict:
        try:
            d = await call("POST", path, account, body, timeout)
        except httpx.ReadTimeout:
            return {"accepted": "unknown", "warning": "No answer in time; it may have been sent anyway. "
                    "Do not retry before the user checks the chat."}
        k = d.get("key", {})
        return {"accepted": True, "account": account, "to": k.get("remoteJid"),
                "messageId": k.get("id"), "status": d.get("status")}

    @mcp.tool()
    async def status() -> list:
        """WhatsApp accounts this server can send from, and whether each is connected (state=open).
        The first one is the default."""
        out = []
        for name in allowed:
            d = await call("GET", "/instance/connectionState", name)
            out.append({"account": name, "state": d.get("instance", {}).get("state")})
        return out

    @mcp.tool()
    async def find_contact(query: str, account: str | None = None, limit: int = 20) -> dict:
        """Find people and groups by name (accents ignored, every word must match) or by part of the
        number. Returns the `id` to pass as `to` when sending. Names are the ones people chose in
        WhatsApp, not the user's address book, so they can be missing, repeated or misleading: if
        more than one could be the person, ask the user which. One person may appear twice, with a
        phone id and an @lid id; prefer the phone one."""
        words = _fold(query).split()
        digits = re.sub(r"\D", "", query)
        if not words:
            raise ValueError("query is empty")
        by_number = len(digits) >= 5 and re.fullmatch(r"[+\d\s().-]+", query.strip())
        if by_number:
            digits = digits.lstrip("0")
        hits = []
        for c in await call("POST", "/chat/findContacts", pick(account), {"where": {}}):
            jid, name = c.get("remoteJid") or "", c.get("pushName") or ""
            if not JID.match(jid):
                continue
            if by_number:
                ok = not jid.endswith("@lid") and digits in jid.split("@")[0]
            else:
                ok = all(w in _fold(name) for w in words)
            if ok:
                kind = "group" if jid.endswith("@g.us") else "person"
                hits.append({"id": jid, "name": name or None, "type": kind})
        hits.sort(key=lambda h: (h["type"] == "group", h["id"].endswith("@lid"), _fold(h["name"] or "")))
        return {"total": len(hits), "matches": hits[:limit]}

    @mcp.tool()
    async def send_text(to: str, text: str, account: str | None = None) -> dict:
        """Send a WhatsApp text from the user's own account. It is delivered at once to a real person,
        so send only what the user asked for, to the recipient they meant. to: phone number with
        country code (Uruguayan 09x numbers also work) or an id from find_contact. WhatsApp formatting
        works: *bold*, _italic_, ~strike~.
        accepted=true means WhatsApp took the message; it is not proof of delivery."""
        if not text.strip():
            raise ValueError("text is empty")
        return await send("/message/sendText", pick(account),
                          {"number": _recipient(to), "text": text}, 60.0)

    @mcp.tool()
    async def send_file(to: str, url: str | None = None, path: str | None = None,
                        content_base64: str | None = None, filename: str | None = None,
                        caption: str | None = None, kind: str = "auto",
                        account: str | None = None) -> dict:
        """Send a file (photo, video, audio, PDF, any document) over WhatsApp, with an optional caption.
        Same care as send_text: it reaches a real person at once. Give exactly one source:
        - url: a direct http(s) download link (e.g. the one from paywall_make_file).
        - path: a file inside the server's outbox. On the homelab box, copy it to
          /srv/data/whatsapp-outbox/ first and pass its name.
        - content_base64: the bytes, for small files; needs filename.
        filename: name the recipient sees, with extension (it also decides the type).
        kind: auto | image | video | audio | document | voice. Use document to send a photo or video
        uncompressed, voice for a voice note. Audio takes no caption. Max 60 MB for path/base64."""
        if sum(x is not None for x in (url, path, content_base64)) != 1:
            raise ValueError("give exactly one of url, path, content_base64")
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {KINDS}")
        name, number = pick(account), _recipient(to)

        if url is not None:
            parts = urlparse(url)
            if parts.scheme not in ("http", "https") or not parts.hostname:
                raise ValueError("url must be http(s)")
            media, filename = url, filename or Path(unquote(parts.path)).name or "file"
        elif path is not None:
            f = (OUTBOX / path.removeprefix("/srv/data/whatsapp-outbox/")).resolve()
            if not f.is_relative_to(OUTBOX) or not f.is_file():
                raise ValueError("no such file in the outbox (/srv/data/whatsapp-outbox on the host)")
            if f.stat().st_size > MAX_BYTES:
                raise ValueError("file is over 60 MB")
            media, filename = base64.b64encode(f.read_bytes()).decode(), filename or f.name
        else:
            if not filename:
                raise ValueError("content_base64 needs filename")
            media = re.sub(r"\s", "", content_base64.split(",", 1)[-1])
            try:
                size = len(base64.b64decode(media, validate=True))
            except binascii.Error as e:
                raise ValueError(f"content_base64 is not valid base64: {e}") from None
            if not 0 < size <= MAX_BYTES:
                raise ValueError("file is empty or over 60 MB")

        mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        if kind == "auto":
            kind = _kind(mime)
        if caption and kind in ("audio", "voice"):
            raise ValueError("audio can't carry a caption; send the text separately")
        if kind == "voice":
            return await send("/message/sendWhatsAppAudio", name,
                              {"number": number, "audio": media}, 180.0)
        body = {"number": number, "mediatype": kind, "mimetype": mime, "media": media,
                "fileName": filename}
        if caption:
            body["caption"] = caption
        return await send("/message/sendMedia", name, body, 180.0)
