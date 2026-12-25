"""One-time uploads into the WhatsApp outbox, for assistants with no LAN access.

temp_upload_create hands out a URL; `PUT /u/<token>` stores the raw body in the
outbox under stored_name, ready for whatsapp_send_file(path=...). Nothing can be
listed or downloaded. The URL's token is the only credential, so it is one-use,
short-lived, kept only as a hash and must never reach a log (see nginx.conf and
the access-log filter in server.py).

Every file this module creates is recorded in STATE before it exists, so cleanup
survives restarts and never touches files put in the outbox by hand.
"""

import asyncio
import hashlib
import json
import logging
import os
import re
import secrets
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

from fastmcp import FastMCP
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

OUTBOX = Path("/outbox")
STATE = Path("/state/temp_uploads.json")
MAX_BYTES = 60 * 1024 * 1024
MAX_TOTAL = 200 * 1024 * 1024
MAX_TOKENS = 5
UPLOAD_WINDOW = 10 * 60
CLEAN_EVERY = 5 * 60
METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]

log = logging.getLogger("temp-upload")
now = time.time


class TooBig(Exception):
    pass


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds")


def _safe_name(filename: str) -> str:
    """ASCII-safe version of a plain file name; anything path-like is refused."""
    name = filename.strip()
    if ".." in name or "/" in name or "\\" in name:
        raise ValueError("filename must be a plain name, without folders or '..'")
    if any(unicodedata.category(c).startswith("C") for c in name):
        raise ValueError("filename has control characters")
    stem, dot, ext = name.rpartition(".")
    if not stem or not re.fullmatch(r"[A-Za-z0-9]{1,10}", ext):
        raise ValueError("filename needs a name and an extension, e.g. report.pdf")
    stem = unicodedata.normalize("NFKD", stem).encode("ascii", "ignore").decode()
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", stem).strip("_")[:80] or "file"
    return f"{stem}.{ext}"


class Store:
    """Upload records by token hash. status: pending -> uploading -> stored."""

    def __init__(self):
        self.items: dict[str, dict] = json.loads(STATE.read_text()) if STATE.exists() else {}
        # An upload cut by a restart can't resume and its token is spent.
        for h in [h for h, i in self.items.items() if i["status"] == "uploading"]:
            self.drop(h)
        self.clean()
        self.save()

    def save(self) -> None:
        tmp = STATE.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.items))
        tmp.replace(STATE)

    def drop(self, h: str) -> None:
        """Delete the record's files, then the record."""
        name = self.items[h]["stored_name"]
        for f in (OUTBOX / name, OUTBOX / f"{name}.part"):
            f.unlink(missing_ok=True)
        del self.items[h]

    def clean(self) -> None:
        t = now()
        old = [h for h, i in self.items.items()
               if t >= i["delete_at"] or (i["status"] == "pending" and t >= i["upload_expires_at"])]
        for h in old:
            self.drop(h)
        if old:
            self.save()
            log.info("removed %d expired upload(s)", len(old))

    def total(self) -> int:
        return sum(i["bytes"] for i in self.items.values())

    def create(self, filename: str, ttl_minutes: int) -> tuple[str, dict]:
        safe = _safe_name(filename)
        if not 5 <= ttl_minutes <= 120:
            raise ValueError("ttl_minutes must be between 5 and 120")
        self.clean()
        if sum(i["status"] != "stored" for i in self.items.values()) >= MAX_TOKENS:
            raise ValueError(f"already {MAX_TOKENS} upload links in use; try again in a few minutes")
        if self.total() >= MAX_TOTAL:
            raise ValueError("temporary storage is full; try again when older files expire")
        t, token = now(), secrets.token_urlsafe(32)
        delete_at = t + ttl_minutes * 60
        item = {"stored_name": f"{secrets.token_hex(8)}-{safe}", "status": "pending", "bytes": 0,
                "upload_expires_at": min(t + UPLOAD_WINDOW, delete_at), "delete_at": delete_at}
        self.items[hashlib.sha256(token.encode()).hexdigest()] = item
        self.save()
        return token, item

    async def receive(self, request: Request, item: dict) -> str:
        final = OUTBOX / item["stored_name"]
        part = OUTBOX / f"{final.name}.part"
        sha = hashlib.sha256()
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as f:
            owner = OUTBOX.stat()  # so the host user can manage the file
            os.fchown(f.fileno(), owner.st_uid, owner.st_gid)
            async for chunk in request.stream():
                item["bytes"] += len(chunk)
                if item["bytes"] > MAX_BYTES or self.total() > MAX_TOTAL:
                    raise TooBig
                sha.update(chunk)
                f.write(chunk)
        part.rename(final)
        return sha.hexdigest()

    async def upload(self, request: Request) -> Response:
        if request.method != "PUT":
            return Response(status_code=405, headers={"Allow": "PUT"})
        h = hashlib.sha256(request.path_params["token"].encode()).hexdigest()
        item = self.items.get(h)
        if not item or item["status"] != "pending" or now() >= item["upload_expires_at"]:
            return Response(status_code=404)
        item["status"] = "uploading"  # spent, whatever happens next
        self.save()
        done = False
        try:
            length = request.headers.get("content-length", "")
            if length.isdigit() and int(length) > MAX_BYTES:
                raise TooBig
            async with asyncio.timeout(item["delete_at"] - now()):
                digest = await self.receive(request, item)
            item["status"] = "stored"
            done = True
            return JSONResponse({"stored_name": item["stored_name"], "bytes": item["bytes"],
                                 "sha256": digest}, status_code=201)
        except TooBig:
            return Response(status_code=413)
        except (TimeoutError, ClientDisconnect):
            return Response(status_code=404)
        finally:
            if not done and h in self.items:
                self.drop(h)
            self.save()

    async def clean_forever(self) -> None:
        while True:
            try:
                self.clean()
            except Exception:
                log.exception("cleanup failed")
            await asyncio.sleep(CLEAN_EVERY)


def register(mcp: FastMCP) -> dict:
    public = os.environ["TEMP_UPLOAD_URL"].rstrip("/")
    store = Store()

    @mcp.tool()
    async def create(filename: str, ttl_minutes: int = 60) -> dict:
        """Get a one-time URL to upload a local file to the homelab, so it can be sent over WhatsApp
        without a public link. Then: 1) upload it raw with `curl -T <file> "<upload_url>"` (201 returns
        its sha256); 2) call whatsapp_send_file with path=stored_name and filename=the name the
        recipient should see. filename: plain name with extension. ttl_minutes: 5-120, when the file
        is deleted. The URL works once, for up to 10 minutes; if the upload fails, create another.
        The URL is a secret: don't show it. Max 60 MB."""
        token, item = store.create(filename, ttl_minutes)
        return {"upload_url": f"{public}/{token}", "stored_name": item["stored_name"],
                "upload_expires_at": _iso(item["upload_expires_at"]),
                "delete_at": _iso(item["delete_at"]), "max_bytes": MAX_BYTES}

    return {"routes": [Route("/u/{token}", store.upload, methods=METHODS)],
            "background": store.clean_forever}
