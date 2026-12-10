# Hybrid deployment: hosted UI, agent on your own machine

The review UI runs on **Streamlit Community Cloud** (free). The agent, its database, the uploaded evidence and the models stay on **your machine** in Docker. A **Cloudflare quick tunnel** gives the local API a public `https://…trycloudflare.com` address, with no open port on your router and no domain to buy.

```
browser ──https──► Streamlit Community Cloud (app.py, API_URL from secrets)
                        │ https + a signed token per user
                        ▼
                Cloudflare quick tunnel ──► api:8000 (FastAPI) ──► Redis queue ──► worker(s)
                                              │                                    │
                                              └──────────── Postgres + pgvector ◄──┘   (all on your machine)
```

**Why this split:** client evidence and the agent's data never leave your machine; only the screens are hosted. The UI needs no database or models (`ui/backend.py` → `RemoteBackend`), so its install is small (`deploy/hybrid/requirements.txt`).

## What is exposed, and what isn't
- **Only the API's port 8000** goes through the tunnel. Every route there needs a signed token (`components/auth.py`), except `/health`.
- **`/metrics` isn't there:** in Compose the API serves metrics on port 9100 for Prometheus and `API_METRICS_ROUTE=off` removes them from 8000.
- **Not exposed:** Postgres, Redis, Grafana, Prometheus, the MCP server and the workers stay on the Docker network.
- **The tunnel address changes** every time the `tunnel` container starts (quick tunnels are for demos). For a fixed address, use a named Cloudflare tunnel with your own domain: the rest stays the same.

## Steps
1. **Start the stack with the tunnel:**
   ```
   docker compose --profile api --profile worker --profile hybrid up -d --build
   docker logs pci_precheck_tunnel 2>&1 | findstr trycloudflare
   ```
   Note the `https://<words>.trycloudflare.com` address. Check it: `https://<words>.trycloudflare.com/health` → `{"postgres":"ok","redis":"ok"}`.
2. **Push the project to GitHub** (your repository, your decision).
3. **Create the Streamlit app.** On https://share.streamlit.io, choose *Create app* and pick the repository and branch.
   - **Main file path:** `1_pci_precheck_agent/deploy/hybrid/streamlit_app.py` (the project is a folder in the repository). Streamlit Cloud then installs `deploy/hybrid/requirements.txt`, the UI packages only.
   - **Secrets** (*Advanced settings*): the content of [secrets.toml.example](secrets.toml.example) with your tunnel address.
   - **Theme (optional):** Streamlit Cloud reads `.streamlit/config.toml` from the root of the repository, not from the project folder. Copy [the project's config.toml](../../.streamlit/config.toml) there to get the same colours and no *Deploy* button. Without it the app works the same; the layout and verdict styles come from `ui/theme.py`.
4. **Issue a token for each user:** `.venv\Scripts\python scripts\mcp_tokens.py issue alice@example.com --for app --role lead`. They paste it on the sign-in screen.
5. **When the tunnel restarts,** update `API_URL` in the app's secrets. Streamlit reloads the app.

## Limits
- **Uploads go through the tunnel to the API (25 MB per review).** Reviews run on your machine, so it must be on and Docker running for the hosted UI to work.
- **The analytics and thumbs-down pages read the database directly,** so they're available only in the local app (`streamlit run app.py`). The hosted UI says so on those pages. The review screens and the 🧭 Assistant work through the API.
