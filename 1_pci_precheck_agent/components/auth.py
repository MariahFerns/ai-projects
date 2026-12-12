"""Who is signed in, and what their role allows: shared by the API (api/) and the Streamlit app.

Sign-in uses the same RS256 tokens as the MCP server (scripts/mcp_tokens.py), with a different audience, so a
token issued for the MCP server can't be used here and the other way round:
    .venv\\Scripts\\python scripts\\mcp_tokens.py issue alice@example.com --for app --role lead
The token says who you are (sub) and your role (scope). In a company the identity provider (Entra ID, Okta)
would issue it after a normal login (SSO); verifying it would stay exactly the same.

Roles:
    assessor        runs reviews, rates the agent's verdicts, uses the chat and the assistant
    lead_assessor   everything an assessor does, plus the decisions that change an outcome or the agent:
                    overriding a "fail" to "pass", approving thumbs-down fixes, creating Jira tickets
Role-aware approval: an assessor's override of a fail to a pass isn't applied; it waits for a lead
(review_service.resume), and every decision is saved with who made it and their role.

Clients: the token's "clients" claim lists the clients a user is assigned to (ids from the clients table,
docker/init.sql). A review is started for one of them, and analytics shows only their rows (row-level security,
docker/analytics.sql). A lead, or "*" in the list, sees every client. No claim means no clients: it fails closed.
"""

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import jwt

from components.client_scope import (ALL_CLIENTS, Scope, can_see_client, covers,  # noqa: F401  (re-exported)
                                     scope_from_claims, scope_to_list)
from config import BASE_DIR

APP_AUDIENCE = os.getenv("APP_JWT_AUDIENCE", "pci-precheck-app")
ISSUER = os.getenv("MCP_JWT_ISSUER", "pci-precheck-token-issuer")  # the same issuer as the MCP tokens
ASSESSOR_SCOPE = "precheck:assessor"
LEAD_SCOPE = "precheck:lead"
ROLES = {"assessor": [ASSESSOR_SCOPE], "lead": [ASSESSOR_SCOPE, LEAD_SCOPE]}


class AuthError(Exception):
    """The token is missing, invalid, expired, for another service, or grants no role."""


@dataclass(frozen=True)
class User:
    name: str
    role: str  # "assessor" or "lead_assessor"
    clients: Scope = frozenset()  # assigned clients; ALL_CLIENTS for a lead. Default: none (fails closed)

    @property
    def is_lead(self) -> bool:
        return self.role == "lead_assessor"


def analytics_scope(user: User) -> Scope:
    """What analytics may show this user: the clients they're assigned to (all for a lead)."""
    return ALL_CLIENTS if user.is_lead else user.clients


@lru_cache(maxsize=1)
def _public_key() -> str:
    path = Path(os.getenv("MCP_JWT_PUBLIC_KEY_FILE") or BASE_DIR / "secrets" / "mcp" / "public_key.pem")
    if not path.exists():
        raise AuthError(f"No public key at {path}: run scripts\\mcp_tokens.py keys")
    return path.read_text(encoding="utf-8")


def verify_token(token: str) -> User:
    """Checks the signature, issuer, audience and expiry, then reads the role from the scopes."""
    if not token:
        raise AuthError("No token")
    try:
        claims = jwt.decode(token.strip(), _public_key(), algorithms=["RS256"], audience=APP_AUDIENCE, issuer=ISSUER,
                            options={"require": ["exp", "sub", "aud", "iss"]})
    except jwt.PyJWTError as exc:
        raise AuthError(f"Invalid token: {exc}") from exc
    scopes = set(str(claims.get("scope", "")).split())
    if LEAD_SCOPE in scopes:
        return User(claims["sub"], "lead_assessor", scope_from_claims(claims, lead=True))
    if ASSESSOR_SCOPE in scopes:
        return User(claims["sub"], "assessor", scope_from_claims(claims))
    raise AuthError("This token grants no app role (assessor or lead)")


# ---------- what needs a lead ----------

def overrides_needing_lead(ratings: list[dict], results: list[dict]) -> list[str]:
    """Precheck ids where the assessor turns the agent's "fail" into "pass": a decision that clears a finding
    for the client, so it needs a lead assessor (four-eyes principle)."""
    verdicts = {r["precheck_id"]: r["verdict"] for r in results}
    return [r["precheck_id"] for r in ratings
            if r.get("rating") == "down" and r.get("correct_verdict") == "pass"
            and verdicts.get(r["precheck_id"]) == "fail"]
