import os

import httpx
from fastmcp import FastMCP

TASKS = {
    "series": "wanted_search_missing_subtitles_series",
    "movies": "wanted_search_missing_subtitles_movies",
}


def _missing(subs: list) -> list:
    return [s.get("code2") + (" (forced)" if s.get("forced") else "") + (" (HI)" if s.get("hi") else "")
            for s in subs or []]


def register(mcp: FastMCP) -> None:
    base = os.environ["BAZARR_URL"].rstrip("/") + "/api"
    key = os.environ["BAZARR_API_KEY"]

    async def call(method: str, path: str, **params):
        async with httpx.AsyncClient(timeout=120.0) as c:
            r = await c.request(method, base + path, headers={"X-API-KEY": key},
                                params={k: v for k, v in params.items() if v is not None})
            r.raise_for_status()
            return r.json() if r.content else None

    async def wanted(kind: str, limit: int) -> tuple[int, list]:
        res = await call("GET", f"/{kind}/wanted", start=0, length=limit)
        return res.get("total", 0), res.get("data", [])

    @mcp.tool()
    async def get_status() -> dict:
        """Bazarr overview: missing-subtitle counts, subtitle provider status (e.g. auth errors, throttled)
        and health issues."""
        badges = await call("GET", "/badges")
        providers = (await call("GET", "/providers")).get("data", [])
        health = (await call("GET", "/system/health")).get("data", [])
        return {
            "missingEpisodes": badges.get("episodes"),
            "missingMovies": badges.get("movies"),
            "sonarrSync": badges.get("sonarr_signalr"),
            "radarrSync": badges.get("radarr_signalr"),
            "providers": [{"name": p.get("name"), "status": p.get("status"), "retry": p.get("retry")}
                          for p in providers],
            "health": [h.get("issue") or h.get("object") for h in health],
        }

    @mcp.tool()
    async def wanted_episodes(limit: int = 30) -> dict:
        """Episodes missing subtitles, with the missing language codes and the ids search_episode_subtitles needs."""
        total, rows = await wanted("episodes", limit)
        return {"total": total, "episodes": [
            {"series": e.get("seriesTitle"), "episode": e.get("episode_number"), "title": e.get("episodeTitle"),
             "missing": _missing(e.get("missing_subtitles")),
             "seriesId": e.get("sonarrSeriesId"), "episodeId": e.get("sonarrEpisodeId")}
            for e in rows]}

    @mcp.tool()
    async def wanted_movies(limit: int = 30) -> dict:
        """Movies missing subtitles, with the missing language codes and the radarrId search_movie_subtitles needs."""
        total, rows = await wanted("movies", limit)
        return {"total": total, "movies": [
            {"title": m.get("title"), "missing": _missing(m.get("missing_subtitles")),
             "radarrId": m.get("radarrId")}
            for m in rows]}

    @mcp.tool()
    async def search_episode_subtitles(series_id: int, episode_id: int, language: str,
                                       hi: bool = False, forced: bool = False) -> dict:
        """Search providers and download the best subtitle for one episode now.
        Ids are Sonarr's (from wanted_episodes). language: code2 such as es, en, ea (Spanish Latino)."""
        await call("PATCH", "/episodes/subtitles", seriesid=series_id, episodeid=episode_id,
                   language=language, hi=str(hi), forced=str(forced))
        return {"searched": True, "seriesId": series_id, "episodeId": episode_id, "language": language,
                "note": "Bazarr returns no result detail; check wanted_episodes to see if it's still missing."}

    @mcp.tool()
    async def search_movie_subtitles(radarr_id: int, language: str, hi: bool = False,
                                     forced: bool = False) -> dict:
        """Search providers and download the best subtitle for one movie now.
        radarr_id comes from wanted_movies. language: code2 such as es, en, ea (Spanish Latino)."""
        await call("PATCH", "/movies/subtitles", radarrid=radarr_id, language=language,
                   hi=str(hi), forced=str(forced))
        return {"searched": True, "radarrId": radarr_id, "language": language,
                "note": "Bazarr returns no result detail; check wanted_movies to see if it's still missing."}

    @mcp.tool()
    async def search_all_missing(kind: str = "both") -> dict:
        """Start Bazarr's background search for every missing subtitle. kind: series | movies | both."""
        kinds = list(TASKS) if kind == "both" else [kind]
        if any(k not in TASKS for k in kinds):
            raise ValueError("kind must be series, movies or both")
        for k in kinds:
            await call("POST", "/system/tasks", taskid=TASKS[k])
        return {"started": [TASKS[k] for k in kinds]}

    @mcp.tool()
    async def language_profiles() -> list:
        """Language profiles: which subtitle languages Bazarr looks for, in order."""
        res = await call("GET", "/system/languages/profiles")
        return [{"id": p.get("profileId"), "name": p.get("name"),
                 "languages": [i.get("language") for i in p.get("items", [])]} for p in res]
