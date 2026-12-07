"""The RQ worker class the worker containers run (Dockerfile.worker: --worker-class agent.worker.MetricsWorker).

RQ's SimpleWorker runs each job in the worker's own process, so Docling, the embedding model and the database
pool stay loaded between reviews. This subclass also starts the Prometheus /metrics server when the worker
boots (METRICS_PORT), so an idle worker is visible to Prometheus too, not only after its first job.
It also sets up the log format with the request id on every line (components/request_context.py), so
`docker logs pci_precheck_agent-worker-1 2>&1 | findstr req-…` shows what one request did in the worker.
"""

from rq.worker import SimpleWorker

from components.metrics import start_metrics_server
from components.request_context import configure_logging


class MetricsWorker(SimpleWorker):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        configure_logging()
        start_metrics_server()
