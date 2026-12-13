"""Minimal async qBittorrent WebUI API (v2) client."""
import base64
import logging
import re

import httpx

log = logging.getLogger("qbit")

BTIH_RE = re.compile(r"xt=urn:btih:([0-9a-z]+)", re.I)


def magnet_hash(magnet: str) -> str | None:
    """v1 info-hash of a magnet as lowercase hex (qBittorrent's `hash`)."""
    m = BTIH_RE.search(magnet)
    if not m:
        return None
    h = m.group(1)
    if len(h) == 40:
        return h.lower()
    if len(h) == 32:  # base32 form
        try:
            return base64.b32decode(h.upper()).hex()
        except ValueError:
            return None
    return None


def torrent_hash(blob: bytes) -> str | None:
    """v1 info-hash of a .torrent file: sha1 of the bencoded `info` dict."""
    import hashlib

    def skip(i: int) -> int:
        c = blob[i:i + 1]
        if c == b"i":
            return blob.index(b"e", i) + 1
        if c in (b"l", b"d"):
            i += 1
            while blob[i:i + 1] != b"e":
                i = skip(i)
            return i + 1
        colon = blob.index(b":", i)
        return colon + 1 + int(blob[i:colon])

    try:
        if blob[:1] != b"d":
            return None
        i = 1
        while blob[i:i + 1] != b"e":
            key_end = skip(i)
            key = blob[blob.index(b":", i) + 1:key_end]
            val_end = skip(key_end)
            if key == b"info":
                return hashlib.sha1(blob[key_end:val_end]).hexdigest()
            i = val_end
    except (ValueError, IndexError):
        pass
    return None


class QbitError(RuntimeError):
    pass


class Qbit:
    def __init__(self, url: str, username: str, password: str) -> None:
        self._url = url.rstrip("/") + "/api/v2"
        self._user, self._pass = username, password
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=10.0))

    async def close(self) -> None:
        await self._client.aclose()

    async def login(self) -> None:
        r = await self._client.post(f"{self._url}/auth/login",
                                    data={"username": self._user, "password": self._pass})
        # 4.x answers 200 "Ok." / "Fails."; 5.x answers 204 on success
        ok = r.status_code == 204 or (r.status_code == 200 and r.text.strip() == "Ok.")
        if not ok or not any("SID" in c for c in r.cookies):  # SID (4.x) or QBT_SID_<port> (5.x)
            raise QbitError(f"login failed ({r.status_code}: {r.text.strip()[:80]})")
        log.info("logged in to qBittorrent")

    async def _req(self, method: str, path: str, **kw) -> httpx.Response:
        for attempt in (1, 2):
            r = await self._client.request(method, f"{self._url}/{path}", **kw)
            if r.status_code == 403 and attempt == 1:  # session expired
                await self.login()
                continue
            if r.status_code >= 400:
                raise QbitError(f"{path} → HTTP {r.status_code}: {r.text.strip()[:120]}")
            return r
        raise AssertionError("unreachable")

    async def version(self) -> str:
        return (await self._req("GET", "app/version")).text

    async def ensure_category(self, name: str, save_path: str) -> None:
        try:
            await self._req("POST", "torrents/createCategory",
                            data={"category": name, "savePath": save_path})
        except QbitError as exc:  # 409 = already exists
            log.debug("createCategory: %s", exc)

    async def add(self, *, tag: str, category: str, save_path: str,
                  magnet: str | None = None, torrent: bytes | None = None) -> None:
        data = {"category": category, "tags": tag, "savepath": save_path,
                "autoTMM": "false"}
        if magnet:
            await self._req("POST", "torrents/add", data={**data, "urls": magnet})
        else:
            await self._req("POST", "torrents/add", data=data,
                            files={"torrents": ("file.torrent", torrent,
                                                "application/x-bittorrent")})

    async def torrents(self, **filters) -> list[dict]:
        return (await self._req("GET", "torrents/info", params=filters)).json()

    async def files(self, h: str) -> list[dict]:
        return (await self._req("GET", "torrents/files", params={"hash": h})).json()

    async def file_priority(self, h: str, ids: list[int], priority: int) -> None:
        for i in range(0, len(ids), 500):  # keep the form body reasonable
            await self._req("POST", "torrents/filePrio", data={
                "hash": h, "id": "|".join(map(str, ids[i:i + 500])),
                "priority": str(priority)})

    async def add_tag(self, h: str, tag: str) -> None:
        await self._req("POST", "torrents/addTags", data={"hashes": h, "tags": tag})

    async def remove_tag(self, h: str, tag: str) -> None:
        await self._req("POST", "torrents/removeTags", data={"hashes": h, "tags": tag})
        try:  # drop the now-unused tag from qBittorrent's tag list too
            await self._req("POST", "torrents/deleteTags", data={"tags": tag})
        except QbitError:
            pass

    async def delete(self, h: str, delete_files: bool) -> None:
        await self._req("POST", "torrents/delete", data={
            "hashes": h, "deleteFiles": "true" if delete_files else "false"})
