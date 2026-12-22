import httpx
from fastmcp import FastMCP

from mcps._arr import ArrClient, gb

SEARCH_TYPES = ("search", "movie", "tvsearch", "music", "book")


def register(mcp: FastMCP) -> None:
    arr = ArrClient("PROWLARR", api_version="v1")

    @mcp.tool()
    async def list_indexers() -> list:
        """Indexers with enabled flag, protocol, privacy and failure status (disabledUntil is set while
        Prowlarr has them backed off after errors)."""
        indexers = await arr.get("/indexer")
        status = {s["indexerId"]: s for s in await arr.get("/indexerstatus")}
        out = []
        for i in sorted(indexers, key=lambda i: i.get("priority", 25)):
            s = status.get(i["id"], {})
            out.append({
                "id": i["id"],
                "name": i.get("name"),
                "enabled": i.get("enable"),
                "protocol": i.get("protocol"),
                "privacy": i.get("privacy"),
                "priority": i.get("priority"),
                "disabledUntil": s.get("disabledTill"),
                "failingSince": s.get("initialFailure"),
                "lastFailure": s.get("mostRecentFailure"),
            })
        return out

    @mcp.tool()
    async def get_health() -> list:
        """Prowlarr health warnings (failing indexers, unreachable apps or download clients, updates)."""
        return [{"type": h.get("type"), "source": h.get("source"), "message": h.get("message")}
                for h in await arr.get("/health")]

    @mcp.tool()
    async def test_indexers() -> list:
        """Test every enabled indexer now and report which ones pass. Takes a while with many indexers."""
        names = {i["id"]: i.get("name") for i in await arr.get("/indexer")}
        try:
            res = await arr.request("POST", "/indexer/testall")
        except httpx.HTTPStatusError as e:
            # Prowlarr answers 400 when any indexer fails, with the per-indexer results in the body.
            if e.response.status_code != 400:
                raise
            res = e.response.json()
        return [{"name": names.get(r.get("id"), r.get("id")), "ok": r.get("isValid"),
                 "errors": [f.get("errorMessage") for f in r.get("validationFailures", [])] or None}
                for r in res]

    @mcp.tool()
    async def search_releases(query: str, type: str = "search", limit: int = 15) -> list:
        """Search all indexers for releases, best seeded first. Read-only: it doesn't download anything
        (use radarr/sonarr to add and grab). type: search | movie | tvsearch | music | book."""
        if type not in SEARCH_TYPES:
            raise ValueError(f"type must be one of {SEARCH_TYPES}")
        res = await arr.get("/search", query=query, type=type, limit=100)
        res.sort(key=lambda r: r.get("seeders") or 0, reverse=True)
        return [{"title": r.get("title"), "indexer": r.get("indexer"), "sizeGB": gb(r.get("size")),
                 "seeders": r.get("seeders"), "leechers": r.get("leechers"),
                 "ageDays": r.get("age"), "protocol": r.get("protocol")}
                for r in res[:limit]]
