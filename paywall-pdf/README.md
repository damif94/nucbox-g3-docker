# paywall-pdf

Send a link to Telegram, get the article back as a clean **PDF cut to the phone
screen** — the phone substitute for the *Bypass Paywalls Clean* Chrome
extension, which mobile Chrome can't run.

```
phone ──link──▶ Telegram ──long poll──▶ paywall-pdf ──▶ headless Chromium + BPC
                    ◀─────── PDF ─────────────────────────────────┘
```

> EPUB stays one command away (`/epub`), and is still the better format for an
> e-reader — see [Why EPUB is still there](#why-epub-is-still-there).

## How it works

One long-lived headless Chromium runs with the BPC extension loaded. For each
link, four extractors race and **the one that recovers the most article text
wins** — different paywalls break in different ways, so no single method covers
everything:

| Engine | What it does | Beats |
|---|---|---|
| `bpc` | Chromium + extension, Readability on the live DOM | Real client-side paywalls (economist.com) |
| `bpc-html` | Same page, re-parsed as static HTML | Pages whose live DOM confuses Readability |
| `static` | Plain HTTP fetch, no JS at all | Paywalls whose JS *deletes* server-rendered text (elobservador.com.uy, wired.com) |
| `archive` | archive.today snapshot | Sites blocking us at the edge (wsj.com returns HTTP 401) |

Extraction uses Mozilla Readability, falling back to a densest-paragraph-container
heuristic when Readability misjudges the page.

Before an extraction is allowed to compete it has to look like an article at
all. An anti-bot interstitial is prose too: The Telegraph's Akamai/TollBit
notice ("Access Issue Help", served with HTTP 402) parses as a clean
888-character article, sails past `MIN_ARTICLE_CHARS` and wins the race against
engines that got nothing. So a candidate is dropped when the navigation
returned 4xx/5xx, or — for extractions under `BLOCK_MAX_CHARS` (2500) — when it
matches a wall marker (TollBit, `ak_ref_id`, "checking your browser",
"verify you are human"…). The length guard keeps an article *about* bot walls
from being thrown out for quoting one. Dropping the wall is what lets the
archive fallback fire: the same Telegraph link then comes back whole, 7,848
chars via `archive`. When everything is dropped and archive.today has no copy,
the bot says which engine hit what instead of sending a PDF of the wall.

The winner is then packaged as an
EPUB 3 (see below), or — for `/pdf` and `/raw` — re-typeset into a print
stylesheet (serif, images capped) and printed via CDP `Page.printToPDF`.

Two details matter more than they look:

- **`channel="chromium"`** — Playwright's default `headless_shell` binary cannot
  load extensions at all.
- **The user agent has `Headless` stripped**, plus
  `--disable-blink-features=AutomationControlled`. Without this, Cloudflare and
  Akamai serve a challenge page instead of the article; with it, The Economist
  went from 0 to 8,000 characters.

BPC registers its ~800 blocking rules dynamically from an MV3 service worker, so
startup waits for those rules to be live before accepting any job.

## PDF page size

`Page.printToPDF` measures paper in inches and lays the page out at 96 CSS px
per inch, so a **375/96 × 812/96 in** page *is* the iPhone 13 mini viewport
(375 × 812 pt): one PDF page is exactly one screenful, with nothing to
pinch-zoom or pan. That is the `iphone` profile, and the default.

| Name | Size | | Name | Size |
|---|---|---|---|---|
| `iphone` | 99 × 215 mm (13 mini screen) | | `a5` | 148 × 210 mm |
| `a4` | 210 × 297 mm | | `a6` | 105 × 148 mm |
| `letter` | 216 × 279 mm | | `legal` | 216 × 356 mm |

Any request can name one: `/pdf a4 <link>`, `/raw a5 <link>` (also `carta`,
`oficio`, `iphone13mini`). Only the word right after the command is read as a
size — a forwarded link with prose in front of it would otherwise have its
first word taken for a botched size name. EPUB ignores the argument and says
so, since a reflowable book has no page size.

Typography is **interpolated between two hand-tuned ends** — the phone page
(99 mm wide, 11 pt, ragged right) and A4 (210 mm, 12 pt, justified) — so
margins, type scale and the image height cap land consistently on any size
instead of each needing its own table. Values outside that span are clamped,
not extrapolated: type does not keep shrinking sensibly below a phone screen.
A new size is therefore one line in `config.PAGE_SIZES_IN`.

`/raw` has no stylesheet of ours, so it takes the paper from `pdf_opts()` —
which also makes the captured page re-flow at that width, i.e. the site's own
mobile layout on the narrow profiles.

`PAYWALL_PDF_PAGE` sets the default for a request that names no size, and
`PAYWALL_DEFAULT_FORMAT=epub` goes back to books by default.

> Blink shrinks the whole document to fit its widest unbreakable box, so a page
> with a wide table (a Wikipedia infobox, say) comes out scaled down — the
> narrower the paper, the more visible that is.

## Why EPUB is still there

A PDF has fixed pages: sizing them to the iPhone 13 mini makes it the right
format *on that phone*, and the wrong one everywhere else. EPUB reflows to
whatever device opens it, and the reader's
own font, size, margins and dark mode all keep working — so the stylesheet
deliberately sets **no** body colour, background or font size, and styles only
small meta text in tones that survive inversion.

Building a valid book takes more than renaming the output:

- **XHTML, not HTML.** EPUB is XML and a reader will reject a malformed file, so
  the document is serialised with `XMLSerializer` over the browser's own parsed
  DOM rather than assembled from strings.
- **Images are files inside the zip**, not URLs — a book has to read offline. The
  bytes are captured from the responses the render page already downloaded;
  re-fetching them afterwards doubles the traffic and earns HTTP 429 from image
  CDNs (that cost 105 of 115 images on a test page before it was fixed).
- **WebP and AVIF are transcoded to JPEG.** Most news CDNs serve them and many
  e-readers still can't decode them. Oversized photos are scaled to 1200px in
  the same pass; PNGs stay PNG so transparency survives, and GIF/SVG are left
  alone so animation and vectors are not destroyed.
- **Every book gets a cover** — a rendered title card, since e-reader libraries
  are browsed by cover and an article without one is hard to find again.
- Both an EPUB 3 `nav.xhtml` and an EPUB 2 `toc.ncx` ship, so older devices
  still get a table of contents.

## Usage

Message the bot:

- `<link>` — clean reading-mode PDF, phone-sized (several links per message is
  fine; `/pdf` does the same thing explicitly)
- `/pdf [size] <link>` — same, on any page size (`/pdf a4 <link>`; see above)
- `/epub <link>` — the same article, as an EPUB
- `/raw [size] <link>` — the page printed as-is, ads and all (PDF: reproducing
  the page visually is not something EPUB can express)
- `/start`, `/help` — the command index, generated from `main.COMMANDS` — the
  same list the bot publishes to Telegram's menu button via `setMyCommands`
- `/status` — extension version, rule count, counters, default page size
- `/update` — pull the newest BPC build and restart the browser

Only chat IDs in `PAYWALL_ALLOWED_CHAT_IDS` (default: `TELEGRAM_CHAT_ID`) are
served; anything else is logged and dropped.

## HTTP API (MCP gateway)

Next to the bot, the same process serves an internal HTTP API on port 8000
(`app/api.py`), used by the homelab MCP gateway's `paywall` module
(`mcp/mcp-server/mcps/paywall.py`). Both share the one browser; `Renderer`
runs their jobs one at a time.

| Route | Auth | What |
|---|---|---|
| `POST /article {url}` | `X-Api-Key` | Winning extraction as Markdown text + title, site, byline, engine |
| `POST /file {url, format, page, raw}` | `X-Api-Key` | Builds the PDF/EPUB, stores it under `/data/files/<token>/` and returns a download link |
| `GET /status`, `POST /update-extension` | `X-Api-Key` | Same as `/status` and `/update` in chat |
| `GET /files/<token>/<name>` | none | The file; public through mcp-router at `https://mcp.damianferencz.org/files/…` |
| `GET /health` | none | Liveness |

- `PAYWALL_API_KEY` (in `../.env`) guards everything but `/files` and `/health`.
  The container joins `services_shared` so `mcp-server` and `mcp-router` reach
  it; port 8000 is not published on the host.
- Download links carry a 32-character random token; files are deleted after
  `PAYWALL_FILES_TTL_H` (24) hours.
- An extraction is cached for `EXTRACT_CACHE_S` (30 min): reading an article and
  then asking for its PDF loads the page once.
- `PAYWALL_TELEGRAM_ENABLED=0` turns the bot off and keeps the API running.

## Deploy

```bash
cd paywall-pdf
docker compose --env-file ../.env up -d --build
docker compose logs -f
```

No published ports and no UFW rule: the bot reaches Telegram by outbound long
polling, so nothing new is exposed on the LAN.

State lives in `/srv/data/paywall-pdf/`:

- `extension/` — unpacked BPC, refreshed in place (weekly, or on `/update`)
- `profile/` — Chrome profile; persists extension state and any site logins
- `debug/` — CLI output, swept after 7 days

## Debugging without Telegram

```bash
docker compose --env-file ../.env run --rm --entrypoint python3 paywall-pdf \
  cli.py "https://example.com/article" [--pdf] [--epub] [--raw] [--size=a4]
```

Writes to `/srv/data/paywall-pdf/debug/` and logs which engine won and why.

Pass `-e PROFILE_DIR=/tmp/testprofile` to test while the bot is running —
otherwise the CLI clears the live container's Chrome profile lock and both
processes open the same profile at once.

## Known limits

- Sites that block datacenter *and* residential automation still fail; they fall
  through to archive.today, which itself rate-limits (HTTP 429) and may only
  hold an older snapshot.
- **telegraph.co.uk now blocks us at the edge** (Akamai + TollBit, HTTP 402 for
  both the browser and the plain fetch — BPC's rule for it only blocks Piano's
  `tinypass.com`, which no longer is where the wall lives). It works only
  through archive.today, and its Googlebot retry burns 30s on a read timeout
  before the fallback starts.
- BPC is bound to `host_permissions` for ~970 domains. Anything outside that
  list only gets the generic engines.
- Renders are serialised (one at a time) — this box has 4 cores.
- Articles are capped at 40 embedded images (`EPUB_MAX_IMAGES`); past that it is
  gallery cruft that only bloats the book.
- The EPUB is a single chapter. Splitting long articles into sections would give
  nicer navigation, but no reader needs it for one article.
