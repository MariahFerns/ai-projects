"""Tests the client report loop (generate -> evaluate -> revise) on one sample.

Runs the prechecks once, then writes one report per set of instructions. Between reports it rewinds the
thread to just before the report request (graph.update_state(..., as_node="remember_client")), so each
report uses the same verdicts without re-running the prechecks.
Prints each evaluation round's problems, the revision count and the final report.
Nothing is saved as feedback or client history.

Run from the project folder:
    .venv\\Scripts\\python scripts\\test_report.py [sample] ["instructions" ...]
Default: isp_outdated.pdf with "as a table" and "short email to the client".
An evidence package is given as file names joined with "+", e.g. isp_unsigned.docx+scanned_policy_page.pdf
"""

import sys
import uuid
from pathlib import Path

# Scripts live in scripts/, but import from the project folder (agent, config, ...): add the
# project folder (parents[1] = one level up from this file) to Python's import path.
# The "# noqa: E402" comments tell the linter these late imports are intentional.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from langgraph.types import Command  # noqa: E402

from agent.graph import build_graph  # noqa: E402
from config import SAMPLES_DIR  # noqa: E402
from components import tracing  # noqa: E402
from storage import pg_records as records  # noqa: E402
from storage.postgres_store import get_checkpointer, get_store  # noqa: E402


def main() -> None:
    sample = sys.argv[1] if len(sys.argv) > 1 else "isp_outdated.pdf"
    files = sample.split("+")  # one file, or several for an evidence package
    instructions = sys.argv[2:] or ["as a table", "short email to the client"]
    graph = build_graph(get_checkpointer(), get_store())
    thread_id = f"test-report-{Path(files[0]).stem}-{uuid.uuid4().hex[:6]}"
    config = tracing.run_config(thread_id, source="test", extra={"remember": False})
    package_name = " + ".join(files)
    records.start_run(thread_id, package_name, source="test")

    print(f"Running prechecks on {package_name} ...")
    graph_input = {"files": [{"path": str(SAMPLES_DIR / f), "name": f} for f in files], "file_name": package_name}
    result = graph.invoke(graph_input, config)
    # Answer the pauses until the graph reaches the report request: confirm the type if asked,
    # and give no ratings at the review
    while "__interrupt__" in result and result["__interrupt__"][0].value["type"] != "report_request":
        payload = result["__interrupt__"][0].value
        answer = payload.get("guess", {}).get("doc_type") if payload["type"] == "confirm_doc_type" else []
        result = graph.invoke(Command(resume=answer), config)
    if "__interrupt__" not in result:
        sys.exit(f"No report step: status {result['summary']['status']}")
    print("Final verdicts:", result["summary"]["final_verdicts"])

    for i, text in enumerate(instructions):
        # update_state(..., as_node="remember_client") writes a new checkpoint as if remember_client had just
        # finished, so the next node is request_report again. invoke(None) runs until it pauses there.
        # (Resuming an OLD checkpoint wouldn't work: LangGraph would replay the answer stored there.)
        if i:  # go back to "just after remember_client", so request_report runs and asks again
            graph.update_state(config, None, as_node="remember_client")
            graph.invoke(None, config)
        out = graph.invoke(Command(resume={"instructions": text}), config)
        report = out["report"]
        print(f"\n{'=' * 70}\nInstructions: {text!r}")
        for r in report["rounds"]:
            print(f"  round {r['round']}: {len(r['problems'])} problem(s)")
            for p in r["problems"]:
                print(f"     - {p}")
        print(f"  revisions: {report['revisions']} | passed quality check: {report['passed_quality_check']}")
        print(f"{'-' * 70}\n{report['markdown']}")
    tracing.flush()  # send the last Langfuse events before the script exits


if __name__ == "__main__":
    main()
