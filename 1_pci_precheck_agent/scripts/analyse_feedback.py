r"""Daily thumbs-down analysis: analyses every 👎 given on one day (default: yesterday).

What the scheduler container runs every morning (see crontab / docker-compose.yml, profile "scheduler"),
and what you can run by hand for any day. Rerunning a day replaces that day's analyses (approvals reset).

Run from the project folder:
    .venv\Scripts\python scripts\analyse_feedback.py              (yesterday)
    .venv\Scripts\python scripts\analyse_feedback.py --date 2026-11-08
"""

import argparse
import sys
from datetime import date, timedelta
from pathlib import Path

# Make the project folder importable (scripts live in scripts/)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent.thumbs_down_analysis import analyse_day  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description="Analyse the thumbs-down given on one day.")
    parser.add_argument("--date", type=date.fromisoformat, default=date.today() - timedelta(days=1),
                        help="the day to analyse, YYYY-MM-DD (default: yesterday)")
    day = parser.parse_args().date

    print(f"Analysing the thumbs-down given on {day} ...")
    result = analyse_day(day)
    s = result["summary"]
    print(f"{s['total']} analysed | justified: {s['justified']} | root causes: {s['root_causes']}")
    for a in result.get("analyses", []):
        fix = a["recommended_fix"]
        print(f"  {a['precheck_id']:13} justified={a['thumbs_down_justified']:6} cause={a['root_cause']:18} "
              f"fix={fix['type']} (confidence {a['confidence']:.0%})")
    print(f"\nOverview: {s['overview']}\nReport: {result['report_path']}")


if __name__ == "__main__":
    main()
