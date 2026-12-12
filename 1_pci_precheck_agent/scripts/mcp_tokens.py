r"""Access tokens for the remote MCP server: a key pair, then signed, expiring tokens per user or client.

    .venv\Scripts\python scripts\mcp_tokens.py keys                          once: creates the key pair
    .venv\Scripts\python scripts\mcp_tokens.py issue alice@example.com       a token valid for 30 days
    .venv\Scripts\python scripts\mcp_tokens.py issue ci-bot --days 1
    .venv\Scripts\python scripts\mcp_tokens.py issue my-agent --scope analytics --client bluepeak
                                                        + read-only SQL analytics over that client's reviews
    .venv\Scripts\python scripts\mcp_tokens.py issue bob@example.com --for app --client bluepeak   app sign-in
    .venv\Scripts\python scripts\mcp_tokens.py issue staff-me --scope feedback --scope write   a STAFF token

How it works (the same model as any OAuth / OpenID identity provider, just without the login screens):
    secrets/mcp/private_key.pem   signs tokens. Stays with the token issuer: never in the image, never in
                                  the container, never committed (secrets/ is in .gitignore/.dockerignore)
    secrets/mcp/public_key.pem    verifies tokens. The only key the server gets (a Docker secret)
A token is a JWT: claims (who: sub, issuer: iss, for which service: aud, what it may do: scope, expiry:
exp, a unique id: jti) plus an RS256 signature. The server checks the signature with the public key and
then each claim; change one character and the signature no longer matches.
Why expiring tokens instead of one shared password: each user/client gets its own token (you can see who
called in the logs and stop issuing to one person), and a leaked token stops working by itself.
In a company, an identity provider (Entra ID, Okta, Auth0, Keycloak) issues the tokens instead and the
server reads its public keys from a JWKS URL; this script is the stand-in for that.

The token is printed once. Give it to the client as an HTTP header:  Authorization: Bearer <token>
"""

import argparse
import sys
import time
import uuid
from pathlib import Path

import jwt  # PyJWT
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

KEY_DIR = ROOT / "secrets" / "mcp"
PRIVATE_KEY = KEY_DIR / "private_key.pem"
PUBLIC_KEY = KEY_DIR / "public_key.pem"


def make_keys(force: bool) -> None:
    if PRIVATE_KEY.exists() and not force:
        sys.exit(f"{PRIVATE_KEY} already exists. Replacing it invalidates every token issued so far; "
                 "use --force to do that on purpose (e.g. after a leak).")
    KEY_DIR.mkdir(parents=True, exist_ok=True)
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)  # 3072-bit: NIST's recommendation past 2030
    PRIVATE_KEY.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                              serialization.NoEncryption()))
    PUBLIC_KEY.write_bytes(key.public_key().public_bytes(serialization.Encoding.PEM,
                                                         serialization.PublicFormat.SubjectPublicKeyInfo))
    print(f"Created {PRIVATE_KEY.relative_to(ROOT)} (keep private) and {PUBLIC_KEY.relative_to(ROOT)} (for the server).")
    print("Restart the mcp container to load a new public key:  docker compose --profile mcp up -d --force-recreate mcp")


def _clients_text(clients: list[str], lead: bool = False) -> str:
    if lead or "*" in clients:
        return "all"
    return ", ".join(clients) if clients else "none"


def app_claims(subject: str, days: float, role: str, clients: list[str] | None = None) -> dict:
    """The claims of an app sign-in token. clients: the client ids the user is assigned to ("*" = all); a lead
    sees every client whatever the list says (components/auth.scope_from_claims)."""
    from components.auth import APP_AUDIENCE, ISSUER, ROLES
    now = int(time.time())
    return {"sub": subject, "iss": ISSUER, "aud": APP_AUDIENCE, "scope": " ".join(ROLES[role]),
            "clients": list(dict.fromkeys(clients or [])), "iat": now, "exp": now + int(days * 86400),
            "jti": str(uuid.uuid4())}


def issue_app(subject: str, days: float, role: str, clients: list[str] | None = None) -> None:
    """A sign-in token for the review app and API (components/auth.py): another audience than the MCP server's,
    so neither token works on the other service. role: assessor or lead."""
    if not PRIVATE_KEY.exists():
        sys.exit("No signing key yet: run  .venv/Scripts/python scripts/mcp_tokens.py keys  first.")
    claims = app_claims(subject, days, role, clients)
    token = jwt.encode(claims, PRIVATE_KEY.read_bytes(), algorithm="RS256")
    print(f"App token for {subject} ({role}; clients: {_clients_text(claims['clients'], role == 'lead')}), "
          f"expires {time.strftime('%Y-%m-%d %H:%M', time.localtime(claims['exp']))}:")
    print()
    print(token)


def issue(subject: str, days: float, extra_scopes: list[str] | None = None, clients: list[str] | None = None) -> None:
    # Same values the server checks (mcp_server/common.py); imported so the two can't drift apart
    from mcp_server.common import JWT_AUDIENCE, JWT_ISSUER, READ_SCOPE, SCOPES
    if not PRIVATE_KEY.exists():
        sys.exit(r"No signing key yet: run  .venv\Scripts\python scripts\mcp_tokens.py keys  first.")
    # Every token can read. Default = what an AI client gets; each --scope adds one gated tool.
    extras = [SCOPES[name] for name in dict.fromkeys(extra_scopes or []) if name != "read"]
    scope = " ".join([READ_SCOPE, *extras])
    now = int(time.time())
    claims = {
        "sub": subject,
        "iss": JWT_ISSUER,
        "aud": JWT_AUDIENCE,
        "scope": scope,  # space-separated list, the OAuth convention
        "clients": list(dict.fromkeys(clients or [])),  # whose rows analytics may show ("*" = all, none = none)
        "iat": now,
        "exp": now + int(days * 86400),
        "jti": str(uuid.uuid4()),  # unique id: lets a deny-list revoke one token if ever needed
    }
    token = jwt.encode(claims, PRIVATE_KEY.read_bytes(), algorithm="RS256")
    print(f"Token for {subject}, scope {scope}, clients {_clients_text(claims['clients'])}, expires {time.strftime('%Y-%m-%d %H:%M', time.localtime(claims['exp']))}:")
    staff = [s for s in extras if s != SCOPES["analytics"]]
    if staff:
        print(f"STAFF token ({', '.join(staff)}): never give it to an AI client.")
    print()
    print(token)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Keys and access tokens for the remote MCP server")
    sub = parser.add_subparsers(dest="command", required=True)
    keys_cmd = sub.add_parser("keys", help="create the signing key pair (once)")
    keys_cmd.add_argument("--force", action="store_true", help="replace an existing key pair")
    issue_cmd = sub.add_parser("issue", help="issue a token for a user or client")
    issue_cmd.add_argument("subject", help="who the token is for, e.g. an email or a client name")
    issue_cmd.add_argument("--days", type=float, default=30, help="valid for this many days (default 30)")
    issue_cmd.add_argument("--scope", action="append", choices=["read", "feedback", "write", "analytics"],
                           help="add a scope (repeatable). Every token can read; feedback (assessor feedback) and "
                                "write (Jira tickets) are for staff tools only; analytics = read-only SQL")
    issue_cmd.add_argument("--for", dest="service", choices=["mcp", "app"], default="mcp",
                           help="mcp (default): the MCP server. app: sign-in for the review app and API")
    issue_cmd.add_argument("--role", choices=["assessor", "lead"], default="assessor",
                           help="with --for app: assessor, or lead (may approve fail -> pass overrides and fixes)")
    issue_cmd.add_argument("--client", action="append", default=[], metavar="ID",
                           help="a client the user is assigned to (repeatable; ids from the clients table). Analytics "
                                "shows only these clients' reviews, and app reviews can only be started for them")
    issue_cmd.add_argument("--all-clients", action="store_true", help="every client (a lead has this anyway)")
    args = parser.parse_args()
    if args.command == "keys":
        make_keys(args.force)
    else:
        clients = ["*"] if args.all_clients else args.client
        if args.service == "app":
            issue_app(args.subject, args.days, args.role, clients)
        else:
            issue(args.subject, args.days, args.scope, clients)
