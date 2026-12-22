from urllib.parse import quote

import httpx
from fastmcp import FastMCP

from mcps._arr import ArrClient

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
            res = await arr.request("POST", "/indexer/testall", timeout=150.0)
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
        return [{"title": r.get("title"), "indexer": r.get("indexer"),
                 "sizeMB": round((r.get("size") or 0) / 1e6, 1),
                 "seeders": r.get("seeders"), "leechers": r.get("leechers"),
                 "ageDays": r.get("age"), "protocol": r.get("protocol"),
                 "magnet": _magnet(r)}
                for r in res[:limit]]

    def _magnet(r: dict) -> str | None:
        """Magnet built from the info hash. Prowlarr's own magnetUrl/downloadUrl are proxy links that
        embed Prowlarr's API key, so they must never be returned to the client."""
        h = r.get("infoHash")
        if not h:
            return None
        return f"magnet:?xt=urn:btih:{h}&dn={quote(r.get('title') or '')}"

    async def _schema() -> list[dict]:
        return await arr.get("/indexer/schema")

    def _categories(definition: dict) -> list[str]:
        caps = definition.get("capabilities") or {}
        return sorted({c.get("name") for c in caps.get("categories", []) if c.get("name")})

    @mcp.tool()
    async def find_indexer_definitions(query: str | None = None, category: str | None = None,
                                       public_only: bool = True, limit: int = 40) -> list:
        """Indexers Prowlarr can add (its built-in definitions), filtered by name substring and/or category
        (e.g. Books, Movies, TV, Audio, Anime). Shows which are already added."""
        added = {i.get("definitionName") for i in await arr.get("/indexer")}
        out = []
        for d in await _schema():
            if public_only and d.get("privacy") != "public":
                continue
            if query and query.lower() not in (d.get("name") or "").lower():
                continue
            cats = _categories(d)
            if category and not any(category.lower() in c.lower() for c in cats):
                continue
            out.append({"name": d.get("name"), "privacy": d.get("privacy"), "protocol": d.get("protocol"),
                        "language": d.get("language"), "urls": d.get("indexerUrls"),
                        "alreadyAdded": d.get("definitionName") in added,
                        "description": (d.get("description") or "")[:120]})
        return sorted(out, key=lambda d: d["name"].lower())[:limit]

    @mcp.tool()
    async def add_indexer(name: str) -> dict:
        """Add a public indexer by its exact definition name (from find_indexer_definitions), with default
        settings. Prowlarr tests it before saving, so a site that is down or behind Cloudflare is rejected.
        Private indexers need credentials and must be added in the Prowlarr UI."""
        definition = next((d for d in await _schema() if (d.get("name") or "").lower() == name.lower()), None)
        if definition is None:
            raise ValueError(f"no indexer definition named {name!r}; use find_indexer_definitions")
        if definition.get("privacy") != "public":
            raise ValueError(f"{definition['name']} is {definition.get('privacy')}: add it in the Prowlarr UI "
                             "with your account credentials")
        existing = next((i for i in await arr.get("/indexer")
                         if i.get("definitionName") == definition.get("definitionName")), None)
        if existing:
            return {"alreadyAdded": True, "id": existing["id"], "name": existing.get("name")}
        profiles = await arr.get("/appprofile")
        definition.update({"enable": True, "appProfileId": profiles[0]["id"] if profiles else 1,
                           "priority": 25, "tags": []})
        try:
            # Prowlarr runs a live test search before saving; slow sites need more than the default 30s.
            created = await arr.request("POST", "/indexer", timeout=150.0, json=definition)
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 400:
                errors = [f.get("errorMessage") for f in e.response.json()]
                return {"added": False, "name": definition["name"], "errors": errors}
            raise
        return {"added": True, "id": created.get("id"), "name": created.get("name"),
                "categories": _categories(created)}
