"""Minimal async Telegram Bot API client (long polling)."""
import asyncio
import logging

import httpx

log = logging.getLogger("telegram")


class Telegram:
    def __init__(self, token: str) -> None:
        if not token:
            raise RuntimeError("no bot token configured (BOOKS_BOT_TOKEN)")
        self._base = f"https://api.telegram.org/bot{token}"
        self._file_base = f"https://api.telegram.org/file/bot{token}"
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(90.0, connect=15.0))
        self._offset = 0

    async def close(self) -> None:
        await self._client.aclose()

    async def _call(self, method: str, **params):
        r = await self._client.post(f"{self._base}/{method}", json=params)
        data = r.json()
        if not data.get("ok"):
            raise RuntimeError(f"{method} failed: {data.get('description')}")
        return data["result"]

    async def download_file(self, file_id: str) -> bytes:
        """Fetch a file the user sent (Bot API caps downloads at 20 MB)."""
        info = await self._call("getFile", file_id=file_id)
        r = await self._client.get(f"{self._file_base}/{info['file_path']}")
        r.raise_for_status()
        return r.content

    async def me(self) -> dict:
        return await self._call("getMe")

    async def set_my_commands(self, commands: list[tuple[str, str]]) -> None:
        """Publish the command index. Cosmetic, so a failure must not stop the
        bot from starting."""
        try:
            await self._call("setMyCommands", commands=[
                {"command": c, "description": d[:256]} for c, d in commands])
        except (RuntimeError, httpx.HTTPError) as exc:
            log.warning("setMyCommands failed: %s", exc)

    async def get_updates(self, timeout: int = 50) -> list[dict]:
        try:
            updates = await self._call(
                "getUpdates", offset=self._offset, timeout=timeout,
                allowed_updates=["message", "edited_message"],
            )
        except (httpx.ReadTimeout, httpx.ConnectTimeout, httpx.ConnectError) as exc:
            log.debug("poll timeout/network: %s", exc)
            return []
        for u in updates:
            self._offset = max(self._offset, u["update_id"] + 1)
        return updates

    async def send(self, chat_id: int, text: str, reply_to: int | None = None) -> dict:
        kwargs = dict(chat_id=chat_id, text=text, parse_mode="HTML",
                      disable_web_page_preview=True)
        try:
            return await self._call(
                "sendMessage", **kwargs,
                **({"reply_to_message_id": reply_to} if reply_to else {}))
        except RuntimeError as exc:
            # The original message can be gone by the time a queued job runs.
            if reply_to and "replied not found" in str(exc):
                log.info("reply target %s is gone; sending unthreaded", reply_to)
                return await self._call("sendMessage", **kwargs)
            raise

    async def edit(self, chat_id: int, message_id: int, text: str) -> None:
        try:
            await self._call("editMessageText", chat_id=chat_id, message_id=message_id,
                             text=text, parse_mode="HTML", disable_web_page_preview=True)
        except RuntimeError as exc:
            log.debug("edit ignored: %s", exc)

    async def delete(self, chat_id: int, message_id: int) -> None:
        try:
            await self._call("deleteMessage", chat_id=chat_id, message_id=message_id)
        except RuntimeError:
            pass

    async def action(self, chat_id: int, action: str = "upload_document") -> None:
        try:
            await self._call("sendChatAction", chat_id=chat_id, action=action)
        except RuntimeError:
            pass

    async def _upload(self, method: str, field: str, filename: str, blob: bytes, mime: str,
                      data: dict, reply_to: int | None) -> None:
        if reply_to:
            data["reply_to_message_id"] = str(reply_to)
        for attempt in range(1, 5):
            r = await self._client.post(
                f"{self._base}/{method}", data=data,
                files={field: (filename, blob, mime)},
            )
            payload = r.json()
            if payload.get("ok"):
                return
            desc = str(payload.get("description"))
            # Long audiobooks are many uploads in a row: honour flood control
            retry = (payload.get("parameters") or {}).get("retry_after")
            if retry and attempt < 4:
                log.info("%s: flood control, waiting %ss", method, retry)
                await asyncio.sleep(int(retry) + 1)
                continue
            # The original message can be gone by the time a queued job runs.
            if "replied not found" in desc and "reply_to_message_id" in data:
                log.info("reply target %s is gone; sending unthreaded", reply_to)
                data.pop("reply_to_message_id", None)
                continue
            raise RuntimeError(f"{method} failed: {desc}")
        raise RuntimeError(f"{method} failed: still rate-limited")

    async def send_document(self, chat_id: int, filename: str, blob: bytes,
                            caption: str = "", reply_to: int | None = None,
                            mime: str = "application/octet-stream") -> None:
        data = {"chat_id": str(chat_id), "caption": caption[:1024], "parse_mode": "HTML"}
        await self._upload("sendDocument", "document", filename, blob, mime, data, reply_to)

    async def send_audio(self, chat_id: int, filename: str, blob: bytes, *, title: str,
                         performer: str, duration: int = 0, reply_to: int | None = None,
                         mime: str = "audio/mpeg") -> None:
        """A playable audio message (MP3/M4A only, per the Bot API)."""
        data = {"chat_id": str(chat_id), "title": title[:64], "performer": performer[:64]}
        if duration:
            data["duration"] = str(duration)
        await self._upload("sendAudio", "audio", filename, blob, mime, data, reply_to)
