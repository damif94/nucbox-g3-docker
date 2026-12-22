"""Paywalled articles via the paywall-pdf service (headless Chromium + Bypass
Paywalls Clean). That service also runs a Telegram bot; both share one browser,
so jobs run one at a time and can take up to ~3 minutes."""

import os

import httpx
from fastmcp import FastMCP

# paywall-pdf cancels a job after 180s; leave room for the queue ahead of it.
TIMEOUT = 300.0
MAX_TEXT_CHARS = 60_000


def register(mcp: FastMCP) -> None:
    base = os.environ["PAYWALL_URL"].rstrip("/")
    key = os.environ["PAYWALL_API_KEY"]

    async def call(method: str, path: str, body: dict | None = None) -> dict:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            r = await c.request(method, base + path, json=body, headers={"X-Api-Key": key})
        if r.status_code == 422:  # the site couldn't be read: an answer, not a crash
            return {"ok": False, **r.json()}
        r.raise_for_status()
        return {"ok": True, **r.json()}

    @mcp.tool()
    async def read_article(url: str) -> dict:
        """Fetch an article behind a paywall (or a page that blocks bots) and return its clean text
        as Markdown, with title, site, byline and date. Use this to read, summarize or translate it.
        Takes 10-60s. `engine` says how it was recovered (bpc = paywall extension, static = plain
        HTML, archive = archive.today copy). On failure returns ok=false with the reason."""
        data = await call("POST", "/article", {"url": url})
        text = data.get("text")
        if text and len(text) > MAX_TEXT_CHARS:
            data["text"] = text[:MAX_TEXT_CHARS]
            data["truncated"] = f"text cut at {MAX_TEXT_CHARS} of {len(text)} characters"
        return data

    @mcp.tool()
    async def make_file(url: str, format: str = "pdf", page_size: str | None = None,
                        raw: bool = False) -> dict:
        """Turn an article into a clean PDF or EPUB and return a download link (valid 24h) to give
        the user. format: pdf | epub. page_size (PDF only): iphone (default, phone screen), a4, a5,
        a6, letter, legal. raw=True prints the page as it looks instead of the cleaned article.
        If read_article was just called for the same URL, the page isn't loaded again."""
        body = {"url": url, "format": format, "raw": raw}
        if page_size:
            body["page"] = page_size
        return await call("POST", "/file", body)

    @mcp.tool()
    async def status() -> dict:
        """paywall-pdf service status: Bypass Paywalls Clean version and active rules, jobs done and
        failed, whether the Telegram bot is on, page sizes available."""
        return await call("GET", "/status")

    @mcp.tool()
    async def update_extension() -> dict:
        """Download the latest Bypass Paywalls Clean and restart the browser. Use when sites that
        used to work start failing; it already updates itself weekly. Takes ~30s."""
        return await call("POST", "/update-extension")
