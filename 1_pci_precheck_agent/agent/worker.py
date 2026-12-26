"""The RQ worker class the worker containers run (Dockerfile.worker: --worker-class agent.worker.MetricsWorker).

RQ's SimpleWorker runs each job in the worker's own process, so Docling, the embedding model and the database
pool stay loaded between reviews. This subclass also starts the Prometheus /metrics server when the worker
boots (METRICS_PORT), so an idle worker is visible to Prometheus too, not only after its first job.
It also sets up the log format with the request id on every line (components/request_context.py), so
`docker logs pci_precheck_agent-worker-1 2>&1 | findstr req-…` shows what one request did in the worker.

A heartbeat while a job runs (found 2026-12-23 by force-deleting a worker pod mid-review in Kubernetes):
SimpleWorker sends none. It marks the job "in progress" for the whole job timeout + 60 s (REVIEW_JOB_TIMEOUT,
30 minutes) when the job starts, so after a hard kill (out of memory, a crashed node, `kill -9`) the job only
counted as abandoned, and was retried, half an hour later. Worse, with KEDA scaling the workers to zero after
a 30-minute cooldown (deploy/k8s/overlays/local/keda.yaml), the last worker went away before that, and no
worker was left to notice: the review stayed "started" for good. RQ's forking Worker beats every 30 s from
its parent process; here a thread does it: every job_monitoring_interval (30 s) it extends the mark by 90 s.
A dead worker's job is then retried by another within about 3 minutes: the 90 s mark, then the next
maintenance pass of a live worker (every 30 s, Dockerfile.worker), then the first retry delay (60 s).
That needed one more change (found 2026-12-26, when the retest took 8 minutes): an idle worker blocks on Redis
waiting for a job for worker_ttl - 15 s (405 s by default) and runs maintenance only between waits, so the
30 s interval was really ~7 minutes. dequeue_timeout below makes the wait 30 s; worker_ttl itself (how long
the worker's own registration lives) is left alone. The job timeout itself is unchanged: it's enforced
separately (RQ's death penalty).
A graceful stop (docker stop, a pod deleted normally) is different: RQ finishes the running job first.
"""

import logging
import threading

from rq.worker import SimpleWorker

from components.metrics import start_metrics_server
from components.request_context import configure_logging

log = logging.getLogger(__name__)
DEQUEUE_TIMEOUT = 30  # seconds; = the maintenance interval in Dockerfile.worker


class MetricsWorker(SimpleWorker):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        configure_logging()
        start_metrics_server()

    @property
    def dequeue_timeout(self) -> int:
        """How long an idle worker waits on Redis for a job before looping (and running maintenance, which is
        what retries a dead worker's job). RQ's default is worker_ttl - 15 = 405 s."""
        return DEQUEUE_TIMEOUT

    def get_heartbeat_ttl(self, job) -> int:
        """How long the job counts as in progress without a heartbeat: 90 s, as with RQ's forking Worker
        (SimpleWorker's own answer is the whole job timeout + 60 s)."""
        return self.job_monitoring_interval + 60

    def execute_job(self, job, queue):
        stop = threading.Event()

        def beat():
            while not stop.wait(self.job_monitoring_interval):
                try:
                    self.maintain_heartbeats(job)
                except Exception:  # noqa: BLE001  (a Redis blip: the next beat tries again; 90 s covers one miss)
                    log.warning("job heartbeat failed", exc_info=True)

        beater = threading.Thread(target=beat, name=f"heartbeat-{job.id}", daemon=True)
        beater.start()
        try:
            super().execute_job(job, queue)
        finally:
            stop.set()
            beater.join(timeout=10)
