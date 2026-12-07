r"""Tests the review chat with a scripted conversation, including follow-up questions.

Uses an existing review: the newest run of the given sample (default isp_outdated.pdf) that has results,
from any source (app, run_samples, test). Run scripts\run_samples.py <sample> first if there is none.
Prints each answer and the tools the agent called. The test conversation is deleted at the end.

Run from the project folder:
    .venv\Scripts\python scripts\test_chat.py [sample] ["question" ...]
"""

import sys
from pathlib import Path

# Make the project folder importable (scripts live in scripts/)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import chat  # noqa: E402
from components import tracing  # noqa: E402
from storage import pg_records as records  # noqa: E402

DEFAULT_QUESTIONS = [
    "Why did ISP-02 fail?",
    "Where exactly does the document say that?",  # follow-up: "that" = the ISP-02 finding
    "What does PCI DSS require for it?",  # follow-up: "it" = the review frequency (requirement 12.1.2)
]


def main() -> None:
    sample = sys.argv[1] if len(sys.argv) > 1 else "isp_outdated.pdf"
    questions = sys.argv[2:] or DEFAULT_QUESTIONS
    rows = records._execute("SELECT thread_id FROM runs WHERE file_name = %s AND results IS NOT NULL "
                            "AND jsonb_array_length(results) > 0 ORDER BY created_at DESC LIMIT 1", (sample,))
    if not rows:
        sys.exit(f"No finished review of {sample}. Run scripts/run_samples.py {sample} first.")
    thread_id = rows[0]["thread_id"]
    print(f"Review {thread_id} ({sample})")
    chat.clear(thread_id)  # start from an empty conversation
    try:
        for question in questions:
            reply = chat.ask(thread_id, question)
            print(f"\nQ: {question}")
            for t in reply["tools"]:
                print(f"   tool: {t['name']}({', '.join(f'{k}={v!r}' for k, v in t['args'].items())})")
            print(f"A: {reply['answer']}")
        print(f"\nHistory has {len(chat.history(thread_id))} messages (questions + answers).")
    finally:
        chat.clear(thread_id)  # leave no test conversation behind
        tracing.flush()


if __name__ == "__main__":
    main()
