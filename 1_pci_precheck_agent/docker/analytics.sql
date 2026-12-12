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
--
-- Row-level security (which clients' reviews a user may see), at the bottom of this file:
--   - The LLM, the prompt and the SQL check can't enforce "this user sees only client A": a question can ask
--     for client B. So Postgres filters the rows, whatever the SQL says.
--   - The views are owned by analytics_owner (created by the setup script: no login, NOT a superuser). The
--     app's own user is a superuser, and a superuser skips row-level security entirely, so with it as the
--     views' owner no policy would ever apply.
--   - agent/analytics.run_sql sets app.clients (the caller's client ids, comma-separated) and app.all_clients
--     ('on' for a lead) for its transaction only. The policy lets the views' owner read a run only if its
--     client is in that list. A missing setting matches nothing: it fails closed.
-- CREATE OR REPLACE: safe to run again after a change. A new view column goes at the END of its view
-- (Postgres can only add columns there when replacing a view).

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
       (summary -> 'counts' ->> 'insufficient')::int AS checks_insufficient,
       client_id                                                -- whose evidence (the clients table)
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
       (c ->> 'evidence_verified')::boolean                                   AS evidence_verified,
       r.client_id
FROM runs r
CROSS JOIN LATERAL jsonb_array_elements(r.results) AS c
WHERE jsonb_typeof(r.results) = 'array';

-- One row per evaluation run (scripts/run_samples.py). No client data, so no row-level security
CREATE OR REPLACE VIEW analytics.eval_runs AS
SELECT id, run_at, embed_backend, search_type, subset, documents, checks,
       doc_type_accuracy, verdict_agreement, retrieval_hit_rate,
       sample_set, COALESCE(llm_model, totals->'run'->>'llm_model') AS llm_model
FROM eval_runs;

-- ---------- Row-level security ----------
ALTER VIEW analytics.reviews OWNER TO analytics_owner;
ALTER VIEW analytics.check_results OWNER TO analytics_owner;
ALTER VIEW analytics.eval_runs OWNER TO analytics_owner;

-- With RLS on, a role that isn't a superuser (and doesn't own the table) sees only the rows a policy allows.
-- The app's user (superuser, owner of runs) is unaffected: reviews, the worker, the API and MCP work as before.
ALTER TABLE runs ENABLE ROW LEVEL SECURITY;

-- The analytics views (through their owner): only the clients in this transaction's scope.
-- A run without a client (older reviews, evaluation runs) only with all_clients ('on', a lead).
DROP POLICY IF EXISTS analytics_scope ON runs;
CREATE POLICY analytics_scope ON runs FOR SELECT TO analytics_owner
    USING (current_setting('app.all_clients', true) = 'on'
           OR client_id = ANY (string_to_array(current_setting('app.clients', true), ',')));

-- Grafana (grafana_reader reads runs directly) is the staff's internal dashboard: every row, on purpose.
-- Without a policy it would see no reviews at all. scripts/setup_grafana_reader.py creates the same policy,
-- for when it runs after this file.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'grafana_reader') THEN
        DROP POLICY IF EXISTS grafana_all ON runs;
        CREATE POLICY grafana_all ON runs FOR SELECT TO grafana_reader USING (true);
    END IF;
END
$$;
