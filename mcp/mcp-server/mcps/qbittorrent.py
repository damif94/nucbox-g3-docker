import os

import httpx
from fastmcp import FastMCP

STATES = ("all", "downloading", "seeding", "completed", "paused", "stopped", "active",
          "inactive", "stalled", "errored")


def _torrent(t: dict) -> dict:
    eta = t.get("eta")
    return {
        "hash": t.get("hash"),
        "name": t.get("name"),
        "state": t.get("state"),
        "progress": f'{t.get("progress", 0) * 100:.1f}%',
        "sizeGB": round(t.get("size", 0) / 1e9, 2),
        "downMBs": round(t.get("dlspeed", 0) / 1e6, 2),
        "upMBs": round(t.get("upspeed", 0) / 1e6, 2),
        "etaMin": eta // 60 if eta is not None and eta < 8640000 else None,
        "seeds": t.get("num_seeds"),
        "peers": t.get("num_leechs"),
        "ratio": round(t.get("ratio", 0), 2),
        "category": t.get("category") or None,
        "addedOn": t.get("added_on"),
    }


class Qbit:
    """qBittorrent Web API v2 client with cookie login that re-authenticates on 403."""

    def __init__(self):
        self.url = os.environ["QBIT_URL"].rstrip("/")
        self.user = os.environ["QBIT_USERNAME"]
        self.password = os.environ["QBIT_PASSWORD"]
        self.client: httpx.AsyncClient | None = None

    async def _login(self) -> None:
        if self.client is None:
            # Referer is required by qBittorrent's CSRF protection.
            self.client = httpx.AsyncClient(base_url=self.url, timeout=30.0,
                                            headers={"Referer": self.url})
        r = await self.client.post("/api/v2/auth/login",
                                   data={"username": self.user, "password": self.password})
        r.raise_for_status()
        # v4 answers 200 "Ok." with cookie SID; v5 answers 204 with no body and cookie
        # QBT_SID_<port>. Bad credentials give "Fails." and no session cookie.
        if r.text.strip() == "Fails." or not any("SID" in c.name for c in self.client.cookies.jar):
            raise RuntimeError("qBittorrent login failed (check QBIT_USERNAME / QBIT_PASSWORD)")

    async def request(self, method: str, path: str, **kw) -> httpx.Response:
        if self.client is None:
            await self._login()
        r = await self.client.request(method, "/api/v2" + path, **kw)
        if r.status_code == 403:  # session expired
            await self._login()
            r = await self.client.request(method, "/api/v2" + path, **kw)
        return r

    async def get(self, path: str, **params):
        r = await self.request("GET", path, params={k: v for k, v in params.items() if v is not None})
        r.raise_for_status()
        return r.json()

    async def post(self, path: str, data: dict) -> httpx.Response:
        r = await self.request("POST", path, data=data)
        r.raise_for_status()
        return r


def register(mcp: FastMCP) -> None:
    qb = Qbit()

    async def _find(hashes: list[str]) -> list[dict]:
        return await qb.get("/torrents/info", hashes="|".join(hashes))

    async def _pause_resume(hashes: list[str], new: str, old: str) -> None:
        # qBittorrent 5.x renamed pause/resume to stop/start; try the new name first.
        try:
            await qb.post(f"/torrents/{new}", {"hashes": "|".join(hashes)})
        except httpx.HTTPStatusError as e:
            if e.response.status_code != 404:
                raise
            await qb.post(f"/torrents/{old}", {"hashes": "|".join(hashes)})

    @mcp.tool()
    async def list_torrents(state: str = "all", category: str | None = None,
                            query: str | None = None, limit: int = 50) -> list:
        """List torrents, newest first. state: all | downloading | seeding | completed | stopped | active |
        inactive | stalled | errored. category: e.g. radarr / tv-sonarr. query filters by name substring."""
        if state not in STATES:
            raise ValueError(f"state must be one of {STATES}")
        if state == "paused":
            state = "stopped"
        ts = await qb.get("/torrents/info", filter=state, category=category,
                          sort="added_on", reverse="true")
        if query:
            ts = [t for t in ts if query.lower() in t.get("name", "").lower()]
        return [_torrent(t) for t in ts[:limit]]

    @mcp.tool()
    async def transfer_info() -> dict:
        """Global download/upload speed, totals for this session and connection status."""
        i = await qb.get("/transfer/info")
        return {
            "downMBs": round(i.get("dl_info_speed", 0) / 1e6, 2),
            "upMBs": round(i.get("up_info_speed", 0) / 1e6, 2),
            "downloadedGB": round(i.get("dl_info_data", 0) / 1e9, 2),
            "uploadedGB": round(i.get("up_info_data", 0) / 1e9, 2),
            "connection": i.get("connection_status"),
            "dhtNodes": i.get("dht_nodes"),
        }

    @mcp.tool()
    async def torrent_files(hash: str) -> list:
        """Files inside a torrent with size and progress."""
        files = await qb.get("/torrents/files", hash=hash)
        return [{"name": f.get("name"), "sizeGB": round(f.get("size", 0) / 1e9, 2),
                 "progress": f'{f.get("progress", 0) * 100:.0f}%'} for f in files]

    @mcp.tool()
    async def pause_torrents(hashes: list[str]) -> list:
        """Pause (stop) torrents by hash."""
        await _pause_resume(hashes, "stop", "pause")
        return [_torrent(t) for t in await _find(hashes)]

    @mcp.tool()
    async def resume_torrents(hashes: list[str]) -> list:
        """Resume (start) torrents by hash."""
        await _pause_resume(hashes, "start", "resume")
        return [_torrent(t) for t in await _find(hashes)]

    @mcp.tool()
    async def delete_torrents(hashes: list[str], delete_files: bool = False, confirm: bool = False) -> dict:
        """Remove torrents by hash. delete_files=True also deletes the downloaded data from disk.
        Destructive: the first call (confirm=False) only returns what would be removed. Show that to the
        user, and call again with confirm=True only after they explicitly approve."""
        targets = [_torrent(t) for t in await _find(hashes)]
        if not targets:
            return {"error": "no torrent matches those hashes"}
        if not confirm:
            return {"wouldRemove": targets, "deleteFiles": delete_files,
                    "next": "Ask the user to approve, then call again with confirm=true."}
        await qb.post("/torrents/delete", {"hashes": "|".join(t["hash"] for t in targets),
                                           "deleteFiles": str(delete_files).lower()})
        return {"removed": [t["name"] for t in targets], "deletedFiles": delete_files}
