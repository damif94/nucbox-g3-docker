"""Shared helpers for the Servarr modules (Radarr, Sonarr). Not an MCP itself:
the leading underscore keeps server.py from mounting it."""

import collections
import os

import httpx


class ArrClient:
    """Thin async client for a Servarr API (v3 for Radarr/Sonarr, v1 for Prowlarr),
    configured from <PREFIX>_URL / <PREFIX>_API_KEY."""

    def __init__(self, prefix: str, api_version: str = "v3"):
        self.base = os.environ[f"{prefix}_URL"].rstrip("/") + f"/api/{api_version}"
        self.key = os.environ[f"{prefix}_API_KEY"]
        self.default_profile = os.environ.get(f"{prefix}_DEFAULT_PROFILE")

    async def request(self, method: str, path: str, timeout: float = 30.0, **kw):
        async with httpx.AsyncClient(timeout=timeout) as c:
            r = await c.request(method, self.base + path, headers={"X-Api-Key": self.key}, **kw)
            r.raise_for_status()
            return r.json() if r.content else None

    async def get(self, path: str, **params):
        return await self.request("GET", path, params={k: v for k, v in params.items() if v is not None})

    async def post(self, path: str, body: dict):
        return await self.request("POST", path, json=body)

    async def command(self, name: str, **body) -> dict:
        res = await self.post("/command", {"name": name, **body})
        return {"command": name, "id": res.get("id"), "status": res.get("status")}

    async def profiles(self) -> list[dict]:
        return [{"id": p["id"], "name": p["name"]} for p in await self.get("/qualityprofile")]

    async def resolve_profile(self, wanted: str | int | None, library: list[dict]) -> int:
        """Profile id from a name or id; default: <PREFIX>_DEFAULT_PROFILE, else the one most used in the library."""
        wanted = wanted if wanted not in (None, "") else self.default_profile
        profiles = await self.profiles()
        if wanted not in (None, ""):
            for p in profiles:
                if str(p["id"]) == str(wanted) or p["name"].lower() == str(wanted).lower():
                    return p["id"]
            raise ValueError(f"unknown quality profile {wanted!r}; available: {[p['name'] for p in profiles]}")
        used = collections.Counter(x["qualityProfileId"] for x in library)
        return used.most_common(1)[0][0] if used else profiles[0]["id"]

    async def root_folder(self) -> str:
        folders = await self.get("/rootfolder")
        if not folders:
            raise ValueError("no root folder configured")
        return folders[0]["path"]

    async def queue(self, include: dict) -> list[dict]:
        data = await self.get("/queue", pageSize=100, **include)
        out = []
        for q in data.get("records", []):
            size = q.get("size") or 0
            left = q.get("sizeleft") or 0
            out.append({
                "id": q.get("id"),
                "title": q.get("title"),
                "status": q.get("status"),
                "state": q.get("trackedDownloadState"),
                "progress": f"{(1 - left / size) * 100:.0f}%" if size else None,
                "timeleft": q.get("timeleft"),
                "client": q.get("downloadClient"),
                "warnings": [m for s in q.get("statusMessages", []) for m in s.get("messages", [])] or None,
                **{k: q[k] for k in ("movieId", "seriesId", "episodeId") if k in q},
            })
        return out


def gb(size: int | None) -> float | None:
    return round(size / 1e9, 2) if size else None
