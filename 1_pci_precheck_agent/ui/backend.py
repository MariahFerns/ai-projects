"""How the Streamlit app reaches the agent: directly (LocalBackend) or through the review API (RemoteBackend).

    no API_URL set   LocalBackend: the app calls agent/review_service.py in its own process (needs the
                     database, Redis and the project's code next to it: the normal local setup)
    API_URL=https://…  RemoteBackend: every call is an HTTP request to the API (api/main.py) with the user's
                     token. The app then needs no database or model at all, so it can run on Streamlit
                     Community Cloud while the agent stays on our own machine (deploy/hybrid/).

Both offer the same methods, so app.py doesn't know which one it has.
"""

import os
from datetime import datetime

from components.auth import User


class Busy(Exception):
    """A step of this review is already queued or running."""


class Forbidden(Exception):
    """The signed-in user's role doesn't allow this."""


def api_url() -> str | None:
    """API_URL from the environment or Streamlit secrets (Streamlit Cloud keeps settings in secrets)."""
    url = os.getenv("API_URL")
    if not url:
        try:
            import streamlit as st
            url = st.secrets.get("API_URL")
        except Exception:  # noqa: BLE001  (no secrets file: local mode)
            url = None
    return url.rstrip("/") if url else None


def parse_time(value):
    """Job times are datetimes locally and ISO strings over the API."""
    return datetime.fromisoformat(value) if isinstance(value, str) else value


class LocalBackend:
    def __init__(self, user: User):
        self.user = user

    def _recorded(self, kind: str, thread_id: str | None, action):
        """Runs one user action as a recorded request (components/request_context.py): the same row the API
        writes for its requests, so the trail looks the same whichever way the app is connected."""
        from components import request_context
        with request_context.request(kind, "app", thread_id=thread_id, user_name=self.user.name,
                                     role=self.user.role) as req:
            result = action()
            if kind == "start":
                req["thread_id"] = result  # a new review's id is only known now
            return result

    def list_reviews(self, limit: int = 20) -> list[dict]:
        from agent import review_service
        return review_service.list_reviews(limit)

    def thumbs_down(self) -> dict:
        from storage import pg_records as records
        return records.thumbs_down_by_cause()

    def clients(self) -> list[dict]:
        from agent import review_service
        return review_service.clients_for(self.user)

    def start_review(self, files: list[tuple[str, bytes]], client_id: str) -> str:
        from agent import review_service
        return self._recorded("start", None, lambda: self._call(
            lambda: review_service.start_review(files, self.user, client_id=client_id)))

    def trail(self, thread_id: str) -> dict:
        if not self.user.is_lead:
            raise Forbidden("Only a lead assessor can see a review's trail")
        from agent import review_service
        return review_service.review_trail(thread_id)

    def state(self, thread_id: str) -> dict:
        from agent import review_service
        return review_service.review_state(thread_id)

    def job(self, thread_id: str) -> dict | None:
        from agent import review_jobs
        return review_jobs.job_status(thread_id)

    def _call(self, action):
        from agent import review_jobs
        try:
            return action()
        except review_jobs.JobActive as exc:
            raise Busy() from exc
        except PermissionError as exc:
            raise Forbidden(str(exc)) from exc

    def submit_review(self, thread_id: str, ratings: list[dict]) -> dict:
        from agent import review_service
        return self._recorded("review", thread_id, lambda: self._call(
            lambda: review_service.submit_review(thread_id, ratings, self.user)))

    def decide_pending(self, thread_id: str, approve: bool) -> dict:
        from agent import review_service
        return self._recorded("lead_decision", thread_id, lambda: self._call(
            lambda: review_service.decide_pending(thread_id, approve, self.user)))

    def resume(self, thread_id: str, payload) -> None:
        from agent import review_service
        self._recorded("resume", thread_id, lambda: self._call(lambda: review_service.resume(thread_id, payload)))

    def retry(self, thread_id: str) -> None:
        from agent import review_service
        self._recorded("retry", thread_id, lambda: self._call(lambda: review_service.retry(thread_id)))

    def chat_history(self, thread_id: str) -> list[dict]:
        from agent import chat
        return chat.history(thread_id)

    def chat_ask(self, thread_id: str, question: str) -> dict:
        from agent import chat
        return self._recorded("chat", thread_id, lambda: chat.ask(thread_id, question))

    def chat_clear(self, thread_id: str) -> None:
        from agent import chat
        chat.clear(thread_id)

    def assistant_ask(self, question: str, session_id: str, review_thread_id: str | None = None) -> dict:
        from agent import supervisor
        return self._recorded("assistant", review_thread_id,
                              lambda: supervisor.ask(question, self.user, session_id, review_thread_id))

    def assistant_decide(self, session_id: str, approve: bool, owner: str | None = None) -> dict:
        if not self.user.is_lead:
            raise Forbidden("Only a lead assessor can approve or reject this action")
        from agent import supervisor
        return self._recorded("assistant_decision", None, lambda: supervisor.decide(self.user, session_id, approve, owner))


class RemoteBackend:
    def __init__(self, url: str, token: str):
        import httpx

        self.client = httpx.Client(base_url=url, headers={"Authorization": f"Bearer {token}"}, timeout=120)

    def _send(self, method: str, path: str, **kwargs):
        from components.request_context import HEADER, new_request_id
        # Our own request id on every call: the API records it and returns it, so an error shown in the app can
        # be found in the API's records and logs
        response = self.client.request(method, path, headers={HEADER: new_request_id()}, **kwargs)
        if response.status_code == 409:
            raise Busy()
        if response.status_code == 403:
            raise Forbidden(response.json().get("detail", "Not allowed"))
        response.raise_for_status()
        return response.json() if response.content else None

    def me(self) -> dict:
        return self._send("GET", "/me")

    def list_reviews(self, limit: int = 20) -> list[dict]:
        return self._send("GET", "/reviews", params={"limit": limit})

    def thumbs_down(self) -> dict:
        return self._send("GET", "/stats/thumbs-down")

    def clients(self) -> list[dict]:
        return self._send("GET", "/clients")

    def start_review(self, files: list[tuple[str, bytes]], client_id: str) -> str:
        return self._send("POST", "/reviews", data={"client_id": client_id},
                          files=[("files", (name, content)) for name, content in files])["thread_id"]

    def state(self, thread_id: str) -> dict:
        return self._send("GET", f"/reviews/{thread_id}")

    def trail(self, thread_id: str) -> dict:
        return self._send("GET", f"/reviews/{thread_id}/trail")

    def job(self, thread_id: str) -> dict | None:
        return self.state(thread_id)["job"]

    def submit_review(self, thread_id: str, ratings: list[dict]) -> dict:
        return self._send("POST", f"/reviews/{thread_id}/review", json={"ratings": ratings})

    def decide_pending(self, thread_id: str, approve: bool) -> dict:
        return self._send("POST", f"/reviews/{thread_id}/lead-decision", json={"approve": approve})

    def resume(self, thread_id: str, payload) -> None:
        self._send("POST", f"/reviews/{thread_id}/resume", json=payload)

    def retry(self, thread_id: str) -> None:
        self._send("POST", f"/reviews/{thread_id}/retry")

    def chat_history(self, thread_id: str) -> list[dict]:
        return self._send("GET", f"/reviews/{thread_id}/chat")

    def chat_ask(self, thread_id: str, question: str) -> dict:
        return self._send("POST", f"/reviews/{thread_id}/chat", json={"question": question})

    def chat_clear(self, thread_id: str) -> None:
        self._send("DELETE", f"/reviews/{thread_id}/chat")

    def assistant_ask(self, question: str, session_id: str, review_thread_id: str | None = None) -> dict:
        return self._send("POST", "/assistant", json={"question": question, "session_id": session_id,
                                                      "review_thread_id": review_thread_id})

    def assistant_decide(self, session_id: str, approve: bool, owner: str | None = None) -> dict:
        return self._send("POST", "/assistant/decision", json={"session_id": session_id, "approve": approve, "owner": owner})


def sign_in(token: str) -> User:
    """Checks a token: locally with the public key, or by asking the API who it belongs to."""
    url = api_url()
    if url:
        info = RemoteBackend(url, token).me()
        # null = all clients (a lead). An API without the field (older) gives none: fail closed
        clients = info.get("clients", [])
        return User(info["name"], info["role"], None if clients is None else frozenset(clients))
    from components.auth import verify_token
    return verify_token(token)


def get_backend(user: User, token: str):
    url = api_url()
    return RemoteBackend(url, token) if url else LocalBackend(user)
