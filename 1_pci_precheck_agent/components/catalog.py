"""The precheck catalog: reads data/prechecks.yaml and answers "which checks apply to this document?".

The checks are kept as data (YAML), not code, so adding or rewording a check never needs a code change.
The YAML has two parts:
    common_checks    checks run on EVERY document (GEN-DATE, GEN-APPROVAL, GEN-VERSION)
    document_types   one entry per supported document type (id, name, description, its own checks)

Who uses it:
    classify_document / confirm_doc_type   document_types(), to list the types the LLM / uploader can choose
    route_after_classify                   document_type(), to tell a known type from "unknown"
    load_prechecks, load_corrections       checks_for(), the checks to run for the classified type
    summarize                              document_type(), to spot unsupported documents
"""

from functools import lru_cache

import yaml

from config import PRECHECKS_FILE


# lru_cache(maxsize=1): the file is read and parsed only once per process; every later call returns the
# same dict from memory. Fine because the catalog doesn't change while the app runs (restart to reload).
@lru_cache(maxsize=1)
def load_catalog() -> dict:
    # safe_load builds plain dicts/lists/strings only (never runs code hidden in the YAML)
    catalog = yaml.safe_load(PRECHECKS_FILE.read_text(encoding="utf-8"))
    _validate_table_rules(catalog)
    _validate_asks(catalog)
    return catalog


MAX_ASKS = 3
MAX_EXTRA_QUERIES = 3


def _validate_asks(catalog: dict) -> None:
    """Every check lists 1-3 distinct `asks`: the facts its row group on the review screen shows (the LLM fills in
    a short value for each). A check without them would show an empty table, so it fails when the catalog loads."""
    checks = catalog["common_checks"] + [c for t in catalog["document_types"] for c in t["checks"]]
    for check in checks:
        asks = check.get("asks")
        if not isinstance(asks, list) or not 1 <= len(asks) <= MAX_ASKS or not all(isinstance(a, str) and a.strip() for a in asks):
            raise ValueError(f"{check['id']}: asks must be a list of 1-{MAX_ASKS} short labels")
        if len({a.casefold() for a in asks}) != len(asks):
            raise ValueError(f"{check['id']}: asks must be distinct")
        # Optional fixed rewordings of the retrieval query (vector_store.search_evidence); each costs a search
        extra = check.get("extra_queries")
        if extra is not None and (not isinstance(extra, list) or not 1 <= len(extra) <= MAX_EXTRA_QUERIES
                                  or not all(isinstance(q, str) and q.strip() for q in extra)):
            raise ValueError(f"{check['id']}: extra_queries must be a list of 1-{MAX_EXTRA_QUERIES} queries")


def _validate_table_rules(catalog: dict) -> None:
    """A typo in a table rule (an unknown operator or role, a broken regex) fails when the catalog loads, not
    halfway through a review."""
    from components.table_rules import validate_rule  # pure Python, no heavy imports

    for doc_type in catalog["document_types"]:
        roles = doc_type.get("table_roles", {})
        for check in doc_type["checks"]:
            if "table_rule" in check:
                if not roles:
                    raise ValueError(f"{check['id']}: has a table_rule but {doc_type['id']} has no table_roles")
                validate_rule(check["table_rule"], roles, check["id"])


def document_types() -> list[dict]:
    """All supported document types, e.g. [{"id": "incident_response_plan", "name": ..., "checks": [...]}, ...]."""
    return load_catalog()["document_types"]


def document_type(type_id: str) -> dict | None:
    """The document type with this id, or None if it isn't one we support (e.g. "unknown", "unsupported")."""
    # next(generator, None): the first matching type, or None when nothing matches (instead of an error)
    return next((t for t in document_types() if t["id"] == type_id), None)


def table_roles(type_id: str) -> dict:
    """The table columns a document of this type can have ({role: {"description", "type"}}); {} = none."""
    doc_type = document_type(type_id)
    return (doc_type or {}).get("table_roles", {})


def checks_for(type_id: str) -> list[dict]:
    """The checks to run on a document of this type: its own checks first, then the common checks.

    A type can list which common checks apply to it (`common_checks: [GEN-DATE]`): a firewall rule export
    has a date but no approver or version, so those two would always fail. Without the list, all apply.
    An unsupported type gets an empty list, so no prechecks are run for it.
    Each check is a dict with id, requirement, title, question, asks, pass_criteria and retrieval_query.
    """
    doc_type = document_type(type_id)
    if not doc_type:
        return []
    common = load_catalog()["common_checks"]
    if "common_checks" in doc_type:
        common = [c for c in common if c["id"] in doc_type["common_checks"]]
    return doc_type["checks"] + common
