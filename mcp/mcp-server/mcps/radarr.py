from fastmcp import FastMCP

from mcps._arr import ArrClient, gb


def _movie(m: dict) -> dict:
    return {
        "id": m.get("id"),
        "title": m.get("title"),
        "year": m.get("year"),
        "tmdbId": m.get("tmdbId"),
        "monitored": m.get("monitored"),
        "downloaded": m.get("hasFile"),
        "sizeGB": gb(m.get("sizeOnDisk")),
        "qualityProfileId": m.get("qualityProfileId"),
        "status": m.get("status"),
    }


def register(mcp: FastMCP) -> None:
    arr = ArrClient("RADARR")

    @mcp.tool()
    async def search_movie(term: str, limit: int = 8) -> list:
        """Look up movies by title (TMDB via Radarr). Shows whether each is already in the library (id set) and its tmdbId for add_movie."""
        res = await arr.get("/movie/lookup", term=term)
        return [
            {"title": m.get("title"), "year": m.get("year"), "tmdbId": m.get("tmdbId"),
             "inLibrary": bool(m.get("id")), "libraryId": m.get("id") or None,
             "overview": (m.get("overview") or "")[:200]}
            for m in res[:limit]
        ]

    @mcp.tool()
    async def add_movie(tmdb_id: int, quality_profile: str | None = None, search: bool = True) -> dict:
        """Add a movie to Radarr by tmdbId and (by default) start searching for it.
        quality_profile: name or id; defaults to the profile most used in the library."""
        library = await arr.get("/movie")
        existing = next((m for m in library if m.get("tmdbId") == tmdb_id), None)
        if existing:
            return {"alreadyInLibrary": True, **_movie(existing)}
        movie = await arr.get("/movie/lookup/tmdb", tmdbId=tmdb_id)
        movie.update({
            "qualityProfileId": await arr.resolve_profile(quality_profile, library),
            "rootFolderPath": await arr.root_folder(),
            "monitored": True,
            "minimumAvailability": "released",
            "addOptions": {"searchForMovie": search},
        })
        return {"added": True, **_movie(await arr.post("/movie", movie))}

    @mcp.tool()
    async def list_movies(status: str = "all", query: str | None = None) -> list:
        """List movies in the library. status: all | downloaded | missing (monitored, no file). query filters by title substring."""
        movies = await arr.get("/movie")
        if status == "downloaded":
            movies = [m for m in movies if m.get("hasFile")]
        elif status == "missing":
            movies = [m for m in movies if m.get("monitored") and not m.get("hasFile")]
        if query:
            movies = [m for m in movies if query.lower() in m.get("title", "").lower()]
        return [_movie(m) for m in sorted(movies, key=lambda m: m.get("title", ""))]

    @mcp.tool()
    async def get_queue() -> list:
        """Radarr's download queue: progress, time left, state and any warnings (e.g. import blocked)."""
        return await arr.queue({"includeMovie": "false"})

    @mcp.tool()
    async def search_downloads(movie_id: int) -> dict:
        """Trigger a new search for releases of a movie already in the library (by its Radarr id)."""
        return await arr.command("MoviesSearch", movieIds=[movie_id])

    @mcp.tool()
    async def list_quality_profiles() -> list:
        """Quality profiles available for add_movie."""
        return await arr.profiles()
