"""MCP gateway backend.

Every module in mcps/ that defines register(mcp) becomes its own MCP server,
mounted at /<module-name> (underscores become dashes: my_mod.py -> /my-mod),
and all of them together at /homelab.
Adding an integration is just dropping a file in mcps/ and rebuilding.

register() may return {"routes": [...], "background": async_fn} to also serve
plain HTTP routes and run a task for the life of the server.
"""

import asyncio
import importlib
import logging
import os
import pkgutil
from contextlib import AsyncExitStack, asynccontextmanager

import uvicorn
from fastmcp import FastMCP
from starlette.applications import Starlette
from starlette.routing import Mount

import mcps

PORT = int(os.environ.get("PORT", "3000"))
HOST = os.environ.get("HOST", "0.0.0.0")

log = logging.getLogger("mcp-gateway")
logging.basicConfig(level=logging.INFO)


AGGREGATE = "homelab"  # route that bundles every module into one MCP server


ROUTES = []  # plain HTTP routes contributed by modules
BACKGROUND = []  # async functions run while the server is up


class HideUploadTokens(logging.Filter):
    """Drop access-log lines for /u/<token>: the token is a credential."""

    def filter(self, record: logging.LogRecord) -> bool:
        return "/u/" not in record.getMessage()


def load_modules() -> dict[str, FastMCP]:
    """Import every mcps/<name>.py and build one FastMCP server per module."""
    servers = {}
    for info in sorted(pkgutil.iter_modules(mcps.__path__), key=lambda m: m.name):
        if info.name.startswith("_"):
            continue
        route = info.name.replace("_", "-")
        if route == AGGREGATE:
            log.error("skipping module %r: name is reserved for the aggregate server", route)
            continue
        module = importlib.import_module(f"mcps.{info.name}")
        register = getattr(module, "register", None)
        if register is None:
            continue
        mcp = FastMCP(route)
        try:
            extra = register(mcp) or {}
        except Exception:
            # A module with missing config (e.g. an unset env var) must not take
            # the other integrations down with it.
            log.exception("skipping MCP %r: register() failed", route)
            continue
        servers[route] = mcp
        ROUTES.extend(extra.get("routes", []))
        if "background" in extra:
            BACKGROUND.append(extra["background"])
        log.info("mounted MCP /%s", route)
    return servers


SERVERS = load_modules()

# /homelab: one MCP with every module mounted under its own namespace, so
# tools show up as <module>_<tool> (e.g. n8n_list_workflows). Lets a client
# add a single connector instead of one per module.
homelab = FastMCP(
    AGGREGATE,
    instructions="Homelab tools. Each tool is prefixed with the service it "
    "controls: " + ", ".join(SERVERS) + ".",
)
for route, server in SERVERS.items():
    homelab.mount(server, namespace=route.replace("-", "_"))
log.info("mounted MCP /%s (%s)", AGGREGATE, ", ".join(SERVERS))

APPS = {
    route: server.http_app(path="/", transport="streamable-http")
    for route, server in {**SERVERS, AGGREGATE: homelab}.items()
}


@asynccontextmanager
async def lifespan(app):
    # Added here because uvicorn sets up its loggers after this file is imported.
    logging.getLogger("uvicorn.access").addFilter(HideUploadTokens())
    async with AsyncExitStack() as stack:
        for sub in APPS.values():
            await stack.enter_async_context(sub.lifespan(app))
        tasks = [asyncio.create_task(fn()) for fn in BACKGROUND]
        yield
        for t in tasks:
            t.cancel()


app = Starlette(
    routes=ROUTES + [Mount(f"/{route}", app=sub) for route, sub in APPS.items()],
    lifespan=lifespan,
)

if __name__ == "__main__":
    uvicorn.run(app, host=HOST, port=PORT)
