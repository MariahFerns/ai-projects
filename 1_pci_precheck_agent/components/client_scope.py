"""Which clients a user may see: the scope that analytics' row-level security enforces (docker/analytics.sql).

A token's "clients" claim lists the client ids a user is assigned to (the clients table, docker/init.sql). A lead,
or "*" in the list, sees every client. No claim means no clients: it fails closed.

No imports beyond the standard library: the MCP server (Dockerfile.mcp) and the app both use it.
"""

ALL_CLIENTS = None  # a scope that covers every client
Scope = frozenset[str] | None  # the client ids a user may see; None (ALL_CLIENTS) = all


def scope_from_claims(claims: dict, lead: bool = False) -> Scope:
    """The client scope a token grants: all for a lead or "*", else the listed ids, else none."""
    listed = claims.get("clients") or []
    if isinstance(listed, str):
        listed = listed.split()
    listed = {str(c).strip() for c in listed if str(c).strip()}
    return ALL_CLIENTS if lead or "*" in listed else frozenset(listed)


def can_see_client(scope: Scope, client_id: str | None) -> bool:
    """A review without a client (older reviews, evaluation runs) is for leads only."""
    return scope is ALL_CLIENTS or (client_id is not None and client_id in scope)


def covers(viewer: Scope, saved: list[str] | None) -> bool:
    """Whether a viewer may see something saved with the scope `saved` (None = saved with all clients)."""
    if viewer is ALL_CLIENTS:
        return True
    return saved is not None and set(saved) <= viewer


def scope_to_list(scope: Scope) -> list[str] | None:
    """For storing a scope with a saved insight or chart, or sending it as JSON (None = all)."""
    return None if scope is ALL_CLIENTS else sorted(scope)
