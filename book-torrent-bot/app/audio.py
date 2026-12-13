"""Audiobooks: turn a torrent's audio files into Telegram-sized parts.

The Bot API caps an upload at 50 MB, and audiobooks come either as one big
file (an m4b of several hundred MB) or as dozens of small chapters. So, in
chapter order:

- a file over the limit is cut into time segments,
- consecutive small files are joined until a part is near the limit,

both with `ffmpeg -c copy` (no re-encoding: fast and lossless). Parts are
produced one group at a time, so at most one group sits in the work dir.
"""
import asyncio
import json
import logging
import math
import os
import re
import shutil
from typing import AsyncIterator

log = logging.getLogger("audio")

# sendAudio only plays MP3 and M4A (an m4b is the same container); the rest go as documents
PLAYABLE = {"mp3", "m4a", "m4b"}
DIGITS = re.compile(r"(\d+)")


def ext(path: str) -> str:
    return path.rsplit(".", 1)[-1].lower() if "." in os.path.basename(path) else ""


def out_ext(e: str) -> str:
    return "m4a" if e in ("m4b", "m4a") else e


def natural_key(path: str) -> list:
    """'Chapter 2' before 'Chapter 10'."""
    return [int(p) if p.isdigit() else p for p in DIGITS.split(path.lower())]


def plan(paths: list[str], limit: int) -> list[tuple[str, list[str]]]:
    """Group files, in chapter order, into ("split", [big]) / ("join", [small…])."""
    groups: list[tuple[str, list[str]]] = []
    cur: list[str] = []
    cur_size = 0
    for p in sorted(paths, key=natural_key):
        size = os.path.getsize(p)
        if cur and (size > limit or cur_size + size > limit or ext(p) != ext(cur[0])):
            groups.append(("join", cur))
            cur, cur_size = [], 0
        if size > limit:
            groups.append(("split", [p]))
            continue
        cur.append(p)
        cur_size += size
    if cur:
        groups.append(("join", cur))
    return groups


async def _run(*args: str) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, err = await proc.communicate()
    if proc.returncode:
        log.warning("%s failed: %s", args[0], err.decode(errors="replace")[-500:])
    return proc.returncode, out.decode(errors="replace")


async def duration(path: str) -> int:
    rc, out = await _run("ffprobe", "-v", "error", "-show_entries", "format=duration",
                         "-of", "json", path)
    try:
        return int(float(json.loads(out)["format"]["duration"])) if rc == 0 else 0
    except (KeyError, ValueError, TypeError):
        return 0


# Audio only: an embedded cover is a video stream and breaks the mp4 muxer
FFMPEG = ("ffmpeg", "-nostdin", "-v", "error", "-y")
COPY = ("-map", "0:a:0", "-map_metadata", "0", "-map_chapters", "-1", "-c", "copy")


async def _split(src: str, limit: int, work: str) -> list[str]:
    total = await duration(src)
    size = os.path.getsize(src)
    if not total:
        return []
    for factor in (0.9, 0.75, 0.5):
        for f in os.listdir(work):
            os.remove(os.path.join(work, f))
        seg = max(30, math.floor(total * limit * factor / size))
        pattern = os.path.join(work, f"seg_%03d.{out_ext(ext(src))}")
        rc, _ = await _run(*FFMPEG, "-i", src, *COPY, "-f", "segment",
                           "-segment_time", str(seg), "-reset_timestamps", "1", pattern)
        parts = sorted(os.path.join(work, f) for f in os.listdir(work))
        if rc == 0 and parts and all(os.path.getsize(p) <= limit for p in parts):
            return parts
    return []


async def _join(srcs: list[str], limit: int, work: str) -> str | None:
    listing = os.path.join(work, "list.txt")
    with open(listing, "w") as fh:
        for s in srcs:
            fh.write("file '" + s.replace("'", "'\\''") + "'\n")
    out = os.path.join(work, f"joined.{out_ext(ext(srcs[0]))}")
    rc, _ = await _run(*FFMPEG, "-f", "concat", "-safe", "0", "-i", listing, *COPY, out)
    os.remove(listing)
    if rc == 0 and os.path.isfile(out) and os.path.getsize(out) <= limit:
        return out
    if os.path.isfile(out):
        os.remove(out)
    return None


async def parts(paths: list[str], limit: int, upload_limit: int,
                work: str) -> AsyncIterator[tuple[str | None, str]]:
    """Yield (part path, source) in order; parts made here are deleted once
    their group has been consumed. A file ffmpeg can't bring under `upload_limit` is
    yielded as (None, source) so the caller can report it.
    """
    for kind, group in plan(paths, limit):
        os.makedirs(work, exist_ok=True)
        try:
            if kind == "split":
                cut = await _split(group[0], limit, work)
                if not cut:
                    yield None, group[0]
                for p in cut:
                    yield p, group[0]
            elif len(group) == 1:
                yield group[0], group[0]  # already fits: send as is
            else:
                joined = await _join(group, limit, work)
                if joined:
                    yield joined, group[0]
                else:  # odd mix of encodings: one message per file
                    for p in group:
                        yield (p if os.path.getsize(p) <= upload_limit else None), p
        finally:
            shutil.rmtree(work, ignore_errors=True)
