# Agentic engineering concepts: where each one lives

A map from common agentic-AI building blocks to this project: where each one is implemented, and why it was built this way. When a different tool than the usual one was chosen, the reason is here and in the module's docstring.

**Agent or workflow?** Not every LLM step here is an agent, on purpose. Where the LLM decides *what to do next*, it's an agent: the review chat, the assistant (supervisor, plan → research → reflect), analytics (writes and corrects its own SQL), the thumbs-down analysis, the report's revise loop, the regression crew. The **verdicts** are a fixed LangGraph workflow: the LLM judges each check but never chooses the steps. That keeps them auditable, predictable in cost, checked by code (quote check, guardrails, release gate) and comparable run to run. README, *Agentic where it helps, a workflow where it must be controlled*, has the full table.

Status: ✅ implemented · ≈ same concept, deliberately different tool

## Orchestration

| Concept | Status | Where | Why this way |
|---|---|---|---|
| Graph workflow with checkpointed state | ✅ | [agent/graph.py](agent/graph.py), `PostgresSaver` in [storage/](storage/) | Small testable nodes; a review pauses for people, survives restarts and resumes on any worker. Control flow in code, so no check can be skipped by the model |
| Parallel work (map-reduce) | ✅ | `Send` per precheck, made by `dispatch_checks` in [agent/nodes.py](agent/nodes.py) and wired in [agent/graph.py](agent/graph.py) | Every precheck runs, in parallel, and `verify_evidence` joins them |
| Reflection loop | ✅ | [agent/report.py](agent/report.py) | Generate → evaluate (code checks + LLM judge) → revise, bounded; the code half keeps the critic honest |
| Supervisor routing to specialist agents | ✅ | [agent/supervisor.py](agent/supervisor.py), [pages/assistant.py](pages/assistant.py), `POST /assistant` | One specialist per request, routed in code (`Command(goto=...)`), rails before and after; specialists reuse the existing agents |
| Trained intent router | ✅ | [agent/router.py](agent/router.py), [scripts/train_router.py](scripts/train_router.py), [data/router_examples.yaml](data/router_examples.yaml) | Logistic regression on Nomic embeddings: 89% cross-validated, 80% of requests skip the LLM (95% right); the LLM decides the unsure rest |
| Plan → research → reflect | ✅ | [agent/readiness_brief.py](agent/readiness_brief.py) | The plan decides how many research tasks run (`Send` per area); a critic sends weak findings back once |

## Specialist agents and tools

| Concept | Status | Where | Why this way |
|---|---|---|---|
| Specialist agents | ✅ | Precheck graph, review chat ([agent/chat.py](agent/chat.py)), thumbs-down analysis ([agent/thumbs_down_analysis.py](agent/thumbs_down_analysis.py)), analytics, MCP client agent ([mcp_client_agent/](mcp_client_agent/)), regression crew | Each has its own prompt and only the tools its job needs |
| Narrow tool access over MCP | ✅ | [mcp_server/](mcp_server/) | Token scopes decide which tools a caller even sees; per-token rate limits. Stronger than a prompt rule, which can be talked around |
| CrewAI crew with MCP tools | ✅ | [regression_crew/](regression_crew/) | A crew only for open-ended investigation, where specialists with their own evidence pay off (measured) |
| Analytics agent | ≈ guarded text-to-SQL instead of `SQLDatabaseToolkit` | [agent/analytics.py](agent/analytics.py) | The toolkit shows the LLM every table and runs its SQL with the app's rights. Here: views only, a parsed one-SELECT check, a read-only user, and every number in insights checked |

## Grounding

| Concept | Status | Where | Why this way |
|---|---|---|---|
| Vector RAG | ≈ pgvector instead of Chroma | [components/vector_store.py](components/vector_store.py) | Vectors live with the checkpoints, records and analytics in one Postgres; SQL filters; one system to run |
| Retrieval quality options | ✅ | Hybrid search, BM25 + similarity through `EnsembleRetriever` (the default since 2026-12-05), MMR, optional reranker [components/reranker.py](components/reranker.py) (BAAI/bge-reranker-base, measured, off by default) | Each measured on the samples before being switched on: hybrid took verdicts from 92% to 98% |
| Semantic few-shot selection | ✅ | `_pick_corrections` in [agent/nodes.py](agent/nodes.py), `corrections_<backend>` collection | Past assessor corrections in a prompt: the newest one, then the most similar to the evidence being judged, inside that precheck only. All of them while there are 5 or fewer |
| GraphRAG | ✅ | [components/graph_rag.py](components/graph_rag.py), [scripts/build_graph.py](scripts/build_graph.py) | NetworkX graph of the requirement hierarchy, 189 cross-references from the standard's text, prechecks and document types, plus a live layer of clients and reviews; its context goes into the prompt next to the RAG passages |
| Multimodal evidence (pictures) | ✅ | OCR in [components/document_loader.py](components/document_loader.py); vision step in [components/vision.py](components/vision.py) and `_vision_step` in [agent/nodes.py](agent/nodes.py) | **OCR first:** the guardrails and the quote check need text, and OCR keeps the picture on our machine. **Vision second**, only for pictures that passed every rail: it sees what OCR can't (a handwritten signature, a disabled rule) and catches OCR's misreadings. Its findings are context, never quotable evidence |

## Safety

| Concept | Status | Where | Why this way |
|---|---|---|---|
| Output validation | ✅ | Pydantic structured output ([agent/llm.py](agent/llm.py)), quote check (`verify_evidence`, [agent/nodes.py](agent/nodes.py)), report checks, insight number checks | Format by Pydantic, facts by code against the source, which a generic validator library can't do |
| Human-in-the-loop approval | ✅ | `interrupt()` in [agent/nodes.py](agent/nodes.py); approvals in [pages/thumbs_down_analysis.py](pages/thumbs_down_analysis.py) | People confirm the document type, rate every verdict and approve every fix |
| Prompt-injection rail | ✅ | [components/guardrails.py](components/guardrails.py) (`scan_injection`, `check_input`), used in `load_document` and the chat | Code patterns + Llama Prompt Guard 2: each catches what the other misses (measured). Flagged evidence can't carry a pass |
| PII and card-data protection | ✅ | [components/guardrails.py](components/guardrails.py) (`find_card_numbers`, `mask_for_llm`, `mask_for_trace`) | A card number quarantines the upload (Luhn-checked). Presidio masks emails, phones and IBANs for the LLM; names only in Langfuse traces, because checks need them |
| Output leakage check | ✅ | `check_output` in [components/guardrails.py](components/guardrails.py), used by the client report, the chat and the lookups behind MCP | Card numbers, other clients' names and (for clients) internal notes removed before text leaves. Plain code instead of NeMo Guardrails or Guardrails AI: testable, no extra framework |
| Role-aware approval | ✅ | [components/auth.py](components/auth.py), `submit_review` / `decide_pending` in [agent/review_service.py](agent/review_service.py), [pages/thumbs_down_analysis.py](pages/thumbs_down_analysis.py) | An assessor's fail → pass waits for a lead (four eyes); fixes and Jira tickets are lead-only. Enforced in the service, so the API and the app apply the same rule |

## Runtime and operations

| Concept | Status | Where | Why this way |
|---|---|---|---|
| Queue + background workers | ✅ | [agent/review_jobs.py](agent/review_jobs.py), [Dockerfile.worker](Dockerfile.worker) | RQ on Redis: retries, a scheduler, models kept loaded; the checkpointer makes any worker able to resume any review |
| API boundary | ✅ | [api/main.py](api/main.py) (FastAPI), [agent/review_service.py](agent/review_service.py), [ui/backend.py](ui/backend.py) | Signed tokens, 202 Accepted + queue, one service layer for the API and the app; the UI can run without the database |
| Preflight checks | ✅ | [scripts/preflight.py](scripts/preflight.py) | Every dependency checked with the command that fixes it |
| Business dashboards | ✅ | [grafana/](grafana/) | Read-only Postgres datasource, dashboards as code |
| Runtime metrics | ✅ | [components/metrics.py](components/metrics.py), [prometheus/prometheus.yml](prometheus/prometheus.yml), Grafana *Runtime* dashboard | Prometheus for runtime behaviour (latency, queue, LLM tokens), next to Grafana over Postgres for business facts |
| Request trail and token history | ✅ | [components/request_context.py](components/request_context.py), `LlmCallLog` in [components/metrics.py](components/metrics.py), tables `requests`, `job_attempts`, `llm_calls` and view `review_usage` ([docker/init.sql](docker/init.sql)); 🧾 Trail in the app, `GET /reviews/{id}/trail`, [scripts/trace_review.py](scripts/trace_review.py), Grafana *Cost & usage* | One request id (correlation id) from the API or the app through the queue, every worker attempt, every LLM call and guardrail decision, and the logs. The hops Langfuse can't see, kept in our own database; tokens per review survive restarts. A lightweight version of OpenTelemetry's trace id, because Langfuse already has the span tree for the LLM part |
| LLM tracing | ≈ Langfuse instead of Phoenix + LangSmith | [components/tracing.py](components/tracing.py) | One self-hostable tool for traces, sessions and scores; client evidence can stay on our servers |

## Evaluation

| Concept | Status | Where | Why this way |
|---|---|---|---|
| Answer-key evaluation | ✅ | [scripts/run_samples.py](scripts/run_samples.py), [scripts/compare_retrieval.py](scripts/compare_retrieval.py) | Verdict agreement and retrieval hit rate against `samples/expected.json` |
| Release gate + regression investigation | ✅ | [release/](release/), [regression_crew/](regression_crew/) | GO / NO-GO in code; a crew explains regressions |
| RAGAS metrics | ✅ | [scripts/ragas_dataset.py](scripts/ragas_dataset.py), [ragas_eval/evaluate.py](ragas_eval/evaluate.py) | Faithfulness, context recall and precision on the evaluation's own samples, next to verdict agreement and hit rate; own venv; costs judge tokens, so run deliberately (`--limit`) |

## Delivery

| Concept | Status | Where | Why this way |
|---|---|---|---|
| Seeded, reproducible data | ✅ | [scripts/generate_samples.py](scripts/generate_samples.py), `samples/expected.json` | Synthetic documents with an answer key |
| Containers + Compose | ✅ | [docker-compose.yml](docker-compose.yml), `Dockerfile.*` | Postgres, Redis, workers, API, UI, Prometheus, MCP server, analyzer, Grafana |
| Cloud deployment | ≈ Azure instead of AWS | [deploy/azure/deploy.ps1](deploy/azure/deploy.ps1) | ACR = ECR, Container Apps = ECS Fargate, Container Apps secrets = SSM |
| CI | ✅ | [.github/workflows/pci-precheck-agent.yml](../.github/workflows/pci-precheck-agent.yml) | Lint, the no-LLM tests against real pgvector and Redis, the router's accuracy gate, image builds; a manual deploy job with OpenID Connect (no stored password) |
| Hybrid deployment (hosted UI, local backend through a tunnel) | ✅ | [deploy/hybrid/](deploy/hybrid/README.md), compose `tunnel` | Streamlit Community Cloud UI → Cloudflare quick tunnel → the API; evidence and data stay on our machine; only the token-protected API is exposed |
