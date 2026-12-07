"""HTML reports rendered with Jinja2 templates (templates/*.html.j2).

- the daily thumbs-down analysis report (agent/thumbs_down_analysis.py), saved to reports/thumbs_down_analysis/
- the client remediation report as a styled HTML page (download button in the app)

The pages are self-contained (inline CSS, no external files), so they can be emailed or opened offline.
Jinja2 escapes every value by default (autoescape), so document text can't break or inject into the page.
"""

from datetime import date, datetime
from functools import lru_cache
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape
from markdown_it import MarkdownIt

from components import tracing
from config import BASE_DIR

REPORTS_DIR = BASE_DIR / "reports" / "thumbs_down_analysis"


@lru_cache(maxsize=1)
def _env() -> Environment:
    env = Environment(loader=FileSystemLoader(BASE_DIR / "templates"), autoescape=select_autoescape(["j2", "html"]))
    # The client report is written in markdown: convert it to HTML. The "commonmark" preset with html=False
    # ignores raw HTML in the markdown, so the LLM's text can't inject tags.
    md = MarkdownIt("commonmark", {"html": False}).enable("table")
    env.filters["markdown"] = md.render
    return env


def write_thumbs_down_report(day: date, analyses: list[dict], summary: dict) -> Path:
    """Renders the day's report and saves it as reports/thumbs_down_analysis/<day>.html."""
    for a in analyses:  # link each 👎 to its review's session in Langfuse
        a["langfuse_url"] = tracing.session_url(a["thread_id"])
    html = _env().get_template("thumbs_down_analysis.html.j2").render(
        day=day, analyses=analyses, summary=summary, generated_at=datetime.now().strftime("%Y-%m-%d %H:%M"),
        analysis_url=tracing.session_url(f"thumbs-down-analysis-{day}"))
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    path = REPORTS_DIR / f"{day}.html"
    path.write_text(html, encoding="utf-8")
    return path


def client_report_html(values: dict) -> str:
    """The client remediation report (graph state values) as a standalone HTML page."""
    final = values["summary"]["final_verdicts"]
    checks = [{"id": r["precheck_id"], "title": r["title"], "requirement": r["requirement"],
               "verdict": final[r["precheck_id"]]} for r in values["checked_results"]]
    return _env().get_template("client_report.html.j2").render(
        file_name=values.get("file_name"), classification=values.get("classification", {}),
        status=values["summary"]["status"], checks=checks, report=values["report"],
        generated_at=datetime.now().strftime("%Y-%m-%d %H:%M"))
