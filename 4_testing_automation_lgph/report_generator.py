import html
import os
from xml.sax.saxutils import escape

from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer # for proper layout in pdf
from reportlab.lib.styles import getSampleStyleSheet # use sample style


def pdf_text(text):
    """Text for a ReportLab Paragraph, which reads markup: escape <, > and & (a test case like "age < 18" broke the
    build), and keep the line breaks."""
    return escape(text or "").replace("\n", "<br/>")


def generate_report(url, summary, test_cases, code):
    os.makedirs("reports", exist_ok=True)

    # escaped too: TypeScript generics (Array<string>) or a "<script>" test value would otherwise be read as HTML
    h_url, h_summary, h_cases, h_code = (html.escape(t or "", quote=False) for t in (url, summary, test_cases, code))

    html_path = "reports/test_report.html"
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(f"""
            <html><head><meta charset="utf-8"></head><body>
            <h1> AI Testing Report </h1>
            <h2> URL </h2><pre>{h_url}</pre>
            <h2>Website Analysis</h2><pre>{h_summary}</pre>
            <h2>Test Cases</h2><pre>{h_cases}</pre>
            <h2>Playwright Code</h2><pre>{h_code}</pre>
            </body></html>
            """
        )

    pdf_path = "reports/test_report.pdf"
    doc = SimpleDocTemplate(pdf_path)
    styles = getSampleStyleSheet()
    story = [
        Paragraph("AI Testing Report", styles["Title"]),
        Spacer(1,12),   # how many rows and columns
        Paragraph(pdf_text(url), styles["BodyText"]),
        Spacer(1,12),
        Paragraph(pdf_text(test_cases), styles["BodyText"]),
    ]

    doc.build(story)

    return html_path, pdf_path
