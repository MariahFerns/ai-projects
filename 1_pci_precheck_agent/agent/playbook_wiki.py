"""The playbook as a wiki the daily thumbs-down analysis keeps up to date, with a lead approving every edit.

The analyzer reads the playbook's failure patterns (search_playbook) to explain each 👎, but used to never write
back: a new way of going wrong was described in that day's report and worked out again the next day. Now:

    1. propose   after the day's analyses, ONE structured LLM call reads the justified 👎 and the known patterns
                 and proposes at most MAX_EDITS edits: a new pattern, or an addition to an existing one
    2. check     code drops what it can't trust: an unknown pattern id, a root cause outside the closed set,
                 an empty field, a repeat of a pattern's own name (validate)
    3. store     each kept edit becomes a 'proposed' row in playbook_edits
    4. decide    only a lead assessor approves or rejects (decide; the role is checked here, not only in the UI)
    5. apply     an approved edit is appended to data/playbook_learned.yaml with where it came from (the day,
                 the 👎 ids, who approved it), and the indexing API re-embeds only what changed

The hand-written data/remediation_playbook.yaml is never rewritten, so its comments and order stay, and a
learned entry can be purged by deleting it from the learned file and running scripts/ingest_playbook.py.
Verdict prompts never read the failure patterns: only the analyzer and the chat's playbook search do.
"""

from datetime import date, datetime
from pathlib import Path
from typing import Literal, Optional

import yaml
from pydantic import BaseModel, Field

from config import BASE_DIR

PLAYBOOK_FILE = BASE_DIR / "data" / "remediation_playbook.yaml"
LEARNED_FILE = BASE_DIR / "data" / "playbook_learned.yaml"
MAX_EDITS = 3
ROOT_CAUSES = ("retrieval_miss", "wrong_judgement", "quote_check", "bad_text_extraction", "unclear_precheck",
               "assessor_error")
FIX_TYPES = ("add_correction", "reword_retrieval_query", "change_pass_criteria", "add_training_pair",
             "improve_extraction", "no_action")


class PlaybookEdit(BaseModel):
    kind: Literal["new_pattern", "extend_pattern"]
    extends: Optional[str] = Field(None, description="For extend_pattern: the id of the existing pattern (FP-...)")
    name: str = Field(description="Short name of the pattern (for an extension: what this adds)")
    root_cause: str = Field(description="One of: " + ", ".join(ROOT_CAUSES))
    symptoms: str = Field(description="What an assessor or the analyzer sees when this happens")
    how_to_confirm: str = Field(description="How to confirm it from the trace and the documents")
    fix: str = Field(description="The usual fix")
    fix_type: str = Field(description="One of: " + ", ".join(FIX_TYPES))
    feedback_ids: list[int] = Field(default_factory=list, description="The 👎 (feedback ids) this comes from")
    why: str = Field(description="Why the playbook needs this: what today's analyses showed that it lacks")


class PlaybookProposals(BaseModel):
    edits: list[PlaybookEdit] = Field(default_factory=list, description=f"At most {MAX_EDITS}; empty if the "
                                      "known patterns already cover what the analyses found")


# ---------- the playbook's entries (also what scripts/ingest_playbook.py embeds) ----------

def _load(path: Path) -> dict:
    return (yaml.safe_load(path.read_text(encoding="utf-8")) or {}) if path.exists() else {}


def failure_patterns(include_learned: bool = True) -> list[dict]:
    patterns = list(_load(PLAYBOOK_FILE).get("failure_patterns", []))
    return patterns + (list(_load(LEARNED_FILE).get("failure_patterns", [])) if include_learned else [])


def entries() -> list[dict]:
    """The playbook as searchable texts: a heading line plus the fields, so the text alone makes sense.
    Learned patterns say where they came from; an extension names the pattern it adds to."""
    from components.catalog import load_catalog

    playbook = _load(PLAYBOOK_FILE)
    catalog = load_catalog()
    titles = {c["id"]: c["title"] for c in catalog["common_checks"]}
    titles |= {c["id"]: c["title"] for t in catalog["document_types"] for c in t["checks"]}
    out = []
    for p in playbook["prechecks"]:
        text = (f"Remediation guidance for precheck {p['id']} ({titles.get(p['id'], '')}).\n"
                f"Good evidence: {p['good_evidence']}\nCommon gaps: {p['common_gaps']}\n"
                f"How the client fixes it: {p['client_fix']}\nExample wording: {p['example_wording']}")
        out.append({"id": p["id"], "section": "prechecks", "precheck_id": p["id"], "text": text})
    for f in failure_patterns():
        heading = (f"Addition to failure pattern {f['extends']}" if f.get("extends")
                   else f"Known agent failure pattern {f['id']}")
        learned = (f"\n(Learned from the thumbs-down analysis of {f['learned_on']}, approved by {f['approved_by']}.)"
                   if f.get("learned_on") else "")
        text = (f"{heading}: {f['name']} (root cause: {f['root_cause']}).\n"
                f"Symptoms: {f['symptoms']}\nHow to confirm: {f['how_to_confirm']}\n"
                f"Fix: {f['fix']} (fix type: {f['fix_type']}){learned}")
        out.append({"id": f["id"], "section": "failure_patterns", "precheck_id": "", "text": text})
    return out


# ---------- 1-2. propose and check ----------

def validate(edits: list[PlaybookEdit], known: list[dict]) -> tuple[list[PlaybookEdit], list[str]]:
    """Keeps the edits code can trust; returns them and why the others were dropped."""
    ids = {p["id"] for p in known}
    names = {p["name"].strip().lower() for p in known}
    kept, dropped = [], []
    for e in edits:
        fields = (e.name, e.symptoms, e.how_to_confirm, e.fix, e.why)
        if e.kind == "extend_pattern" and e.extends not in ids:
            dropped.append(f"{e.name}: extends an unknown pattern ({e.extends})")
        elif e.root_cause not in ROOT_CAUSES or e.fix_type not in FIX_TYPES:
            dropped.append(f"{e.name}: root cause or fix type outside the allowed set")
        elif not all(f and f.strip() for f in fields):
            dropped.append(f"{e.name or '(no name)'}: an empty field")
        elif e.kind == "new_pattern" and e.name.strip().lower() in names:
            dropped.append(f"{e.name}: a pattern of that name exists already")
        else:
            kept.append(e.model_copy(update={"extends": e.extends if e.kind == "extend_pattern" else None}))
    return kept[:MAX_EDITS], dropped


def propose(day: date, analyses: list[dict]) -> tuple[list[PlaybookEdit], list[str]]:
    """One LLM call over the day's justified 👎 analyses. No justified 👎 = no call."""
    from agent.llm import ask_structured

    useful = [a for a in analyses if a.get("thumbs_down_justified") in ("yes", "partly")
              and a.get("root_cause") not in ("analysis_failed", "assessor_error")]
    if not useful:
        return [], []
    known = failure_patterns()
    patterns = "\n".join(f"- {p['id']}: {p['name']} ({p['root_cause']}). Symptoms: {p['symptoms']}" for p in known)
    lines = "\n".join(f"- feedback {a['feedback_id']}, {a['precheck_id']}: cause {a['root_cause']}. "
                      f"Why: {a['why_llm_answered']} Fix: {a['recommended_fix']['details']}" for a in useful)
    result = ask_structured(PlaybookProposals, (
        "Fill in the fields. You maintain the failure-pattern pages of a PCI DSS precheck agent's playbook: known "
        "ways the agent gets a check wrong, how to confirm each, and the usual fix. Compare the thumbs-down analyses "
        f"of {day:%d %B %Y} with the known patterns. Propose an edit only for something the known patterns don't "
        f"already say: a new pattern, or an addition to one (kind extend_pattern, its id in extends). At most "
        f"{MAX_EDITS} edits; none is a fine answer. Write general guidance, not this one case's details, and no "
        f"client names.\n\nKnown patterns:\n{patterns}\n\nToday's analyses:\n{lines}"))
    return validate(result.edits, known)


# ---------- 4-5. decide and apply ----------

def decide(edit_id: int, approve: bool, user, records=None) -> dict:
    """A lead approves (applied at once) or rejects one proposed edit. Anyone else is refused."""
    if records is None:
        from storage import pg_records as records
    if not getattr(user, "is_lead", False):
        raise PermissionError("Only a lead assessor can approve or reject a playbook edit.")
    row = records.get_playbook_edit(edit_id)
    if row is None or row["status"] != "proposed":
        raise ValueError(f"Playbook edit {edit_id} is not waiting for a decision.")
    decided_by = f"{user.name} ({user.role})"
    applied_id = apply(row, decided_by) if approve else None
    return records.decide_playbook_edit(edit_id, approve, decided_by, applied_id)


def apply(row: dict, approved_by: str, sync=None) -> str:
    """Appends an approved edit to the learned file and re-syncs the playbook collection (only changed entries
    are embedded). Returns the learned entry's id."""
    learned = _load(LEARNED_FILE) or {}
    patterns = learned.setdefault("failure_patterns", [])
    edit = row["proposal"]
    entry_id = f"FP-LEARNED-{row['id']}"
    if any(p["id"] == entry_id for p in patterns):
        return entry_id  # already applied (a retried request)
    patterns.append({
        "id": entry_id, **({"extends": edit["extends"]} if edit.get("extends") else {}),
        "name": edit["name"], "root_cause": edit["root_cause"], "symptoms": edit["symptoms"],
        "how_to_confirm": edit["how_to_confirm"], "fix": edit["fix"], "fix_type": edit["fix_type"],
        "learned_on": str(row["day"]), "from_feedback": edit.get("feedback_ids", []),
        "approved_by": approved_by, "approved_at": datetime.now().isoformat(timespec="minutes"),
    })
    LEARNED_FILE.write_text(
        "# Failure patterns learned by the daily thumbs-down analysis and approved by a lead (agent/playbook_wiki.py).\n"
        "# Written by the app; delete an entry and run scripts\\ingest_playbook.py to purge it from the search.\n"
        + yaml.safe_dump(learned, sort_keys=False, allow_unicode=True, width=120), encoding="utf-8")
    if sync is None:
        from components import vector_store
        sync = vector_store.sync_playbook
    sync(entries())
    return entry_id
