# The Streamlit UI as a thin client of the review API (API_URL): no database, no models, no agent code runs here.
# Built and started by docker-compose.yml (profile "api"); the same files run on Streamlit Community Cloud.
FROM python:3.12-slim
WORKDIR /app
COPY requirements-ui.txt ./
RUN pip install --no-cache-dir -r requirements-ui.txt
COPY config.py app.py ./
COPY components/__init__.py components/auth.py components/html_reports.py components/tracing.py components/metrics.py components/tables.py components/
COPY ui/ ui/
COPY templates/ templates/
COPY .streamlit/config.toml .streamlit/config.toml
RUN useradd --create-home app
USER app
EXPOSE 8501
CMD ["streamlit", "run", "app.py", "--server.address=0.0.0.0", "--server.port=8501", "--server.headless=true"]
