r"""Creates the Kubernetes Secrets of deploy/k8s/ from .env and the MCP public key, in the current kubectl context.

    .venv\Scripts\python scripts\k8s_secrets.py              from .env and secrets\mcp\public_key.pem
    python scripts/k8s_secrets.py --ci --public-key pub.pem   random values (GitHub Actions, no .env)

Each Secret is built in memory and piped to `kubectl apply -f -` on stdin, so no value ever appears on a command
line (visible to other processes), in a file or in this script's output. Running it again updates them.
Kubernetes Secrets are only base64-encoded, not encrypted: anyone who can read Secrets in the namespace can read
them. Fine for a local cluster; in production use sealed-secrets or SOPS, or an external secret store.

Least privilege, as in docker-compose.yml: each Secret holds only what its services need.
    app-env         api, worker, analyzer: .env without the Grafana passwords and the client token PCI_MCP_TOKEN
    mcp-env         mcp: the database, the analytics reader and Jira; never the Groq or Langfuse keys
    postgres-auth   postgres: the superuser, and the reader passwords its init script sets (deploy/k8s/db/)
    redis-auth      redis, its clients and KEDA: the password, and the URL with it
    grafana-auth    grafana: the admin password and grafana_reader's password
    mcp-public-key  api, mcp: the PUBLIC key that verifies sign-in and MCP tokens (the signing key stays here)
"""

import argparse
import base64
import json
import secrets
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
NAMESPACE = "pci-precheck"

NOT_FOR_APPS = {"GRAFANA_ADMIN_PASSWORD", "GRAFANA_READER_PASSWORD", "PCI_MCP_TOKEN", "MCP_ALLOWED_HOSTS",
                "POSTGRES_PORT", "POSTGRES_HOST", "REDIS_URL"}  # the last three are set per pod in the manifests
MCP_KEYS = ["POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB", "ANALYTICS_READER_PASSWORD",
            "JIRA_URL", "JIRA_EMAIL", "JIRA_API_TOKEN", "JIRA_PROJECT_KEY"]
POSTGRES_KEYS = ["POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB", "ANALYTICS_READER_PASSWORD",
                 "GRAFANA_READER_PASSWORD"]


def ci_values() -> dict[str, str]:
    """Random passwords for a throwaway CI cluster: nothing real, and no Groq key (CI reviews nothing)."""
    def pw():
        return secrets.token_urlsafe(24)
    return {"POSTGRES_USER": "pci", "POSTGRES_PASSWORD": pw(), "POSTGRES_DB": "pci_precheck",
            "ANALYTICS_READER_PASSWORD": pw(), "GRAFANA_READER_PASSWORD": pw(), "GRAFANA_ADMIN_PASSWORD": pw(),
            "REDIS_PASSWORD": pw(), "PROMPT_GUARD": "off", "VISION": "off",
            "GROQ_API_KEY": "not-used-in-ci"}  # config.py only needs the variable; no Langfuse keys: tracing off


def env_values() -> dict[str, str]:
    from dotenv import dotenv_values  # the same parser config.py uses, so quoting works the same way
    values = {k: v for k, v in dotenv_values(ROOT / ".env").items() if v is not None}
    missing = [k for k in ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB", "REDIS_PASSWORD") if not values.get(k)]
    if missing:
        sys.exit(f"Missing in .env: {', '.join(missing)}")
    return values


def secret(name: str, data: dict[str, str]) -> dict:
    encoded = {k: base64.b64encode(v.encode()).decode() for k, v in data.items() if v}
    return {"apiVersion": "v1", "kind": "Secret", "type": "Opaque",
            "metadata": {"name": name, "namespace": NAMESPACE, "labels": {"part-of": "pci-precheck"}},
            "data": encoded}


CONTEXT: list[str] = []  # ["--context", name] when given, so the Secrets never land in another cluster


def apply(manifest: dict) -> None:
    result = subprocess.run(["kubectl", *CONTEXT, "apply", "-f", "-"], input=json.dumps(manifest), text=True,
                            capture_output=True)
    if result.returncode:
        # kubectl's error names the object, never the values
        sys.exit(f"kubectl apply failed for {manifest['metadata']['name']}: {result.stderr.strip()}")
    print(result.stdout.strip())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--ci", action="store_true", help="random values instead of .env (a throwaway cluster)")
    parser.add_argument("--public-key", type=Path, default=ROOT / "secrets" / "mcp" / "public_key.pem")
    parser.add_argument("--context", help="the kubectl context (deploy/k8s/up.ps1 passes kind-pci-precheck)")
    args = parser.parse_args()
    if args.context:
        CONTEXT.extend(["--context", args.context])

    if not args.public_key.exists():
        sys.exit(f"No public key at {args.public_key}: run  .venv\\Scripts\\python scripts\\mcp_tokens.py keys  first")
    values = ci_values() if args.ci else env_values()
    redis_pw = values["REDIS_PASSWORD"]

    apply({"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": NAMESPACE}})
    apply(secret("app-env", {k: v for k, v in values.items() if k not in NOT_FOR_APPS}))
    apply(secret("mcp-env", {k: values.get(k, "") for k in MCP_KEYS}))
    apply(secret("postgres-auth", {k: values.get(k, "") for k in POSTGRES_KEYS}))
    # In the URL the password is percent-encoded, so a password with @, : or / still parses
    apply(secret("redis-auth", {"password": redis_pw, "url": f"redis://:{quote(redis_pw, safe='')}@redis:6379/0"}))
    apply(secret("grafana-auth", {"admin-password": values.get("GRAFANA_ADMIN_PASSWORD", ""),
                                  "reader-password": values.get("GRAFANA_READER_PASSWORD", "")}))
    apply(secret("mcp-public-key", {"mcp_public_key.pem": args.public_key.read_text(encoding="utf-8")}))


if __name__ == "__main__":
    main()
