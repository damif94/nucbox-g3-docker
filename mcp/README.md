# MCP Gateway

A single nginx router (`mcp-router`) on port 4781 that proxies to a modular FastMCP backend (`mcp-server`) over a shared Docker network. The backend speaks the [streamable-http MCP transport](https://modelcontextprotocol.io/specification/2025-03-26/basic/transports#streamable-http).

## Architecture

```
Claude (client)
    │  HTTPS  Bearer token
    ▼
mcp.damianferencz.org:443  (NPM)
    │
    ▼
mcp-router:4781  (nginx — checks the token for the requested module)
    ├── /<name>     → mcp-server:3000/<name>/   (one regex route for every module)
    ├── /u/<token>  → mcp-server:3000 (one-time uploads, PUT only, no bearer, never logged)
    ├── /files/…    → paywall-pdf:8000 (download links, no bearer; random token, 24h)
    └── /health     → 200 OK (no auth)

mcp-server:3000  (single Python process)
    ├── /homelab      ← every module below in one server (tools: <module>_<tool>)
    ├── /bazarr       ← mcps/bazarr.py
    ├── /n8n          ← mcps/n8n.py
    ├── /paywall      ← mcps/paywall.py → paywall-pdf:8000 (its HTTP API)
    ├── /prowlarr     ← mcps/prowlarr.py
    ├── /qbittorrent  ← mcps/qbittorrent.py
    ├── /radarr       ← mcps/radarr.py
    ├── /sonarr       ← mcps/sonarr.py
    ├── /temp-upload  ← mcps/temp_upload.py (also serves /u/<token>)
    ├── /whatsapp     ← mcps/whatsapp.py → evolution-api:8080
    └── /wikipedia    ← mcps/wikipedia.py
```

**`/homelab` is the endpoint to use.** It mounts every module under its own namespace, so one client connection gets all tools, named `<module>_<tool>` (e.g. `n8n_list_workflows`, `wikipedia_search_wikipedia`). The per-module routes stay available for clients that should only see one integration. `homelab` is a reserved name: a module can't be called `homelab.py`.

`server.py` imports every module in `mcp-server/mcps/` that defines `register(mcp)`, gives each one its own `FastMCP` instance and mounts it at `/<module-name>` (underscores become dashes). A module whose `register()` fails, for example because an env var is missing, is skipped and logged; the others keep working.

### Layout

```
mcp/
├── docker-compose.yml
├── nginx.conf             ← routing + auth (no secrets)
├── tokens.conf            ← client tokens (git-ignored)
├── tokens.conf.example
└── mcp-server/
    ├── Dockerfile
    ├── requirements.txt
    ├── server.py          ← auto-discovers and mounts mcps/*
    └── mcps/
        ├── _arr.py        ← shared Servarr client (underscore: not mounted)
        ├── bazarr.py
        ├── n8n.py
        ├── paywall.py
        ├── prowlarr.py
        ├── qbittorrent.py
        ├── radarr.py
        ├── sonarr.py
        ├── temp_upload.py
        ├── whatsapp.py
        └── wikipedia.py
```

---

## Adding a new MCP

1. **Create `mcp-server/mcps/<name>.py`** with a `register` function:

   ```python
   from fastmcp import FastMCP

   def register(mcp: FastMCP) -> None:

       @mcp.tool()
       async def my_tool(param: str) -> dict:
           """One-line description shown to the LLM."""
           ...
   ```

   Read config from env vars inside `register()`. If the module needs new env vars, add them to the `mcp-server` service in `docker-compose.yml` and to `../.env` / `../.env.example`.

2. **Deploy:**

   ```bash
   cd /home/damian/nucbox-g3-docker/mcp
   docker compose --env-file ../.env up -d --build
   docker logs mcp-server | grep mounted   # expect: mounted MCP /<name>
   ```

   No change to `server.py` or `nginx.conf` is needed. `register()` can also return `{"routes": [...], "background": async_fn}` to serve plain HTTP routes (these do need a location in `nginx.conf`) or run a task. The module's tools also appear in `/homelab` as `<name>_<tool>`, so clients connected there get them after reconnecting. Tokens with access to every module can use it right away; a scoped token needs a line in `tokens.conf`.

3. **Verify** (expects `200`):

   ```bash
   curl -s -o /dev/null -w '%{http_code}\n' -X POST http://192.168.0.100:4781/<name> \
     -H "Authorization: Bearer $MCP_GATEWAY_TOKEN" \
     -H "Content-Type: application/json" \
     -H "Accept: application/json, text/event-stream" \
     -d '{"jsonrpc":"2.0","method":"initialize","id":1,"params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"probe","version":"1"}}}'
   ```

   `401` means the token isn't allowed for that module; `404` means the module wasn't mounted (check `docker logs mcp-server`).

4. **Clients:** anything connected to `/homelab` already has it. To give a client only this module:

   ```bash
   claude mcp add --transport http <name> https://mcp.damianferencz.org/<name> \
     --header "Authorization: Bearer <token>"
   ```

5. **Update CLAUDE.md:** add the service to the services table in `../.claude/CLAUDE.md`.

---

## Auth tokens

Tokens are **never committed**. They live in `tokens.conf` (git-ignored), mounted into the router as `/etc/nginx/mcp-tokens.conf`. The main token is also stored as `MCP_GATEWAY_TOKEN` in `../.env` (git-crypt encrypted).

Each line maps `"<Authorization header>|<module>"` to `1`:

```nginx
# allowed on every module (regex)
"~^Bearer\ <token>\|"  1;

# allowed on one module only
"Bearer <token>|wikipedia"  1;
```

A token scoped to some modules can't use `/homelab` unless you also allow `"Bearer <token>|homelab"`, which then exposes every module's tools to it.

Generate a token with `python3 -c 'import secrets; print(secrets.token_urlsafe(32))'` (URL-safe characters, no regex escaping needed), then `docker restart mcp-router`.

To rotate a token: replace it in `tokens.conf`, restart the router, and update every client (`../.env`, `../.mcp.json`, `~/.claude.json`, and any other place it was registered).

---

## Current routes

| Path | Description |
|------|-------------|
| `/homelab` | All modules in one server (tools prefixed `<module>_`) |
| `/n8n` | n8n automation tools |
| `/radarr` | Movies: search, add, list (missing/downloaded), queue, trigger search, quality profiles |
| `/sonarr` | Series: search, add, list, calendar, missing episodes, queue, trigger search, quality profiles |
| `/prowlarr` | Indexers with failure status, health, test all indexers, search releases with magnet links (no grab), find and add public indexers |
| `/bazarr` | Subtitles: status (providers, health), missing for episodes/movies, search one, search all missing, language profiles |
| `/paywall` | Paywalled articles: read as Markdown, make a PDF/EPUB with a 24h download link, status, update the extension |
| `/qbittorrent` | Torrents: list, transfer stats, files, pause/resume, delete (dry run unless `confirm=true`) |
| `/temp-upload` | One-time upload URL, so an assistant without LAN access can put a file in the WhatsApp outbox |
| `/whatsapp` | WhatsApp from the user's own account: connection status, find contacts/groups, send text, send files (URL, outbox path or base64) and voice notes |
| `/wikipedia` | Wikipedia search tools |

### Module config

The gateway joins the `media` network to reach the *arr containers by name. Env vars (in `../.env`, wired in `docker-compose.yml`):

| Module | Vars |
|---|---|
| radarr | `RADARR_API_KEY` (URL fixed to `http://radarr:7878`); optional `RADARR_DEFAULT_PROFILE` |
| sonarr | `SONARR_API_KEY` (URL fixed to `http://sonarr:8989`); optional `SONARR_DEFAULT_PROFILE` |
| prowlarr | `PROWLARR_API_KEY` (URL fixed to `http://prowlarr:9696`) |
| bazarr | `BAZARR_API_KEY` (Settings → General → Security; URL fixed to `http://bazarr:6767`) |
| paywall | `PAYWALL_API_KEY` (shared with paywall-pdf; URL fixed to `http://paywall-pdf:8000`) |
| qbittorrent | `QBIT_USERNAME`, `QBIT_PASSWORD` (shared with book-torrent-bot) |
| whatsapp | `EVOLUTION_API_KEY` (shared with evolution-api; URL fixed to `http://evolution-api:8080`); optional `WHATSAPP_INSTANCES` |

### whatsapp

- Sends through Evolution API, only from the accounts in `WHATSAPP_INSTANCES` (default `Dami`; first = default). Evolution also holds other people's accounts and its key opens all of them, so the module enforces the list.
- `to` takes a number or an id from `find_contact`, never a name, so a repeated name can't reach the wrong person.
- Files on the box: copy them to `/srv/data/whatsapp-outbox/` (mounted read-only at `/outbox`) and pass the name as `path`. Nothing cleans that folder.
- Don't use Evolution's `fetchAllGroups` for group names: it takes ~40 s and trips WhatsApp's rate limit. `findContacts` already has them.
- `accepted: true` is not proof of delivery. Messages to your own chat stay `PENDING` in Evolution's DB.

### temp_upload

Flow: `temp_upload_create(filename, ttl_minutes=60)` → `curl -T file "<upload_url>"` → `whatsapp_send_file(path=stored_name, filename=...)` → deleted at `delete_at` (checked every 5 min and at start).

- Public at `https://mcp.damianferencz.org/u/<token>` (`TEMP_UPLOAD_URL` in the compose file). PUT only; there is no way to list or download. Answers: 201 with sha256, 404 (unknown, used or expired), 405, 413.
- The token is the only credential: 32 random bytes, one use, valid 10 min (or until `delete_at` if sooner), stored as a hash. A failed upload spends it.
- Limits: 60 MB per file, 5 links in use, 200 MB in total.
- **Never log `/u/`.** It is silenced in three places: NPM (proxy host 19, `advanced_config`), `mcp/nginx.conf`, and the uvicorn filter in `server.py`. If host 19 is ever recreated in NPM, put its `location ^~ /u/` block back (copy the one in `mcp/nginx.conf`, with `proxy_pass http://192.168.0.100:4781;`), or tokens end up in its access log.
- `/srv/data/mcp-server/temp_uploads.json` records the files it created; only those are ever deleted. Files copied to the outbox by hand stay.
- A claude.ai assistant needs `mcp.damianferencz.org` allowed under Settings > Capabilities to run the `curl`.

Prowlarr's own `magnetUrl`/`downloadUrl` are proxy links with its API key in them; `search_releases` builds the magnet from the info hash instead, so never return those fields.

Without a default profile, `add_movie` / `add_series` use the quality profile most used in the library.
| `/health` | Health check — no auth required |
