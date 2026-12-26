-- Tables for runs, assessor feedback, corrections and the files of each review.
-- Run by Postgres on first start (docker-entrypoint-initdb.d) and again, harmlessly, by storage/pg_records.py.
-- LangGraph creates its own checkpoint and store tables (PostgresSaver.setup / PostgresStore.setup).
-- Every statement is "IF NOT EXISTS", so running this file again changes nothing that already exists.
-- pg_records.py splits this file on semicolons, so never put a semicolon inside a comment.

CREATE EXTENSION IF NOT EXISTS vector;  -- pgvector: the vector column type, distance operators, HNSW index

CREATE TABLE IF NOT EXISTS runs (
    thread_id      TEXT PRIMARY KEY,
    file_name      TEXT NOT NULL,
    source         TEXT NOT NULL DEFAULT 'app',     -- app / run_samples / test
    status         TEXT NOT NULL DEFAULT 'running',
    doc_type       TEXT,
    classification JSONB,
    results        JSONB,                           -- checked precheck results
    review         JSONB,                           -- assessor ratings
    summary        JSONB,
    report         JSONB,                           -- client report + its quality checks
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS runs_created ON runs (created_at DESC);

-- One row per rated precheck (👍 and 👎). Stage 2 reads it for training pairs and hard negatives.
CREATE TABLE IF NOT EXISTS feedback (
    id              BIGSERIAL PRIMARY KEY,
    thread_id       TEXT NOT NULL,
    file_name       TEXT,
    doc_type        TEXT,
    precheck_id     TEXT NOT NULL,
    requirement     TEXT,
    query           TEXT,
    retrieved       JSONB,                          -- chunks the retriever returned for this check
    llm_verdict     TEXT,
    llm_reason      TEXT,
    evidence_quote  TEXT,
    rating          TEXT NOT NULL,                  -- up / down
    correct_verdict TEXT,
    assessor_reason TEXT,
    cause           TEXT,                           -- wrong_chunks / wrong_judgement / bad_text / unclear_check
    correct_passage JSONB,                          -- chunk the assessor picked, if any
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS feedback_rating_cause ON feedback (rating, cause);
CREATE INDEX IF NOT EXISTS feedback_precheck ON feedback (precheck_id, rating);

-- 👎 rows only. The most recent ones per precheck go into that precheck's prompt.
CREATE TABLE IF NOT EXISTS corrections (
    id              BIGSERIAL PRIMARY KEY,
    thread_id       TEXT NOT NULL,
    doc_type        TEXT,
    precheck_id     TEXT NOT NULL,
    llm_verdict     TEXT,
    llm_reason      TEXT,
    correct_verdict TEXT,
    assessor_reason TEXT,
    cause           TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS corrections_precheck ON corrections (precheck_id, created_at DESC);
-- What the correction was about (the agent's quote, else the top retrieved chunk): embedded, so a later review
-- is shown the corrections whose evidence looks like its own (agent/nodes._pick_corrections)
ALTER TABLE corrections ADD COLUMN IF NOT EXISTS evidence TEXT;

-- ---------- Evidence packages ----------
-- The chunks and their embeddings are NOT in these tables: LangChain's PGVector store keeps them in its own
-- tables (langchain_pg_collection, langchain_pg_embedding), created by components/vector_store.py.

-- The files of each review (an evidence package can have several)
CREATE TABLE IF NOT EXISTS documents (
    doc_id         TEXT PRIMARY KEY,                -- "<thread_id>:d1", "<thread_id>:d2", ...
    thread_id      TEXT NOT NULL,
    position       INT NOT NULL,                    -- 1, 2, ... in upload order
    file_name      TEXT NOT NULL,
    classification JSONB,                           -- this file's detected type and metadata
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS documents_thread ON documents (thread_id);

-- ---------- Thumbs-down analysis (agent/thumbs_down_analysis.py) ----------
-- Where a feedback row came from: 'assessor' (real ratings in the app) or 'demo' (scripts/seed_demo_downvotes.py).
-- Demo rows never become corrections or stage 2 training data.
ALTER TABLE feedback ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'assessor';

-- One row per analysed 👎: was it justified, why did the LLM answer that way, and the recommended fix
CREATE TABLE IF NOT EXISTS thumbs_down_analyses (
    id                 BIGSERIAL PRIMARY KEY,
    feedback_id        BIGINT NOT NULL UNIQUE,         -- the 👎 analysed (feedback.id)
    analysed_for       DATE NOT NULL,                  -- the day the 👎 was given
    thread_id          TEXT NOT NULL,
    file_name          TEXT,
    precheck_id        TEXT NOT NULL,
    justified          TEXT NOT NULL,                  -- yes / no / partly
    root_cause         TEXT NOT NULL,                  -- retrieval_miss / wrong_judgement / quote_check / ...
    why_llm_answered   TEXT,
    evidence           TEXT,
    right_passage      TEXT,                           -- chunk id of the passage that answers the check, if found
    fix_type           TEXT NOT NULL,                  -- add_correction / reword_retrieval_query / ... / no_action
    fix_details        TEXT,
    fix_proposed_text  TEXT,
    confidence         REAL,
    analysis           JSONB,                          -- the full structured result
    status             TEXT NOT NULL DEFAULT 'proposed',  -- proposed / approved / rejected
    decided_by         TEXT,
    decided_at         TIMESTAMPTZ,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS thumbs_down_analyses_day ON thumbs_down_analyses (analysed_for);

-- Playbook edits the daily analysis proposes (agent/playbook_wiki.py): a new failure pattern or an addition
-- to one. Only a lead approves, and an approved edit is written to data/playbook_learned.yaml (applied_id)
CREATE TABLE IF NOT EXISTS playbook_edits (
    id           BIGSERIAL PRIMARY KEY,
    day          DATE NOT NULL,                     -- the analysed day it came from
    proposal     JSONB NOT NULL,                    -- the PlaybookEdit, as checked by validate()
    status       TEXT NOT NULL DEFAULT 'proposed',  -- proposed / approved / rejected
    decided_by   TEXT,
    decided_at   TIMESTAMPTZ,
    applied_id   TEXT,                              -- the learned entry's id (FP-LEARNED-n), once approved
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS playbook_edits_day ON playbook_edits (day);

-- The Jira ticket created for an approved analysis (components/jira.py). Stored so that asking again returns
-- the same ticket instead of creating a duplicate (the write is idempotent)
ALTER TABLE thumbs_down_analyses ADD COLUMN IF NOT EXISTS jira_key TEXT;
ALTER TABLE thumbs_down_analyses ADD COLUMN IF NOT EXISTS jira_url TEXT;

-- ---------- Analytics dashboard (pages/analytics.py) ----------
-- Charts a user pinned: the question, the checked SQL (re-run as the read-only analytics_reader) and how to draw it
CREATE TABLE IF NOT EXISTS dashboard_charts (
    id         BIGSERIAL PRIMARY KEY,
    title      TEXT NOT NULL,
    question   TEXT NOT NULL,
    sql        TEXT NOT NULL,
    chart      JSONB NOT NULL,                       -- {type, x, y, color, title}
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Insights a user saved (agent/analytics.insights): the question, the SQL, the data AS IT WAS (so a later
-- insight can compare with verified, dated numbers) and the report. The source of truth: the text is also
-- embedded in the vector store (collection insights_<backend>) so similar questions find it.
-- Not in the analytics schema: analytics_reader (the LLM's SQL) can't read it.
CREATE TABLE IF NOT EXISTS analytics_insights (
    id         BIGSERIAL PRIMARY KEY,
    question   TEXT NOT NULL,
    sql        TEXT NOT NULL,
    columns    JSONB NOT NULL,
    rows       JSONB NOT NULL,                       -- the result rows when the insight was made
    report     JSONB NOT NULL,                       -- {headline, findings: [{statement, numbers, verified}], caveats}
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ---------- Roles (components/auth.py): who decided, and what waits for a lead ----------
-- Every rating is saved with who gave it and their role, and who approved it if a lead had to
ALTER TABLE feedback ADD COLUMN IF NOT EXISTS decided_by TEXT;
ALTER TABLE feedback ADD COLUMN IF NOT EXISTS decided_role TEXT;
ALTER TABLE feedback ADD COLUMN IF NOT EXISTS approved_by TEXT;
-- An assessor's review that turns a fail into a pass waits here until a lead approves or rejects it
ALTER TABLE runs ADD COLUMN IF NOT EXISTS pending_review JSONB;

-- ---------- Guardrail events (components/guardrails.py) ----------
-- Every guardrail decision: an injection flagged, an upload quarantined for card data, personal data masked,
-- a chat message refused, text removed from an output. Never the raw card number or personal data itself.
CREATE TABLE IF NOT EXISTS guardrail_events (
    id         BIGSERIAL PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    thread_id  TEXT,                                 -- the review it happened in, if any
    kind       TEXT NOT NULL,                        -- injection, card_data, pii_masked, input_refused, output_redacted
    action     TEXT NOT NULL,                        -- flagged, quarantined, masked, refused, redacted
    detail     JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS guardrail_events_created ON guardrail_events (created_at);

-- ---------- Evaluation runs (scripts/run_samples.py) ----------
-- One row per run, so dashboards can show verdict agreement and retrieval hit rate over time
CREATE TABLE IF NOT EXISTS eval_runs (
    id                 BIGSERIAL PRIMARY KEY,
    run_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    embed_backend      TEXT,
    search_type        TEXT,
    subset             BOOLEAN NOT NULL DEFAULT false,  -- true when only some samples were run
    documents          INT,
    checks             INT,
    doc_type_accuracy  REAL,
    verdict_agreement  REAL,
    retrieval_hit_rate REAL,
    totals             JSONB
);
-- Which sample set (main, or hard: samples/hard/) and which reviewer LLM. The release gate reads only full
-- main-set runs with the default backend, search type and model
ALTER TABLE eval_runs ADD COLUMN IF NOT EXISTS sample_set TEXT NOT NULL DEFAULT 'main';
ALTER TABLE eval_runs ADD COLUMN IF NOT EXISTS llm_model TEXT;

-- ---------- The request trail and token usage (components/request_context.py, components/metrics.py) ----------
-- One request id follows a request through every hop: the API or the app, the queue, each worker attempt,
-- every LLM call and every guardrail decision. These tables are the durable record of that trail, kept per
-- review: Prometheus counters live in memory (lost on restart, no per-review breakdown) and Langfuse may be off
-- or unreachable. Langfuse stays the place for prompts and outputs, this is the ledger of what happened and
-- what it used.

-- One row per request into the system (an API call or an action in the app)
CREATE TABLE IF NOT EXISTS requests (
    request_id  TEXT PRIMARY KEY,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    thread_id   TEXT,                                 -- the review it concerns, if any
    kind        TEXT NOT NULL,                        -- start, resume, review, lead_decision, retry, chat, assistant, ...
    user_name   TEXT,
    role        TEXT,
    source      TEXT NOT NULL,                        -- api, app, script
    route       TEXT,                                 -- e.g. POST /reviews
    http_status INT,
    duration_ms INT,
    error       TEXT
);
CREATE INDEX IF NOT EXISTS requests_thread ON requests (thread_id, created_at);
CREATE INDEX IF NOT EXISTS requests_created ON requests (created_at);

-- One row per worker attempt of a queued review step (a retried step has several)
CREATE TABLE IF NOT EXISTS job_attempts (
    id          BIGSERIAL PRIMARY KEY,
    request_id  TEXT,
    thread_id   TEXT NOT NULL,
    job_id      TEXT,
    kind        TEXT,                                 -- start or resume
    attempt     INT,
    worker      TEXT,
    started_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at TIMESTAMPTZ,
    outcome     TEXT,                                 -- running, ok, error, permanent_error
    error       TEXT
);
CREATE INDEX IF NOT EXISTS job_attempts_thread ON job_attempts (thread_id, started_at);

-- One row per LLM call, with its tokens: the per-review token history
CREATE TABLE IF NOT EXISTS llm_calls (
    id            BIGSERIAL PRIMARY KEY,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    request_id    TEXT,
    thread_id     TEXT,                               -- the review (or chat / assistant thread)
    source        TEXT,                               -- app, chat, assistant, run_samples, test, script
    node          TEXT,                               -- the graph node that made the call, e.g. run_precheck
    model         TEXT,
    input_tokens  INT NOT NULL DEFAULT 0,
    output_tokens INT NOT NULL DEFAULT 0,
    latency_ms    INT,
    outcome       TEXT NOT NULL DEFAULT 'ok',         -- ok or error
    error         TEXT
);
CREATE INDEX IF NOT EXISTS llm_calls_thread ON llm_calls (thread_id, created_at);
CREATE INDEX IF NOT EXISTS llm_calls_request ON llm_calls (request_id);
CREATE INDEX IF NOT EXISTS llm_calls_created ON llm_calls (created_at);

ALTER TABLE guardrail_events ADD COLUMN IF NOT EXISTS request_id TEXT;
CREATE INDEX IF NOT EXISTS guardrail_events_thread ON guardrail_events (thread_id, created_at);

-- Prices per million tokens, to show what a review costs. A model without a row shows no cost (not zero).
-- On a free tier this is what the review WOULD cost on a paid one.
CREATE TABLE IF NOT EXISTS llm_prices (
    model              TEXT PRIMARY KEY,
    input_per_million  NUMERIC NOT NULL,
    output_per_million NUMERIC NOT NULL,
    source             TEXT
);
INSERT INTO llm_prices (model, input_per_million, output_per_million, source)
VALUES ('qwen/qwen3.8-27b', 0.80, 4.00, 'Groq model page, 2026-12'),
       ('openai/gpt-oss-120b', 0.33, 0.71, 'console.groq.com/docs/models, 2026-12-04 (cached input 0.17 not modelled)')
ON CONFLICT (model) DO NOTHING;

-- ---------- Clients: whose evidence a review is (row-level security for analytics, docker/analytics.sql) ----------
-- The client a review belongs to is chosen when it's started (the upload form, POST /reviews), from the clients
-- the signed-in user is assigned to (the "clients" claim of the token, components/auth.py). Not the organisation
-- the LLM read from the document: that's text from the upload, and access control can't rest on it.
-- Adding a client is one INSERT into this table (the two fictional sample companies are seeded).
CREATE TABLE IF NOT EXISTS clients (
    client_id  TEXT PRIMARY KEY,                     -- short id, used in tokens, e.g. bluepeak
    name       TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
INSERT INTO clients (client_id, name)
VALUES ('bluepeak', 'Bluepeak Payments Ltd'),
       ('harbourline', 'Harbourline Retail Group')
ON CONFLICT (client_id) DO NOTHING;
-- NULL for reviews started before clients existed and for evaluation runs (scripts/run_samples.py): leads only
ALTER TABLE runs ADD COLUMN IF NOT EXISTS client_id TEXT REFERENCES clients (client_id);
CREATE INDEX IF NOT EXISTS runs_client ON runs (client_id);
-- The clients a saved insight or pinned chart was made with (the saver's scope). Shown only to users whose
-- scope covers it. NULL = made with every client in scope (a lead), so leads only
ALTER TABLE analytics_insights ADD COLUMN IF NOT EXISTS scope TEXT[];
ALTER TABLE dashboard_charts ADD COLUMN IF NOT EXISTS scope TEXT[];

-- Tokens and cost per review and model
CREATE OR REPLACE VIEW review_usage AS
SELECT c.thread_id, c.model,
       count(*)                                     AS calls,
       count(*) FILTER (WHERE c.outcome <> 'ok')    AS failed_calls,
       sum(c.input_tokens)                          AS input_tokens,
       sum(c.output_tokens)                         AS output_tokens,
       round((sum(c.input_tokens) * p.input_per_million + sum(c.output_tokens) * p.output_per_million) / 1000000, 4)
                                                    AS cost_usd,
       min(c.created_at)                            AS first_call,
       max(c.created_at)                            AS last_call,
       -- The effective price actually paid per million tokens, input and output together. Not the list price:
       -- output costs several times input, so a review with long answers costs more per token
       round((sum(c.input_tokens) * p.input_per_million + sum(c.output_tokens) * p.output_per_million)
             / NULLIF(sum(c.input_tokens) + sum(c.output_tokens), 0), 4)
                                                    AS usd_per_million
FROM llm_calls c LEFT JOIN llm_prices p ON p.model = c.model
WHERE c.thread_id IS NOT NULL
GROUP BY c.thread_id, c.model, p.input_per_million, p.output_per_million;
