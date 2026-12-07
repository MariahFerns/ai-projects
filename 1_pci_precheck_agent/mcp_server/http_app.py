r"""The remote MCP server: mcp_server/server.py over Streamable HTTP, as it runs in production.

Started by the "mcp" container (Dockerfile.mcp, docker-compose.yml profile "mcp"):
    docker compose --profile mcp up -d --build        -> http://localhost:8765/mcp (token required)
Or locally, for debugging (with the same environment variables set):
    .venv\Scripts\python mcp_server\http_app.py

What makes it production-shaped rather than `fastmcp run --transport http`:
    - Fails closed: it refuses to start without token verification (MCP_JWT_PUBLIC_KEY_FILE). An
      unauthenticated server reachable over a network would hand review data to anyone who finds the URL.
      MCP_ALLOW_NO_AUTH=true overrides this for local experiments only, and logs a loud warning.
    - Stateless HTTP: every request stands alone (no session kept in this process's memory), so several
      copies can run behind a load balancer and any copy can answer any request; a restart loses nothing.
    - A plain ASGI app (`app`) run by uvicorn: the standard way to serve Python web apps, so the usual
      tooling (workers, proxy headers, timeouts) applies.
    - Host check: requests must name an allowed host (MCP_ALLOWED_HOSTS), which blocks DNS-rebinding
      attacks where a web page in someone's browser tries to reach a server on their network.
    - TLS is NOT handled here: in production a reverse proxy or load balancer (nginx, Caddy, a cloud load
      balancer, an ingress) terminates HTTPS and forwards plain HTTP to this container. Tokens must never
      travel over plain HTTP outside the machine or private network.
    - GET /health for the container health check and the load balancer.
"""

import logging
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import uvicorn  # noqa: E402

from mcp_server.server import mcp  # noqa: E402

log = logging.getLogger("pci_precheck.mcp")

if mcp.auth is None:
    if os.getenv("MCP_ALLOW_NO_AUTH", "").lower() != "true":
        sys.exit("Refusing to start the HTTP MCP server without authentication: set MCP_JWT_PUBLIC_KEY_FILE "
                 "(see scripts/mcp_tokens.py), or MCP_ALLOW_NO_AUTH=true for a local experiment.")
    logging.basicConfig()
    log.warning("MCP server running WITHOUT authentication (MCP_ALLOW_NO_AUTH=true). Local use only.")

# Host names clients may use to reach the server (the Host header, port ignored; * wildcards allowed,
# e.g. "*.example.com"). Behind a proxy: the public name, e.g. "mcp.example.com".
allowed_hosts = [h.strip() for h in os.getenv("MCP_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if h.strip()]

app = mcp.http_app(
    path="/mcp",
    stateless_http=True,
    allowed_hosts=allowed_hosts,
)

if __name__ == "__main__":
    uvicorn.run(
        app,
        host=os.getenv("MCP_HOST", "127.0.0.1"),  # the container sets 0.0.0.0; outside one, stay local
        port=int(os.getenv("MCP_PORT", "8765")),
        proxy_headers=True,  # trust X-Forwarded-* from the TLS proxy in front (client IP, https scheme)
        forwarded_allow_ips=os.getenv("MCP_FORWARDED_ALLOW_IPS", "127.0.0.1"),
    )
