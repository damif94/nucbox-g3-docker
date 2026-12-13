"""Which files of a torrent are the book(s) or the audiobook, and which format to keep."""
import posixpath
import re

ARCHIVES = ("zip", "rar", "7z")
AUDIO = ("m4b", "mp3", "m4a", "aac", "ogg", "opus", "flac", "wma", "wav")

MIME = {
    "epub": "application/epub+zip",
    "pdf": "application/pdf",
    "mobi": "application/x-mobipocket-ebook",
    "azw3": "application/vnd.amazon.ebook",
    "azw": "application/vnd.amazon.ebook",
    "fb2": "application/x-fictionbook+xml",
    "djvu": "image/vnd.djvu",
    "cbz": "application/vnd.comicbook+zip",
    "cbr": "application/vnd.comicbook-rar",
    "zip": "application/zip",
    "mp3": "audio/mpeg",
    "m4a": "audio/mp4",
    "m4b": "audio/mp4",
    "aac": "audio/aac",
    "ogg": "audio/ogg",
    "opus": "audio/ogg",
    "flac": "audio/flac",
    "wma": "audio/x-ms-wma",
    "wav": "audio/wav",
}

# "Title (z-lib.org).epub" and "Title [retail].mobi" are one book in two formats
BRACKETED = re.compile(r"[\[(][^\])]*[\])]")
NON_ALNUM = re.compile(r"[^a-z0-9]+")


def ext(name: str) -> str:
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def book_key(name: str) -> tuple[str, str]:
    folder, base = posixpath.split(name.lower())
    stem = base.rsplit(".", 1)[0]
    return folder, NON_ALNUM.sub(" ", BRACKETED.sub(" ", stem)).strip()


def select(files: list[dict], prefer: list[str], audio_prefer: list[str],
           audio_min: int) -> tuple[list[int], str]:
    """Pick the file indices to download.

    Books first, one format per book (the earliest in `prefer`). A torrent
    whose audio adds up to `audio_min` bytes (or that has audio and no book) is
    an audiobook: its audio in one format (the earliest in `audio_prefer`, so an
    m4b + mp3 torrent only downloads the m4b), plus any book next to it, such as
    a companion PDF. A torrent with neither falls back to its archives, then to
    everything. Returns (indices, kind), kind in {"books", "audio", "archives", "all"}.
    """
    rank = {e: i for i, e in enumerate(prefer)}
    best: dict[tuple[str, str], dict] = {}
    for f in files:
        e = ext(f["name"])
        if e not in rank:
            continue
        k = book_key(f["name"])
        cur = best.get(k)
        if cur is None or rank[e] < rank[ext(cur["name"])]:
            best[k] = f
    book_idx = sorted(f["index"] for f in best.values())

    present = {ext(f["name"]) for f in files}
    audio_ext = next((e for e in audio_prefer if e in present), None)
    if audio_ext:
        audio = [f for f in files if ext(f["name"]) == audio_ext]
        if not best or sum(f["size"] for f in audio) >= audio_min:
            return sorted(book_idx + [f["index"] for f in audio]), "audio"

    if best:
        return book_idx, "books"
    archives = [f["index"] for f in files if ext(f["name"]) in ARCHIVES]
    if archives:
        return archives, "archives"
    return [f["index"] for f in files], "all"


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"
