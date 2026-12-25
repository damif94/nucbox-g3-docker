# nucbox-g3-docker Project Context

This file contains project-specific context for Claude Code.

## Hardware

- **Device**: GMKtec NucBoxG3 Plus (Mini PC)
- **CPU**: Intel N150, 4 cores, up to 3.6 GHz (x86_64), VT-x enabled
- **RAM**: 16 GB
- **Architecture**: x86_64 (amd64)
- **OS**: Ubuntu 24.04.4 LTS (Noble)

## Access

- **Primary Access**: SSH (local network)
- **SSH User**: damian
- **Project Path**: `/home/damian/nucbox-g3-docker`
- **LAN IP**: `192.168.0.100` — **static**, on **wired ethernet** (`enp3s0`, gigabit)

## Storage

| Partition | Size | Mount | Notes |
|-----------|------|-------|-------|
| `nvme0n1p1` | 100 MB | `/boot/efi` | EFI |
| `nvme0n1p5` | 280.5 GB | `/` | Root, ~250 GB free |
| `nvme0n1p2` | 195.3 GB | `/srv/data` | ext4, UUID `b9e73044-62fa-4c6c-80b3-fbc18dd27eb6`, auto-mounted via fstab |
| `sdb1` (USB)¹ | 1.8 TB | `/mnt/toshiba` | External Toshiba MQ04UBD200 USB HDD (label `TOSHIBA_EXT`), ext4, UUID `811f91b6-7eb0-4eb9-9c80-b6e50e77a5da`. Auto-mounted via fstab with `nofail,x-systemd.device-timeout=10` (won't block boot if unplugged). Owned by `damian:damian`. General storage; ~1.7 TB free. |

> ¹ The USB device letter is **ephemeral** — it has enumerated as both `sda` and `sdb` across reconnects and may change again. Always identify this drive by its UUID (`811f91b6-…`) or label (`TOSHIBA_EXT`), never by `/dev/sdX`. fstab correctly keys off UUID. If the drive ever shows as double-mounted (`findmnt /mnt/toshiba` listing two devices), unmount `/mnt/toshiba` repeatedly until empty, then `mount /mnt/toshiba` to remount cleanly.

### Data Path Convention

- **System-local data** (nginx, portainer): relative paths like `./data`, `./mysql`
- **Service config** (arr stack, emby, tdarr, qbittorrent): `/home/damian/docker/<service>/config`
  - Mirrors the Pi's path convention for easy rsync during migration
- **Service data** (media, databases, heavy I/O): `/srv/data/<service-name>`
  - Permissions: `sudo mkdir -p /srv/data/<service> && sudo chown -R 1000:1000 /srv/data/<service>`

#### Emby media mounts

| Host path | Container path | Mode | Notes |
|-----------|----------------|------|-------|
| `/srv/data/media` | `/media` | rw | Primary library on NVMe (`movies`, `tv`, `metatube`) |
| `/mnt/toshiba` | `/media-toshiba` | **ro** | Whole Toshiba drive root, read-only. Add libraries via subpaths, e.g. `/media-toshiba/backup/Fotos Grecia`. |

- Mounts are declared in `emby/docker-compose.yml`. Changing them requires **`docker compose up -d` to recreate** the container — a plain `docker restart` does **not** pick up new volumes.
- `/media-toshiba` rides on the Toshiba USB drive, so it inherits that drive's mount fragility (see Storage note ¹). The mount is declared in long form with `propagation: rslave` (the host mount is `shared`) so the container **follows** host remounts: unplugging and remounting the drive no longer leaves Emby holding a stale, empty mount layer that errors until a reboot. Keep the long-form `type: bind` block — the short `/mnt/toshiba:/media-toshiba:ro` string cannot express propagation.

#### paywall-pdf (Bypass Paywalls → EPUB over Telegram)

Send a link to the Telegram bot and get the article back as a clean **EPUB** —
the workaround for mobile Chrome not supporting extensions. Runs one headless
Chromium with the *Bypass Paywalls Clean* extension loaded (`paywall-pdf/`, see
its README for the engine details).

- **Also an MCP:** the same container serves an internal HTTP API used by the
  MCP gateway's `paywall` module (`/homelab` tools `paywall_read_article`,
  `paywall_make_file`, …). PDFs/EPUBs made that way are downloadable for 24h at
  `https://mcp.damianferencz.org/files/<token>/…`. Telegram and the API run
  together; `PAYWALL_TELEGRAM_ENABLED=0` in `.env` switches the bot off.

- **EPUB is the default output**; the directory keeps its original name. PDF is
  still reachable per request: `/pdf <link>` for the same reading-mode article,
  and `/raw <link>` for the page as it looks — which stays PDF because a
  reflowable format cannot express a visual page reproduction.
- Images are embedded into the book from the responses the render page already
  downloaded. Do **not** "simplify" this into re-fetching the image URLs
  afterwards: image CDNs answer a burst from one article with HTTP 429, which
  cost 105 of 115 images on a test page.
- WebP/AVIF are transcoded to JPEG (many e-readers can't decode them) and photos
  scaled to 1200px; GIF and SVG are passed through untouched.
- **An extraction that looks like a wall is discarded, not ranked.** The engines
  compete on extracted length, and an anti-bot interstitial is prose: The
  Telegraph's Akamai/TollBit notice parses as a clean 888-char "article", beat
  the 600-char floor and was delivered as if it were the piece. A candidate is
  now dropped on a 4xx/5xx navigation status, or on a wall marker when under
  `BLOCK_MAX_CHARS` (2500) — which is what lets the archive.today fallback fire.
  Never raise `MIN_ARTICLE_CHARS` to paper over this: short articles are real.
- **telegraph.co.uk only works through archive.today now.** BPC's rule for it
  blocks Piano's `tinypass.com`, but the wall moved to the edge (HTTP 402 for
  browser *and* plain fetch), so nothing local can get past it.

| Host path | Container path | Notes |
|---|---|---|
| `/srv/data/paywall-pdf/extension` | `/data/extension` | Unpacked BPC, auto-refreshed weekly and via `/update` in chat |
| `/srv/data/paywall-pdf/profile` | `/data/profile` | Chrome profile — keeps extension state and any site logins |
| `/srv/data/paywall-pdf/debug` | `/data/debug` | CLI renders, swept after 7 days |
| `/srv/data/paywall-pdf/files` | `/data/files` | PDFs/EPUBs made for the MCP, served by link, deleted after 24h |

- **No host port and no UFW rule**: the bot reaches Telegram by *outbound* long
  polling, so nothing new is exposed on the LAN. This is the pattern to prefer
  for any future bot on this box.
- Locally built image (`paywall-pdf:local`), so it carries
  `com.centurylinklabs.watchtower.enable=false` — watchtower has nothing to pull.
- Chromium needs `shm_size: 1gb`; the 64 MB default `/dev/shm` crashes it.
- The Chrome profile keeps a `SingletonLock` naming the container hostname, which
  changes on every recreate. The service deletes those locks at startup —
  without that, any `docker compose up` recreate crash-loops the container.
- Bot token: `PAYWALL_BOT_TOKEN` in `.env`, falling back to the shared
  `TELEGRAM_BOT_TOKEN` (watchtower's bot). Sharing is safe — watchtower only
  sends, so it never competes for `getUpdates`.
- The CLI (`cli.py`) opens the same Chrome profile as the running container and
  clears its lock at startup. When testing while the bot is up, always pass
  `-e PROFILE_DIR=/tmp/testprofile`.

#### book-torrent-bot (magnet → book or audiobook over Telegram)

Send a magnet link or a `.torrent` file to its own Telegram bot and get the book
back in the chat (`book-torrent-bot/`, see its README). Audiobooks too.

- Adds the torrent to **qBittorrent** over its WebUI API (`http://qbittorrent:8080`, joins the
  `media` network), category `books`, saved in `/srv/data/downloads/books`. Login:
  `QBIT_USERNAME` / `QBIT_PASSWORD` in `.env`.
- Downloads **only the book files** (others get priority 0) and **one format per book**, the first
  in `BOOKS_PREFER` (default epub > pdf > azw3 > mobi …). Uploads ≤ 50 MB (Bot API limit), max
  `BOOKS_MAX_FILES` per torrent; the rest stays on disk. File types are told apart **by extension only**.
- **Audiobooks**: a torrent with ≥ `BOOKS_AUDIO_MIN_MB` (30) of audio, or audio and no book. One audio
  format (`BOOKS_AUDIO_PREFER`, m4b first) plus any companion book. Sent as playable audio in chapter order,
  in parts under 45 MB built with **ffmpeg `-c copy`** (big files cut, small chapters joined) in the
  container's `/tmp`, one group at a time. Max `BOOKS_MAX_AUDIO_PARTS` (60).
- After sending: **`BOOKS_AFTER_SEND=purge`** here (torrent and files deleted). When anything was not sent
  (too big, over a limit, failed), `purge` acts as `remove` and the files stay on disk.
- **Job state is a qBittorrent tag** (`tg_<chat>_<msg>_<status msg>`), so the bot is stateless and
  survives restarts. A torrent that was already in qBittorrent is only tagged, never reprioritised
  or deleted.
- **Needs its own bot token** (`BOOKS_BOT_TOKEN`): it long-polls, so it can't share paywall-pdf's.
  Allowed chats: `BOOKS_ALLOWED_CHAT_IDS`, falling back to `TELEGRAM_CHAT_ID`.
- Mounts `/srv/data/downloads` **read-only**; no host port, no UFW rule. Locally built
  (`book-torrent-bot:local`, watchtower disabled): `docker compose --env-file ../.env up -d --build`.

#### portfolio-dashboard (bank CSV → portfolio dashboard)

React app (`portfolio-dashboard/`, see its README) that turns the bank's four CSV
exports into a portfolio dashboard, enriched with OpenFIGI. Served at
`https://damianferencz.org/portfolio/` (subpath on NPM host 2, see Subpath Routing), behind
the app's own **sign-in screen** (`PORTFOLIO_USER` / `PORTFOLIO_PASSWORD` in `.env`, extra logins in
`PORTFOLIO_EXTRA_USERS` as `user:password,user2:password2`; recreate the container after editing).
An NPM Access List can't be used: it applies to the whole `damianferencz.org` host, not one subpath.

- **Profiles = separate portfolios**, each its own library in `library/<profile>/`.
  `PORTFOLIO_PROFILES=profile:user,user;profile2:user` says which logins open which profile; a
  login with several gets a picker in the header. Current setup: `ferencz` (damian, dferencz,
  nicoferencz; CIF CAA1543) and `viviydaniel` (viviydaniel, plus the three ferencz logins). The
  access check is the named capture `$pd_profile` in the library locations, read by `auth.check`
  (403 if the login isn't listed). A profile naming a user with no login stops the container
  from starting; a login in no profile can't sign in.
- **Login = cookie sessions in nginx itself (njs, `deploy/njs/auth.js`)**, no app server.
  `/api/login` sets a signed HttpOnly/Secure/SameSite=Strict cookie (`pd_session`, 30 days,
  Path `/portfolio/`); `/api/library/*` and `/api/figi` check it via `auth_request`. The app
  shell (HTML/JS) is public — it holds no account data. Removing a user from `.env` revokes
  their sessions on the next recreate; deleting `/srv/data/portfolio-dashboard/.session-secret`
  signs everyone out. Logins are rate-limited per `X-Real-IP` (6/min, burst 5).
- The image's njs is **0.8.x**: no `for…of`, no destructuring in `auth.js`.
- **nginx config errors only show at container start** (the container restart-loops and the
  site is down). Before every deploy, build and test the config:
  `docker build -q -t portfolio-dashboard:local . && docker run --rm -e PORTFOLIO_PASSWORD=x --tmpfs /data --entrypoint sh portfolio-dashboard:local -c '/docker-entrypoint.sh nginx -t'`.
  Regex locations containing `{n}` must be quoted.

- **Every uploaded export is kept on the box, as exported** (an upload *library*, so
  historic data can be added in any order). The browser merges them on load
  (`src/lib/merge.ts`): for Positions/Securities/Accounts each day comes from the most
  recently *exported* file that has it (the `_YYYYMMDD_HHMM_` stamp in the file name), never
  a mix; Activity rows are matched whole across files (its `Tradeid` is **not** unique).
  Only Positions is required — Accounts falls back to the account fields in Positions.
- **Coverage** (`src/lib/coverage.ts`): snapshot kinds are covered/missing per business day
  (U.S. Fed holidays are "closed", `src/lib/calendar.ts`). Activity only has rows on days
  something happened, so it is **verified against Positions** instead: between two
  snapshots, each account's cash change must equal the Activity cash in between, and every
  security quantity change needs an Activity row. The Data screen shows the timeline, what
  is unexplained (account + amount) and what to export next.
- Storage is plain nginx WebDAV, no app server: `GET /api/library/<profile>/` (autoindex JSON),
  `GET`/`PUT`/`DELETE` on `/api/library/<profile>/<uuid>.(csv|json)` only. The `.json` sidecar (kind,
  file name, uploader, sha256, CIF) is written last and deleted first. Shared by the profile's logins.
- The other server logic is nginx proxying `/api/figi` → OpenFIGI (CORS blocks direct
  browser calls). POST only, 16 KB body cap, rate-limited to OpenFIGI's anonymous quota.
  The login guards both this proxy and the stored account data.
- No host port and no UFW rule: joins `nginx_npm_network` and is reached only through NPM
  (`/portfolio/` location in host 2's `advanced_config` → `http://portfolio-dashboard:80/`).
- Built with Vite `base: '/portfolio/'`; changing the subpath means changing it there too.
- Uses OpenFIGI's anonymous tier (`OPENFIGI_API_KEY` left empty).
- Locally built image (`portfolio-dashboard:local`), so it carries
  `com.centurylinklabs.watchtower.enable=false`. Rebuild after `git pull` with
  `docker compose --env-file ../.env up -d --build`.
- Runs `read_only` with tmpfs for `/var/cache/nginx`, `/var/run`, `/etc/nginx/conf.d`
  (the nginx entrypoint renders `deploy/nginx.conf.template` into `conf.d` at start).

| Host path | Container path | Notes |
|---|---|---|
| `/srv/data/portfolio-dashboard` | `/data` | `library/<profile>/` (every upload; flat files from before profiles are moved into the first profile at start) + `.session-secret` (login cookie key); `.legacy/` holds the pre-library single set (2026-10-08), safe to delete. Owned by uid 101 (the image's `nginx` user, shows as `messagebus` on the host), mode 700 — set by `deploy/15-data-dir.sh` at every start. Upload temp dir `.tmp` lives here so the final rename is atomic. |

#### edifica (building administration)

Runs [edifica](https://github.com/damif94/edifica) from images built by that repo's own CI
(`ghcr.io/damif94/edifica-backend` / `edifica-web`, **private** — the box needs a `docker login ghcr.io`).
This repo only holds `edifica/docker-compose.yml`; code changes go to the edifica repo.

- `web` (nginx, SPA + `/api` proxy to `backend`) joins `nginx_npm_network` and is reached only
  through NPM at `https://damianferencz.org/edifica/`. No host port.
- `backend` uses the shared `postgres` (`services_shared`), database/user `edifica`
  (`EDIFICA_DB_*` in `.env`); migrations run on container start. Superadmin and JWT secret also in `.env`.
- No real mail provider yet: all mail goes to **Mailpit** (`edifica-mailpit`), UI on
  `http://192.168.0.100:8025` (LAN, UFW-allowed). Data in `/srv/data/edifica/mailpit`. One Mailpit for
  every building (mail config is per app, not per building) **and for edifica's local dev**: it also publishes
  SMTP on `127.0.0.1:1025` (localhost only), where `make dev-backend` in `~/edifica` sends; the dev compose
  has no Mailpit of its own. Prod reaches it as `mailpit:1025` on the internal network. It goes away from
  prod once a real SMTP provider is set (`EDIFICA_SMTP_*`).
- Compose project is **`edifica-prod`** (`name:` in the compose file). `~/edifica`'s dev compose is project
  `edifica`; with the same name the two stacks mixed containers and the prod Mailpit never joined the prod
  network (backend → 503 "Could not send welcome email"). Keep the names distinct.
- Images are `:latest` with watchtower enabled and `scope=own`, so new CI builds roll out within the hour (see Watchtower below).
- `docker compose` commands need `--env-file ../.env` (even `ps`) — the compose file uses
  required `${VAR:?}` interpolation and fails without it.

#### edifica-dev (edifica dev/demo instance)

A second edifica at `https://damianferencz.org/edifica-dev/` for demos and trying things out, fully
apart from prod (`edifica-dev/docker-compose.yml`, compose project **`edifica-dev`**).

- Same backend image as prod (`ghcr.io/damif94/edifica-backend:latest`) but its own database and JWT
  secret, from **`edifica-dev/.env`** (git-crypt encrypted). Compose reads that file by itself, so run
  plain `docker compose up -d` there — **not** `--env-file ../.env`, which would point it at prod's database.
- The web image is **built locally** (`edifica-web-dev:main`), because the base path is baked in at build time:
  `docker build --build-arg BASE_PATH=/edifica-dev/ -t edifica-web-dev:main <frontend dir>`.
- **No watchtower labels**: update by hand (`docker compose pull backend`, rebuild web).
- Own Mailpit (`edifica-dev-mailpit`), UI on `http://192.168.0.100:8026` (LAN, UFW-allowed). It can't share
  prod's: joining prod's network would make the dev backend answer to `backend` there too.
- Backend runs with `EDIFICA_ENVIRONMENT=prod` so the service stays hardened; only the one-off demo seed runs as `dev`.

#### hermes (personal assistant agent)

Runs [hermes](https://github.com/damif94/hermes) from the image built by that repo's own CI
(`ghcr.io/damif94/hermes`, **private**, so the box needs the same `docker login ghcr.io` as edifica). This repo
only holds `hermes/docker-compose.yml` and the secrets in `.env`. Persona, first-boot config and custom
skills go to the hermes repo, and so do docs: see its README.

- Hermes Agent (Nous Research) on Telegram as **@DamiPersonalAssistantBot**, model `claude-sonnet-5-5`,
  key `HERMES_ANTHROPIC_API_KEY` from the Console workspace **`hermes`**. It replaced the old WhatsApp/n8n
  assistant, and `agents`/Maximus were removed too (2026-10-16).
- `:latest` with watchtower enabled and `scope=own`: every push to the hermes repo rolls out within the hour. Upgrading Hermes itself is a
  `FROM` bump there; it migrates `/srv/data/hermes`, so back that directory up first.
- State lives in `/srv/data/hermes` → `/opt/data`. `config.yaml`/`SOUL.md` there are the **live** copies,
  which Hermes rewrites; the repo's copies only seed a first boot. CLI:
  `docker exec -it -u hermes hermes /opt/hermes/.venv/bin/hermes <cmd>`.
- **Read-only file access only:** `/srv/data/media` → `/files/media`, `/mnt/toshiba` → `/files/toshiba`
  (long-form bind with `propagation: rslave`, like Emby/Samba). No Docker socket.
- **Dashboard `http://192.168.0.100:9119`, LAN/VPN only**: plain HTTP on purpose, with its own login
  (`HERMES_DASHBOARD_*`). The router doesn't forward it.
- **Docker-published ports bypass UFW** (Docker's own iptables rules), here and for every service. UFW rules
  document intent, but the real perimeter is the router's port forwarding.
- **Hairpin caveat** (in case an NPM access list is ever needed): a LAN client using a *public* hostname reaches
  NPM through the router's hairpin NAT and shows up as the **WAN IP**, not 192.168.0.x. So an NPM "allow
  192.168.0.0/24" list on a publicly-resolving host blocks the LAN too. The fix is a DNS record pointing at the
  private IP, with a DNS-challenge certificate.

#### n8n (+ Assistant code sandbox)

`n8n/docker-compose.yml`: n8n, its own Postgres (`n8n-postgres`) and the stack behind the n8n Assistant/Agents.

- n8n has watchtower enabled (weekly, unscoped). `n8n-postgres` is deliberately **not** auto-updated.
  Before a big jump, dump the DB (`pg_dump` into `/srv/data/n8n/backups/`): n8n migrations are one-way.
- **Code sandbox** = self-hosted `n8n-sandbox-service`: `sandbox-certs` (one-shot mTLS certs), `sandbox-api`
  and `sandbox-runner-1`, a **privileged Docker-in-Docker** container that runs the AI-generated code.
  Images share one release (`N8N_SANDBOX_VERSION` in `.env`, pinned, no watchtower): bump all three together.
- **Never publish ports** of the sandbox services or `searxng`; they live on `sandbox_network` and n8n reaches
  them by service name. The sandbox connection (provider `n8n-sandbox`, URL `http://sandbox-api:8080`, API key) is
  set **in the UI** (instance AI settings), not via `N8N_INSTANCE_AI_SANDBOX_*` / `N8N_SANDBOX_SERVICE_*` env vars:
  env-managed fields can't be edited there, so don't put them back in the compose file.
- `searxng` is the Assistant's web search (`N8N_INSTANCE_AI_SEARXNG_URL`); `searxng-settings.yml` enables its JSON API.
- The sandbox on/off switch lives in n8n's DB too: if the log says `Sandbox: enabled=false`, enable it in the
  instance AI settings in the UI.
- Assistant model key: `N8N_INSTANCE_AI_MODEL_API_KEY` in `.env` (Anthropic/OpenAI/OpenRouter), or set in the UI.

#### Samba (SMB) share of the Toshiba drive

The `samba` service (`samba/docker-compose.yml`, image `dperson/samba`) exports the whole Toshiba drive root (`/mnt/toshiba`) as a read-write SMB share named **`toshiba`**, so it can be mounted on a desktop and used with native drag-and-drop.

- **Credentials:** `SAMBA_USER` / `SAMBA_PASSWORD` in `.env` (user defaults to `damian`).
- **Identity mapping:** share runs with `force user = damian` and `force group = 1000`, so files created over SMB land on the host owned `damian:damian` (1000:1000) — consistent with the rest of the box. (dperson's `-u` group field is a **name**, not a gid; passing a gid creates a literal group named after the number and breaks `force group` resolution.)
- **macOS connect:** Finder → ⌘K → `smb://192.168.0.100` → log in with the SMB user/password → mount share `toshiba`.
- Ports 139 + 445 (TCP) are open in UFW. Inherits the Toshiba drive's mount fragility (Storage note ¹).
- Like Emby, the `/mnt/toshiba` → `/share` bind is declared in long form with `propagation: rslave` (the host mount is `shared`), so the container **follows** host remounts. Without it the share silently serves an *empty* directory after the drive is remounted — the connection and login still succeed, so the only symptom is a share with no files. Keep the long-form `type: bind` block; the short `/mnt/toshiba:/share` string cannot express propagation.

## Project Structure

Each service has its own directory with a single `docker-compose.yml`.
Services start independently: `cd <service> && docker compose --env-file ../.env up -d`

## Services

| Service | Port(s) | Status |
|---------|---------|--------|
| portainer | 9000 | running |
| nginx (Proxy Manager) | 80, 81, 443 | running |
| watchtower | — | running (weekly; `watchtower-own` hourly for own images) |
| n8n | 5678 | running (+ sandbox-api/runner, searxng: internal only) |
| mcp-router | 4781 | running |
| mcp-server | — (internal) | running (MCP gateway: `/homelab` = all modules; n8n, wikipedia, radarr, sonarr, prowlarr, bazarr, qbittorrent, paywall, whatsapp, temp-upload — see `mcp/README.md`) |
| evolution-api | 8088 | — |
| metatube | 8081 | — |
| emby | 8096 | — |
| tdarr | 8265, 8266 | — |
| qbittorrent | 8080, 6881 | — |
| sonarr | 8989 | — |
| radarr | 7878 | — |
| bazarr | 6767 | — |
| prowlarr | 9696 | — |
| seerr | 5055 | running (request manager; Emby + Sonarr/Radarr) |
| cloudflare-ddns | — | — |
| postgres (shared) | 5432 | running |
| samba | 139, 445 | running (SMB share of `/mnt/toshiba`) |
| ateneo-medico | — (via NPM) | running (subpath on `damianferencz.org/ateneo-medico`) |
| paywall-pdf | — (outbound only) | running (Telegram bot: link → article PDF) |
| book-torrent-bot | — (outbound only) | running (Telegram bot: magnet/.torrent → qBittorrent → book in chat) |
| portfolio-dashboard | — (via NPM) | running (subpath on `damianferencz.org/portfolio`, own sign-in screen) |
| edifica | — (via NPM), 8025 (Mailpit UI) | running (subpath on `damianferencz.org/edifica`; backend + web + Mailpit) |
| edifica-dev | — (via NPM), 8026 (Mailpit UI) | running (subpath on `damianferencz.org/edifica-dev`; dev/demo instance) |
| hermes | 9119 (dashboard) | running (personal assistant on Telegram; dashboard LAN/VPN only) |

## Environment Variables

- `.env` at project root (gitignored — not committed)
- `.env.example` provides template — always keep this up to date
- Services reference variables as `${VAR_NAME}`

## Networking

- Docker networks created manually before first use
- Nginx Proxy Manager handles SSL/TLS termination
- Services use isolated Docker networks; only expose ports where needed

### NPM Default Site (Landing Page)

`http://192.168.0.100` (port 80) serves the landing page via NPM's default site config at `/data/nginx/default_host/site.conf`, pointing to `/html/index.html` (mounted from `nginx/html/`). HTML changes are reflected immediately — no restart needed.

> **Caveat:** Saving any setting in the NPM UI triggers a config regeneration that may overwrite `site.conf`. If the landing page stops working, restore it with:
> ```bash
> docker cp /tmp/site.conf nginx-proxy-manager:/data/nginx/default_host/site.conf && docker exec nginx-proxy-manager nginx -s reload
> ```
> The correct `site.conf` content is:
> ```nginx
> server {
>   listen 80 default;
>   listen [::]:80 default;
>   server_name default-host.localhost;
>   access_log /data/logs/default-host_access.log combined;
>   error_log /data/logs/default-host_error.log warn;
>   include conf.d/include/letsencrypt-acme-challenge.conf;
>   location / {
>     index index.html;
>     root /html;
>   }
> }
> ```

### Subpath Routing (NPM `advanced_config`)

Some services are routed as subpaths on `damianferencz.org` rather than their own subdomain. These are configured via the `advanced_config` block on the NPM proxy host for `damianferencz.org` (host ID 2), which adds `location` directives that strip the prefix before proxying.

| Subpath | Container upstream | Notes |
|---|---|---|
| `/ateneo-medico/` | `ateneo-medico:8000` | FastAPI app; `ROOT_PATH=/ateneo-medico` for URL generation. Joins `nginx_npm_network`. |
| `/portfolio/` | `portfolio-dashboard:80` | Static React app built with `base: '/portfolio/'`; `location = /portfolio` 301s to the slash form. |
| `/edifica/` | `edifica-web:80` | nginx serving the SPA and proxying `/api` to `edifica-backend`; `location = /edifica` 301s to the slash form. |
| `/edifica-dev/` | `edifica-dev-web:80` | Dev/demo edifica, same shape as `/edifica/`. |

> The trailing slash on `proxy_pass` is critical — it strips the `/ateneo-medico/` prefix so the backend receives clean paths (e.g. `/login`, `/messages`).

### Watchtower (two instances)

- **`watchtower`** (unscoped): **weekly**, Sunday 17:00, for third-party images. It skips any container that has a scope label.
- **`watchtower-own`** (`WATCHTOWER_SCOPE=own`): **hourly**, only for containers labelled
  `com.centurylinklabs.watchtower.scope=own`. Those are our own CI-built images: `edifica-backend`, `edifica-web`,
  `hermes`. A new own image needs both `watchtower.enable=true` and `watchtower.scope=own`.
- Both need `com.centurylinklabs.watchtower.enable=true` (label-enable mode). The `-own` instance carries its own
  scope label so the weekly one doesn't stop it as a duplicate.
- Always deploy with `docker compose --env-file ../.env up -d`. Without it the Telegram notification URL is
  empty, and **both** instances crash-loop on "Failed to initialize Shoutrrr notifications".

### Shared Networks

```bash
# Create once on the host
docker network create services_shared
docker network create media
```

### Docker Daemon (`/etc/docker/daemon.json`)

```json
{
  "userland-proxy": false,
  "no-new-privileges": true,
  "log-driver": "json-file",
  "log-opts": {
    "max-size": "10m",
    "max-file": "3"
  }
}
```

- `iptables` is **not** disabled — Docker manages its own NAT/masquerade rules so containers can reach the internet.
- `userland-proxy: false` — uses kernel hairpin NAT instead of a userland proxy process for port forwarding.
- `no-new-privileges: true` — prevents container processes from gaining new privileges via setuid/setgid.
- Log rotation is capped at 3 × 10 MB per container.

> After editing `daemon.json`, apply with `sudo systemctl restart docker` then redeploy affected stacks.

### Firewall (UFW)

UFW is active on the host. **Every new host port mapping must be whitelisted** or the service will be unreachable from the LAN.

```bash
# Allow a TCP port
sudo ufw allow <port>/tcp

# Allow TCP + UDP (e.g. BitTorrent)
sudo ufw allow <port>/tcp && sudo ufw allow <port>/udp

# Check current rules
sudo ufw status
```

Current whitelisted ports:

| Service | Port(s) | Protocol |
|---|---|---|
| Nginx Proxy Manager | 80, 81, 443 | TCP |
| Portainer | 9000 | TCP |
| n8n | 5678 | TCP |
| Emby | 8096 | TCP |
| Tdarr | 8265, 8266 | TCP |
| qBittorrent | 8080 | TCP |
| qBittorrent | 6881 | TCP + UDP |
| Sonarr | 8989 | TCP |
| Radarr | 7878 | TCP |
| Bazarr | 6767 | TCP |
| Prowlarr | 9696 | TCP |
| Seerr | 5055 | TCP |
| Evolution API | 8088 | TCP |
| MeTube | 8081 | TCP |
| MCP Gateway | 4781 | TCP |
| PostgreSQL (shared) | 5432 | TCP |
| Samba (SMB) | 139, 445 | TCP |
| Edifica Mailpit UI | 8025 | TCP |
| Edifica dev Mailpit UI | 8026 | TCP |
| Hermes dashboard | 9119 | TCP |

> When adding a new service, always update this table and run the `ufw allow` command before testing connectivity.

> `paywall-pdf` deliberately appears nowhere in this table: it only makes
> outbound connections (Telegram long polling), so it needs no port and no rule.

## Deployment Workflow

1. Edit/commit from workstation and push
2. SSH: `ssh damian@192.168.0.100`
3. Pull: `cd /home/damian/nucbox-g3-docker && git pull`
4. Deploy: `cd <service> && docker compose --env-file ../.env up -d`
5. Check: `docker compose logs -f`

## Architecture Notes

- All images are standard `linux/amd64` — no ARM compatibility concerns
- More powerful than a Pi: 16 GB RAM, Intel N150 handles transcoding better
- Timezone: `America/Montevideo`

## Useful Commands

```bash
# All running containers
docker ps

# Logs for a service
docker compose logs -f

# Update and restart
docker compose pull && docker compose up -d

# Resource usage
docker stats

# System cleanup
docker system prune -f
```
