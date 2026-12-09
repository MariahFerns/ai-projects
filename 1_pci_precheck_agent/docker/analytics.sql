-- The analytics schema: the ONLY data the text-to-SQL feature (agent/analytics.py, pages/analytics.py and the
-- MCP tool run_analytics_sql) can query. Run by scripts/setup_analytics_reader.py as the app's database user.
--
-- Why views in their own schema:
--   - The LLM writes the SQL, so it must only be able to reach data that's safe to show. These views expose
--     verdicts and metadata only: no evidence quotes or reasons (client document text), no assessor ratings,
--     feedback, corrections or thumbs-down analyses (internal), no checkpoints or embeddings.
--   - A view runs with its OWNER's rights, so the analytics_reader user needs SELECT on these views and
--     nothing at all on the real tables: even a query that slipped past the SQL check couldn't read them.
--   - The JSONB results are flattened into plain columns, so the LLM writes simple SQL (no JSON operators).
-- CREATE OR REPLACE: safe to run again after a change.

CREATE SCHEMA IF NOT EXISTS analytics;

-- One row per review
CREATE OR REPLACE VIEW analytics.reviews AS
SELECT thread_id,
       file_name,
       source,                                                  -- app / run_samples / test
       status,                                                  -- needs rework / ready for assessor / ...
       doc_type,
       created_at,
       (summary -> 'counts' ->> 'pass')::int         AS checks_passed,
       (summary -> 'counts' ->> 'fail')::int         AS checks_failed,
       (summary -> 'counts' ->> 'insufficient')::int AS checks_insufficient
FROM runs;

-- One row per check of a review
CREATE OR REPLACE VIEW analytics.check_results AS
SELECT r.thread_id,
       r.source,
       r.doc_type,
       r.created_at,
       c ->> 'precheck_id'                                                    AS precheck_id,
       c ->> 'title'                                                          AS title,
       c ->> 'requirement'                                                    AS requirement,
       c ->> 'verdict'                                                        AS agent_verdict,
       COALESCE(r.summary -> 'final_verdicts' ->> (c ->> 'precheck_id'), c ->> 'verdict') AS final_verdict,
       (c ->> 'evidence_verified')::boolean                                   AS evidence_verified
FROM runs r
CROSS JOIN LATERAL jsonb_array_elements(r.results) AS c
WHERE jsonb_typeof(r.results) = 'array';

-- One row per evaluation run (scripts/run_samples.py)
CREATE OR REPLACE VIEW analytics.eval_runs AS
SELECT id, run_at, embed_backend, search_type, subset, documents, checks,
       doc_type_accuracy, verdict_agreement, retrieval_hit_rate,
       sample_set, COALESCE(llm_model, totals->'run'->>'llm_model') AS llm_model
FROM eval_runs;
