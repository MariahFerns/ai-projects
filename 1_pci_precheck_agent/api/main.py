r"""The review API (FastAPI): the boundary between any front end and the agent.

    .venv\Scripts\uvicorn api.main:app --port 8000        local
    docker compose --profile api up -d --build            container (with the worker)
    http://localhost:8000/docs                            the interactive API documentation (OpenAPI)

Why an API when the Streamlit app could call the agent directly:
    - The front end can live elsewhere: the Streamlit UI can run on Streamlit Community Cloud while the agent,
      its database and its documents stay on our own machine, reached through a tunnel (deploy/hybrid/).
    - Every caller goes through the same checks: a signed token (components/auth.py), the role rules
      (agent/review_service.py), the input rail on the assistant. Nothing reaches the database directly.
    - It answers at once: a review takes minutes, so POST /reviews only saves the files and queues the
      first step (Redis + RQ). The client polls GET /reviews/{id}. Accept fast, work in the background.

Auth: every route except /health and /metrics needs "Authorization: Bearer <token>", a token issued with
    scripts\mcp_tokens.py issue <name> --for app --role assessor|lead
Metrics: with METRICS_PORT set (docker-compose.yml: 9100), Prometheus reads them on that internal port and
API_METRICS_ROUTE=off removes /metrics from the public port, so a tunnel to port 8000 (deploy/hybrid/) never
exposes them. Locally (no METRICS_PORT) they're at /metrics.
"""

import os
import re
import time

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.encoders import jsonable_encoder
from fastapi.responses import PlainTextResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel

from agent import review_jobs, review_service
from components import metrics, request_context
from components.auth import AuthError, User, analytics_scope, scope_to_list, verify_token

request_context.configure_logging()  # every API log line carries the request id

app = FastAPI(title="PCI DSS evidence precheck API", version="1.0",
              description="Submit evidence for prechecks, follow a review, rate the agent, and ask the assistant.")
METRICS_ROUTE = os.getenv("API_METRICS_ROUTE", "on").lower() == "on"


@app.on_event("startup")
def start_metrics() -> None:
    def queue_depth() -> float:  # computed when Prometheus scrapes, on whichever port it uses
        try:
            return review_jobs.get_queue().count
        except Exception:  # noqa: BLE001  (Redis down: report nothing rather than fail the scrape)
            return float("nan")
    metrics.QUEUE_DEPTH.set_function(queue_depth)
    metrics.start_metrics_server()  # the internal metrics port, when METRICS_PORT is set
bearer = HTTPBearer(auto_error=False)


def current_user(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)) -> User:
    try:
        return verify_token(credentials.credentials if credentials else "")
    except AuthError as exc:
        raise HTTPException(401, str(exc), headers={"WWW-Authenticate": "Bearer"}) from exc


# Which requests get a row in the `requests` table: the ones that change something. Reads (the app polls
# GET /reviews/{id} every few seconds) still get a request id, the response header and log lines, but no row,
# or the table would be mostly polling.
RECORDED = [("POST", re.compile(r"^/reviews$"), "start"), ("POST", re.compile(r"^/reviews/[^/]+/review$"), "review"),
            ("POST", re.compile(r"^/reviews/[^/]+/lead-decision$"), "lead_decision"),
            ("POST", re.compile(r"^/reviews/[^/]+/resume$"), "resume"), ("POST", re.compile(r"^/reviews/[^/]+/retry$"), "retry"),
            ("POST", re.compile(r"^/reviews/[^/]+/chat$"), "chat"), ("POST", re.compile(r"^/assistant$"), "assistant"),
            ("POST", re.compile(r"^/assistant/decision$"), "assistant_decision")]
REVIEW_IN_PATH = re.compile(r"^/reviews/([^/]+)")


@app.middleware("http")
async def count_requests(request: Request, call_next):
    """Every request: a request id (components/request_context.py), Prometheus counts, and for requests that
    change something, a row in `requests` with who, what, the outcome and the duration.

    The id comes from the caller's X-Request-ID header (so a client can match its own logs to ours) or is minted
    here, and is always sent back in the response's X-Request-ID header. It is set in a context variable before
    the route runs, so everything below (the queue, the logs, guardrail events) picks it up."""
    started = time.perf_counter()
    request_id = request.headers.get(request_context.HEADER) or request_context.new_request_id()
    path = request.url.path
    in_path = REVIEW_IN_PATH.match(path)
    request_context.set_request(request_id, in_path.group(1) if in_path else None)
    kind = next((k for method, pattern, k in RECORDED if request.method == method and pattern.match(path)), None)
    if kind:
        user = _user_from_header(request)
        request_context.record(request_id, kind=kind, source="api", thread_id=in_path.group(1) if in_path else None,
                               user_name=user.name if user else None, role=user.role if user else None,
                               route=f"{request.method} {path}")
    response = await call_next(request)
    route = getattr(request.scope.get("route"), "path", "unmatched")
    metrics.API_REQUESTS.labels(request.method, route, str(response.status_code)).inc()
    metrics.API_LATENCY.labels(request.method, route).observe(time.perf_counter() - started)
    if kind:
        request_context.finish(request_id, http_status=response.status_code,
                               duration_ms=int((time.perf_counter() - started) * 1000),
                               error=None if response.status_code < 400 else f"HTTP {response.status_code}")
    response.headers[request_context.HEADER] = request_id
    return response


def _user_from_header(request: Request) -> User | None:
    """Who is calling, for the request record only (the routes still check the token themselves)."""
    auth = request.headers.get("authorization", "")
    try:
        return verify_token(auth.removeprefix("Bearer ").strip()) if auth.startswith("Bearer ") else None
    except AuthError:
        return None


# ---------- operations ----------

@app.get("/health")
def health() -> dict:
    """Postgres and Redis reachable? 503 if not (for the container healthcheck and the tunnel's checks)."""
    checks = {}
    try:
        from storage import pg_records as records
        records._execute("SELECT 1")
        checks["postgres"] = "ok"
    except Exception as exc:  # noqa: BLE001
        checks["postgres"] = f"error: {type(exc).__name__}"
    try:
        review_jobs.redis_connection().ping()
        checks["redis"] = "ok"
    except Exception as exc:  # noqa: BLE001
        checks["redis"] = f"error: {type(exc).__name__}"
    if any(v != "ok" for v in checks.values()):
        raise HTTPException(503, checks)
    return checks


@app.get("/metrics", include_in_schema=False)
def prometheus_metrics() -> PlainTextResponse:
    if not METRICS_ROUTE:
        raise HTTPException(404)
    return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/me")
def me(user: User = Depends(current_user)) -> dict:
    """Who the token belongs to. clients: the assigned client ids, or null for all (a lead)."""
    return {"name": user.name, "role": user.role, "clients": scope_to_list(analytics_scope(user))}


@app.get("/clients")
def clients(user: User = Depends(current_user)) -> list[dict]:
    """The clients this user may start a review for (all for a lead)."""
    return review_service.clients_for(user)


# ---------- reviews ----------

@app.get("/reviews")
def list_reviews(limit: int = 20, user: User = Depends(current_user)) -> list[dict]:
    return jsonable_encoder(review_service.list_reviews(min(limit, 100)))


@app.post("/reviews", status_code=202)
async def start_review(files: list[UploadFile] = File(...), client_id: str = Form(...),
                       user: User = Depends(current_user)) -> dict:
    """Upload one evidence package (PDF, DOCX, PNG, JPG, XLSX or CSV files) for one client (GET /clients: the
    ones this user may choose; 403 for another). 202 Accepted: the review runs in the background."""
    allowed = (".pdf", ".docx", ".png", ".jpg", ".jpeg", ".xlsx", ".csv")  # the same list as components/document_loader.SUPPORTED
    if not all(f.filename and f.filename.lower().endswith(allowed) for f in files):
        raise HTTPException(415, "Only PDF, DOCX, PNG, JPG, XLSX and CSV files")
    content = [(f.filename, await f.read()) for f in files]
    if sum(len(c) for _, c in content) > 25 * 1024 * 1024:
        raise HTTPException(413, "At most 25 MB per review")
    # async def (to await the upload), but start_review blocks: it writes files, Postgres and Redis.
    # Called directly it would hold FastAPI's single event loop, and every other request would wait.
    # run_in_threadpool moves it to the same thread pool FastAPI uses for the plain `def` routes.
    try:
        thread_id = await run_in_threadpool(review_service.start_review, content, user, "app", client_id)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    return {"thread_id": thread_id, "status": "queued"}


@app.get("/reviews/{thread_id}")
def review_state(thread_id: str, user: User = Depends(current_user)) -> dict:
    return jsonable_encoder(review_service.review_state(thread_id))


@app.get("/reviews/{thread_id}/trail")
def review_trail(thread_id: str, user: User = Depends(current_user)) -> dict:
    """Everything that happened to a review, for debugging: requests, worker attempts, LLM calls with their
    tokens, guardrail decisions, tokens per model and a Langfuse link (agent/review_service.review_trail).
    Leads only: it shows who did what, and internal errors."""
    if not user.is_lead:
        raise HTTPException(403, "Only a lead assessor can see a review's trail")
    return jsonable_encoder(review_service.review_trail(thread_id))


class Ratings(BaseModel):
    ratings: list[dict]


@app.post("/reviews/{thread_id}/review", status_code=202)
def submit_review(thread_id: str, body: Ratings, user: User = Depends(current_user)) -> dict:
    """The assessor's ratings. An assessor's fail -> pass override is held for a lead (status awaiting_lead)."""
    return _queued(lambda: review_service.submit_review(thread_id, body.ratings, user))


class Decision(BaseModel):
    approve: bool


@app.post("/reviews/{thread_id}/lead-decision", status_code=202)
def decide_pending(thread_id: str, body: Decision, user: User = Depends(current_user)) -> dict:
    if not user.is_lead:
        raise HTTPException(403, "Only a lead assessor can approve or reject held ratings")
    return _queued(lambda: review_service.decide_pending(thread_id, body.approve, user))


@app.post("/reviews/{thread_id}/resume", status_code=202)
def resume(thread_id: str, payload: dict, user: User = Depends(current_user)) -> dict:
    """Answers the document-type question or the report request: the payload the interrupt expects."""
    return _queued(lambda: review_service.resume(thread_id, payload) or {"status": "queued"})


@app.post("/reviews/{thread_id}/retry", status_code=202)
def retry(thread_id: str, user: User = Depends(current_user)) -> dict:
    return _queued(lambda: review_service.retry(thread_id) or {"status": "queued"})


def _queued(action) -> dict:
    try:
        return action()
    except review_jobs.JobActive as exc:
        raise HTTPException(409, "A step of this review is already queued or running") from exc
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


# ---------- the review chat ----------

class Question(BaseModel):
    question: str


@app.get("/reviews/{thread_id}/chat")
def chat_history(thread_id: str, user: User = Depends(current_user)) -> list[dict]:
    from agent import chat
    return chat.history(thread_id)


@app.post("/reviews/{thread_id}/chat")
def chat_ask(thread_id: str, body: Question, user: User = Depends(current_user)) -> dict:
    from agent import chat
    # "context" (the raw tool output, for scripts/eval_chat.py) stays server-side: only the answer passed the output rail
    return {k: v for k, v in chat.ask(thread_id, body.question).items() if k != "context"}


@app.delete("/reviews/{thread_id}/chat", status_code=204)
def chat_clear(thread_id: str, user: User = Depends(current_user)) -> None:
    from agent import chat
    chat.clear(thread_id)


# ---------- the assessor assistant (supervisor) ----------

class AssistantQuestion(BaseModel):
    question: str
    session_id: str
    review_thread_id: str | None = None


class ActionDecision(BaseModel):
    session_id: str
    approve: bool
    owner: str | None = None  # whose conversation, when a lead decides on an assessor's request


@app.post("/assistant")
def assistant_ask(body: AssistantQuestion, user: User = Depends(current_user)) -> dict:
    """One question to the supervisor: routed to one specialist. An action (a Jira ticket) comes back as
    pending_action and waits for a lead's decision (POST /assistant/decision)."""
    from agent import supervisor
    try:
        return jsonable_encoder(supervisor.ask(body.question, user, body.session_id, body.review_thread_id))
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/assistant/decision")
def assistant_decide(body: ActionDecision, user: User = Depends(current_user)) -> dict:
    if not user.is_lead:
        raise HTTPException(403, "Only a lead assessor can approve or reject this action")
    from agent import supervisor
    return jsonable_encoder(supervisor.decide(user, body.session_id, body.approve, body.owner))


@app.get("/stats/thumbs-down")
def thumbs_down(user: User = Depends(current_user)) -> dict:
    from storage import pg_records as records
    return records.thumbs_down_by_cause()
