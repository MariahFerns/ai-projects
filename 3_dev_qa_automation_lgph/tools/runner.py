"""Validate and execute generated pytest files, locally or on Jenkins, and normalise the results."""

from __future__ import annotations

import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import config
from tools.git_client import ensure_automation_repo

LOCAL_TIMEOUT_SECONDS = 1800


def _python() -> str:
    return config.AUTOMATION_PYTHON or sys.executable


def _run(args: list[str], timeout: int) -> subprocess.CompletedProcess:
    return subprocess.run([_python(), *args], cwd=ensure_automation_repo(), capture_output=True,
                          text=True, timeout=timeout)


def validate(paths: list[str]) -> tuple[bool, str]:
    """py_compile every file, then `pytest --collect-only` so import/fixture errors surface before review."""
    py_files = [p for p in paths if p.endswith(".py")]
    if not py_files:
        return False, "No Python files were generated."
    out = []
    compiled = _run(["-m", "py_compile", *py_files], timeout=120)
    if compiled.returncode != 0:
        return False, "py_compile failed:\n" + compiled.stderr
    out.append("py_compile: OK")
    test_files = [p for p in py_files if Path(p).name.startswith("test_") or Path(p).name.endswith("_test.py")]
    if test_files:
        collected = _run(["-m", "pytest", "--collect-only", "-q", *test_files], timeout=300)
        out.append("pytest --collect-only:\n" + (collected.stdout + collected.stderr).strip()[-4000:])
        if collected.returncode != 0:
            return False, "\n\n".join(out)
    return True, "\n\n".join(out)


def run_local(jira_key: str, test_paths: list[str]) -> dict:
    out_dir = (config.OUTPUTS_DIR / jira_key).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    junit = out_dir / "junit.xml"
    args = ["-m", "pytest", *test_paths, f"--junitxml={junit}", "-rA"]
    has_html = _run(["-c", "import pytest_html"], timeout=60).returncode == 0
    if has_html:
        args += [f"--html={out_dir / 'report.html'}", "--self-contained-html"]
    started = time.time()
    proc = _run(args, timeout=LOCAL_TIMEOUT_SECONDS)
    result = parse_junit(junit) if junit.exists() else _empty("pytest produced no junit.xml")
    result.update({
        "mode": "local",
        "exit_code": proc.returncode,
        "duration_s": round(time.time() - started, 1),
        "console_tail": (proc.stdout + proc.stderr)[-4000:],
        "html_report": str(out_dir / "report.html") if has_html else "",
    })
    return result


def run_jenkins(branch: str) -> dict:
    import jenkins

    if not (config.JENKINS_URL and config.JENKINS_JOB):
        raise RuntimeError("JENKINS_URL / JENKINS_JOB are not set")
    server = jenkins.Jenkins(config.JENKINS_URL, username=config.JENKINS_USER, password=config.JENKINS_TOKEN)
    queue_id = server.build_job(config.JENKINS_JOB, {config.JENKINS_BRANCH_PARAM: branch})
    deadline = time.time() + config.JENKINS_TIMEOUT_SECONDS

    number = None
    while number is None:
        if time.time() > deadline:
            raise TimeoutError("Jenkins build did not leave the queue in time")
        item = server.get_queue_item(queue_id)
        if item.get("cancelled"):
            raise RuntimeError("Jenkins build was cancelled in the queue")
        number = (item.get("executable") or {}).get("number")
        if number is None:
            time.sleep(5)

    while True:
        info = server.get_build_info(config.JENKINS_JOB, number)
        if not info["building"]:
            break
        if time.time() > deadline:
            raise TimeoutError(f"Jenkins build #{number} still running after timeout")
        time.sleep(15)

    report = server.get_build_test_report(config.JENKINS_JOB, number)
    result = parse_jenkins_report(report) if report else _empty("Jenkins build has no test report")
    result.update({
        "mode": "jenkins",
        "build_url": info["url"],
        "build_result": info.get("result"),
        "duration_s": round(info.get("duration", 0) / 1000, 1),
        "console_tail": server.get_build_console_output(config.JENKINS_JOB, number)[-4000:],
    })
    return result


def _empty(note: str) -> dict:
    return {"total": 0, "passed": 0, "failed": 0, "errors": 0, "skipped": 0, "cases": [], "note": note}


def _tc_id(name: str) -> str:
    m = re.search(r"tc[_-]?(\d+)", name, re.IGNORECASE)
    return f"TC-{int(m.group(1)):03d}" if m else ""


def _summarise(cases: list[dict]) -> dict:
    counts = {s: sum(c["status"] == s for c in cases) for s in ("passed", "failed", "error", "skipped")}
    return {"total": len(cases), "passed": counts["passed"], "failed": counts["failed"],
            "errors": counts["error"], "skipped": counts["skipped"], "cases": cases}


def parse_junit(path: Path) -> dict:
    cases = []
    for tc in ET.parse(path).getroot().iter("testcase"):
        status, message = "passed", ""
        for tag in ("failure", "error", "skipped"):
            el = tc.find(tag)
            if el is not None:
                status = "error" if tag == "error" else tag if tag == "skipped" else "failed"
                message = ((el.get("message") or "") + "\n" + (el.text or "")).strip()[:1500]
                break
        name = tc.get("name", "")
        cases.append({"name": f"{tc.get('classname', '')}::{name}", "tc_id": _tc_id(name), "status": status,
                      "time_s": float(tc.get("time") or 0), "message": message})
    return _summarise(cases)


def parse_jenkins_report(report: dict) -> dict:
    status_map = {"PASSED": "passed", "FIXED": "passed", "FAILED": "failed", "REGRESSION": "failed", "SKIPPED": "skipped"}
    cases = []
    for suite in report.get("suites", []):
        for c in suite.get("cases", []):
            cases.append({
                "name": f"{c.get('className', '')}::{c.get('name', '')}",
                "tc_id": _tc_id(c.get("name", "")),
                "status": status_map.get(c.get("status", ""), "error"),
                "time_s": c.get("duration", 0),
                "message": ((c.get("errorDetails") or "") + "\n" + (c.get("errorStackTrace") or "")).strip()[:1500],
            })
    return _summarise(cases)
