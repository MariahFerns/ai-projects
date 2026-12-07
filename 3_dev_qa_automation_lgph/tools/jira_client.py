"""Feature details from JIRA. Falls back to samples/<KEY>.json when JIRA is not configured."""

from __future__ import annotations

import json

import config


def _client():
    from atlassian import Jira

    return Jira(url=config.JIRA_URL, username=config.JIRA_USER, password=config.JIRA_TOKEN, cloud=config.JIRA_CLOUD)


def get_feature(key: str) -> dict:
    sample = config.SAMPLES_DIR / f"{key}.json"
    if not config.JIRA_URL:
        if sample.exists():
            return json.loads(sample.read_text(encoding="utf-8"))
        raise RuntimeError(f"JIRA_URL is not set and no sample file {sample} exists")

    issue = _client().issue(key)
    f = issue["fields"]
    feature = {
        "key": key,
        "summary": f.get("summary", ""),
        "type": (f.get("issuetype") or {}).get("name", ""),
        "status": (f.get("status") or {}).get("name", ""),
        "description": f.get("description") or "",
        "acceptance_criteria": f.get(config.JIRA_AC_FIELD, "") if config.JIRA_AC_FIELD else "",
        "labels": f.get("labels", []),
        "components": [c["name"] for c in f.get("components", [])],
        "subtasks": [f"{s['key']}: {s['fields']['summary']}" for s in f.get("subtasks", [])],
        "links": [],
    }
    for link in f.get("issuelinks", []):
        other = link.get("outwardIssue") or link.get("inwardIssue")
        if other:
            feature["links"].append(f"{link['type']['name']} {other['key']}: {other['fields']['summary']}")
    return feature


def feature_to_text(feature: dict) -> str:
    lines = [f"Key: {feature.get('key', '')}", f"Summary: {feature.get('summary', '')}"]
    for label, field in [("Type", "type"), ("Components", "components"), ("Labels", "labels")]:
        if feature.get(field):
            value = feature[field]
            lines.append(f"{label}: {', '.join(value) if isinstance(value, list) else value}")
    lines.append(f"\nDescription:\n{feature.get('description', '')}")
    if feature.get("acceptance_criteria"):
        lines.append(f"\nAcceptance criteria:\n{feature['acceptance_criteria']}")
    for label, field in [("Sub-tasks", "subtasks"), ("Linked issues", "links")]:
        if feature.get(field):
            lines.append(f"\n{label}:\n" + "\n".join(f"- {x}" for x in feature[field]))
    return "\n".join(lines)


def add_comment(key: str, text: str) -> None:
    if not config.JIRA_URL:
        print(f"JIRA not configured; skipping comment on {key}")
        return
    _client().issue_add_comment(key, text)
