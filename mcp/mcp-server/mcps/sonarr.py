import datetime as dt

from fastmcp import FastMCP

from mcps._arr import ArrClient, gb

MONITOR_OPTIONS = ("all", "future", "missing", "existing", "firstSeason", "lastSeason", "pilot", "none")


def _series(s: dict) -> dict:
    stats = s.get("statistics") or {}
    return {
        "id": s.get("id"),
        "title": s.get("title"),
        "year": s.get("year"),
        "tvdbId": s.get("tvdbId"),
        "status": s.get("status"),
        "monitored": s.get("monitored"),
        "seasons": stats.get("seasonCount"),
        "episodes": f'{stats.get("episodeFileCount", 0)}/{stats.get("episodeCount", 0)}' if stats else None,
        "sizeGB": gb(stats.get("sizeOnDisk")),
        "qualityProfileId": s.get("qualityProfileId"),
    }


def _episode(e: dict) -> dict:
    return {
        "series": (e.get("series") or {}).get("title"),
        "episode": f'S{e.get("seasonNumber", 0):02d}E{e.get("episodeNumber", 0):02d}',
        "title": e.get("title"),
        "airDateUtc": e.get("airDateUtc"),
        "downloaded": e.get("hasFile"),
        "episodeId": e.get("id"),
        "seriesId": e.get("seriesId"),
    }


def register(mcp: FastMCP) -> None:
    arr = ArrClient("SONARR")

    @mcp.tool()
    async def search_series(term: str, limit: int = 8) -> list:
        """Look up TV series by title (TVDB via Sonarr). Shows whether each is already in the library and its tvdbId for add_series."""
        res = await arr.get("/series/lookup", term=term)
        return [
            {"title": s.get("title"), "year": s.get("year"), "tvdbId": s.get("tvdbId"),
             "status": s.get("status"), "seasons": len(s.get("seasons") or []),
             "inLibrary": bool(s.get("id")), "libraryId": s.get("id") or None,
             "overview": (s.get("overview") or "")[:200]}
            for s in res[:limit]
        ]

    @mcp.tool()
    async def add_series(tvdb_id: int, monitor: str = "all", quality_profile: str | None = None,
                         search: bool = True) -> dict:
        """Add a series to Sonarr by tvdbId and (by default) search for missing episodes.
        monitor: all | future | missing | existing | firstSeason | lastSeason | pilot | none.
        quality_profile: name or id; defaults to the profile most used in the library."""
        if monitor not in MONITOR_OPTIONS:
            raise ValueError(f"monitor must be one of {MONITOR_OPTIONS}")
        library = await arr.get("/series")
        existing = next((s for s in library if s.get("tvdbId") == tvdb_id), None)
        if existing:
            return {"alreadyInLibrary": True, **_series(existing)}
        lookup = await arr.get("/series/lookup", term=f"tvdb:{tvdb_id}")
        if not lookup:
            raise ValueError(f"no series found for tvdbId {tvdb_id}")
        series = lookup[0]
        series.update({
            "qualityProfileId": await arr.resolve_profile(quality_profile, library),
            "rootFolderPath": await arr.root_folder(),
            "monitored": True,
            "seasonFolder": True,
            "seriesType": series.get("seriesType") or "standard",
            "addOptions": {"monitor": monitor, "searchForMissingEpisodes": search},
        })
        return {"added": True, **_series(await arr.post("/series", series))}

    @mcp.tool()
    async def list_series(query: str | None = None) -> list:
        """List series in the library with episode counts (downloaded/total). query filters by title substring."""
        series = await arr.get("/series")
        if query:
            series = [s for s in series if query.lower() in s.get("title", "").lower()]
        return [_series(s) for s in sorted(series, key=lambda s: s.get("title", ""))]

    @mcp.tool()
    async def get_calendar(days: int = 7) -> list:
        """Episodes airing from today through the next `days` days."""
        start = dt.date.today()
        res = await arr.get("/calendar", start=start.isoformat(),
                            end=(start + dt.timedelta(days=days)).isoformat(), includeSeries="true")
        return [_episode(e) for e in res]

    @mcp.tool()
    async def get_missing(limit: int = 30) -> list:
        """Monitored episodes that have aired but aren't downloaded, most recent first."""
        res = await arr.get("/wanted/missing", pageSize=limit, sortKey="airDateUtc",
                            sortDirection="descending", includeSeries="true", monitored="true")
        return [_episode(e) for e in res.get("records", [])]

    @mcp.tool()
    async def get_queue() -> list:
        """Sonarr's download queue: progress, time left, state and any warnings (e.g. import blocked)."""
        return await arr.queue({"includeSeries": "false", "includeEpisode": "false"})

    @mcp.tool()
    async def search_downloads(series_id: int, season: int | None = None) -> dict:
        """Search for missing episodes of a series in the library (by Sonarr id); limit to one season with `season`."""
        if season is None:
            return await arr.command("SeriesSearch", seriesId=series_id)
        return await arr.command("SeasonSearch", seriesId=series_id, seasonNumber=season)

    @mcp.tool()
    async def list_quality_profiles() -> list:
        """Quality profiles available for add_series."""
        return await arr.profiles()
