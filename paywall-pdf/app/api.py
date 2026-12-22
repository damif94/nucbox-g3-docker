"""Internal HTTP API used by the homelab MCP gateway (mcp/mcp-server/mcps/paywall.py).

Every route except /files needs the X-Api-Key header (PAYWALL_API_KEY). /files
serves the PDFs/EPUBs it generated under an unguessable token, publicly through
mcp-router, and deletes them after FILES_TTL_H hours.
"""
import asyncio
import hmac
import logging
import re
import secrets
import shutil
import time
from pathlib import Path
from urllib.parse import quote, urlparse

from aiohttp import web

import config
from render import RenderError, Renderer
from text import html_to_markdown

log = logging.getLogger("api")

TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{20,}$")


def _host(url: str) -> str:
    return (urlparse(url).hostname or url).removeprefix("www.")


class Api:
    def __init__(self, renderer: Renderer, stats) -> None:
        self.renderer = renderer
        self.stats = stats  # object with .done, .failed, .started, .queue
        self.files = Path(config.FILES_DIR)
        self.runner: web.AppRunner | None = None

    # --- plumbing ----------------------------------------------------------
    @web.middleware
    async def auth(self, request: web.Request, handler):
        if request.path.startswith("/files/") or request.path == "/health":
            return await handler(request)
        given = request.headers.get("X-Api-Key", "")
        if not config.API_KEY or not hmac.compare_digest(given, config.API_KEY):
            return web.json_response({"error": "unauthorized"}, status=401)
        return await handler(request)

    @staticmethod
    async def _body(request: web.Request) -> dict:
        try:
            body = await request.json()
        except Exception:
            raise web.HTTPBadRequest(text='{"error":"JSON body required"}',
                                     content_type="application/json")
        url = (body.get("url") or "").strip()
        if not re.match(r"^https?://", url, re.I):
            raise web.HTTPBadRequest(text='{"error":"url must be http(s)"}',
                                     content_type="application/json")
        body["url"] = url
        return body

    async def start(self) -> None:
        self.files.mkdir(parents=True, exist_ok=True)
        app = web.Application(middlewares=[self.auth], client_max_size=1024 ** 2)
        app.add_routes([
            web.get("/health", self.health),
            web.get("/status", self.status),
            web.post("/article", self.article),
            web.post("/file", self.file),
            web.post("/update-extension", self.update_extension),
            web.get("/files/{token}/{name}", self.download),
        ])
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        await web.TCPSite(self.runner, "0.0.0.0", config.API_PORT).start()
        log.info("HTTP API on :%d (files kept %dh)", config.API_PORT, config.FILES_TTL_H)

    async def stop(self) -> None:
        if self.runner:
            await self.runner.cleanup()

    async def sweeper(self) -> None:
        while True:
            cutoff = time.time() - config.FILES_TTL_H * 3600
            for d in self.files.glob("*"):
                try:
                    if d.is_dir() and d.stat().st_mtime < cutoff:
                        shutil.rmtree(d)
                except OSError:
                    pass
            await asyncio.sleep(1800)

    # --- routes ------------------------------------------------------------
    async def health(self, request: web.Request) -> web.Response:
        return web.json_response({"status": "ok"})

    async def status(self, request: web.Request) -> web.Response:
        up = int(time.time() - self.stats.started)
        return web.json_response({
            "extensionVersion": self.renderer.ext_version,
            "blockingRules": self.renderer.rules,
            "done": self.stats.done,
            "failed": self.stats.failed,
            "telegramEnabled": config.TELEGRAM_ENABLED,
            "uptimeMin": up // 60,
            "defaultPage": config.PDF_PAGE,
            "pageSizes": config.PAGE_NAMES,
            "filesKeptHours": config.FILES_TTL_H,
        })

    async def article(self, request: web.Request) -> web.Response:
        body = await self._body(request)
        url = body["url"]
        try:
            engine, art = await self.renderer.extract(url)
        except RenderError as exc:
            self.stats.failed += 1
            return web.json_response({"error": str(exc), "site": _host(url)}, status=422)
        self.stats.done += 1
        return web.json_response({
            "title": art.get("title") or _host(url),
            "site": art.get("siteName") or _host(url),
            "byline": art.get("byline") or None,
            "published": art.get("published") or None,
            "lang": art.get("lang") or None,
            "engine": engine,
            "chars": art.get("chars"),
            "url": url,
            "text": html_to_markdown(art.get("content") or ""),
        })

    async def file(self, request: web.Request) -> web.Response:
        body = await self._body(request)
        url = body["url"]
        raw = bool(body.get("raw"))
        fmt = "pdf" if raw else (body.get("format") or config.DEFAULT_FORMAT).lower()
        if fmt not in ("pdf", "epub"):
            return web.json_response({"error": "format must be pdf or epub"}, status=400)
        page = None
        if body.get("page") and fmt == "pdf":
            try:
                page = config.page_profile(str(body["page"]).lower())
            except KeyError:
                return web.json_response(
                    {"error": f"unknown page size; have: {config.PAGE_NAMES}"}, status=400)
        try:
            res = await self.renderer.render(url, raw=raw, fmt=fmt, page=page)
        except RenderError as exc:
            self.stats.failed += 1
            return web.json_response({"error": str(exc), "site": _host(url)}, status=422)
        token = secrets.token_urlsafe(24)
        folder = self.files / token
        folder.mkdir(parents=True)
        (folder / res.filename).write_bytes(res.data)
        self.stats.done += 1
        return web.json_response({
            "title": res.title,
            "engine": res.engine,
            "format": res.fmt,
            "page": res.page or None,
            "filename": res.filename,
            "sizeKB": len(res.data) // 1024,
            "link": f"{config.FILES_BASE_URL.rstrip('/')}/{token}/{quote(res.filename)}",
            "expiresInHours": config.FILES_TTL_H,
        })

    async def update_extension(self, request: web.Request) -> web.Response:
        await self.renderer.restart(force_extension_update=True)
        return web.json_response({"extensionVersion": self.renderer.ext_version,
                                  "blockingRules": self.renderer.rules})

    async def download(self, request: web.Request) -> web.StreamResponse:
        token, name = request.match_info["token"], request.match_info["name"]
        if not TOKEN_RE.match(token) or "/" in name or name.startswith("."):
            raise web.HTTPNotFound()
        path = self.files / token / name
        if not path.is_file():
            raise web.HTTPNotFound()
        mime = "application/pdf" if name.endswith(".pdf") else "application/epub+zip"
        return web.FileResponse(path, headers={
            "Content-Type": mime,
            "Content-Disposition": f"inline; filename*=UTF-8''{quote(name)}",
            "Cache-Control": "private, no-store",
            "X-Robots-Tag": "noindex",
        })
