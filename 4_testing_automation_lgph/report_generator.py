import os
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer # for proper layout in pdf
from reportlab.lib.styles import getSampleStyleSheet # use sample style

def generate_report(url, summary, test_cases, code):
    os.makedirs("reports", exist_ok=True)

    html_path = "reports/test_report.html"
    with open(html_path, "w") as f:
        f.write(f"""
            <html><body>
            <h1> AI Testing Report </h1>
            <h2> URL </h2><pre>{url}</pre>
            <h2>Website Analysis</h2><pre>{summary}</pre>
            <h2>Test Cases</h2><pre>{test_cases}</pre>
            <h2>Playwright Code</h2><pre>{code}</pre>
            </body></html>
            """
        )

    pdf_path = "reports/test_report.pdf"
    doc = SimpleDocTemplate(pdf_path)
    styles = getSampleStyleSheet()
    story = [
        Paragraph("AI Testing Report", styles["Title"]),
        Spacer(1,12),   # how many rows and columns 
        Paragraph(url, styles["BodyText"]),
        Spacer(1,12),
        Paragraph(test_cases, styles["BodyText"]),
    ]

    doc.build(story)

    return html_path, pdf_path