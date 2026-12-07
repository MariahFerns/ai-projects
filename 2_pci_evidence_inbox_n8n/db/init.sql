-- Runs once, when the Postgres data volume is empty (docker-entrypoint-initdb.d).
-- n8n keeps its own tables in the "n8n" database; the workflows' business data lives in "evidence_inbox".
-- All clients and people here are fictional (the same two companies as project 1's sample documents).

CREATE DATABASE evidence_inbox;
\connect evidence_inbox

-- Assessed organisations. assessor_email receives approvals, alerts and the digest for this client.
CREATE TABLE clients (
    id              text PRIMARY KEY,
    name            text NOT NULL,
    assessor_email  text,
    assessment_due  date NOT NULL
);

-- Who may send evidence for a client. Mail from anyone else is labelled PCI/Ignored and never reaches an LLM.
CREATE TABLE client_contacts (
    email       text PRIMARY KEY,               -- stored lower-case
    client_id   text NOT NULL REFERENCES clients(id),
    name        text
);

-- The evidence request list ("what we need from you") per client, one row per PCI DSS v4.0.1 item.
CREATE TABLE evidence_requests (
    id              serial PRIMARY KEY,
    client_id       text NOT NULL REFERENCES clients(id),
    requirement_id  text NOT NULL,              -- e.g. 12.10.1
    item            text NOT NULL,              -- what the client must send
    status          text NOT NULL DEFAULT 'outstanding'
                    CHECK (status IN ('outstanding', 'received', 'needs_review', 'accepted')),
    due_date        date NOT NULL,
    received_at     timestamptz,
    UNIQUE (client_id, requirement_id)
);

-- Every attachment that passed the card-data scan and was classified.
CREATE TABLE evidence_files (
    id                serial PRIMARY KEY,
    client_id         text NOT NULL REFERENCES clients(id),
    request_id        integer REFERENCES evidence_requests(id),   -- NULL when it matched no request
    gmail_message_id  text NOT NULL,
    file_name         text NOT NULL,
    doc_type          text,
    title             text,
    doc_date          text,
    requirement_ids   text[] NOT NULL DEFAULT '{}',
    confidence        numeric(3,2),
    status            text NOT NULL CHECK (status IN ('mapped', 'needs_review')),
    received_at       timestamptz NOT NULL DEFAULT now()
);

-- Idempotency: a message is claimed here (INSERT ... ON CONFLICT DO NOTHING) before anything is done with it,
-- so a Pub/Sub retry, the 15-minute safety-net poll and a manual re-run can never reply twice.
CREATE TABLE processed_messages (
    gmail_message_id  text PRIMARY KEY,
    thread_id         text NOT NULL,
    client_id         text REFERENCES clients(id),
    category          text,   -- evidence_submission | client_question | other | ignored | chd_quarantine | unscannable
    outcome           text NOT NULL DEFAULT 'processing',
    claimed_at        timestamptz NOT NULL DEFAULT now(),
    finished_at       timestamptz
);

-- Cardholder data found in an email. Records WHERE and WHAT KIND, never the card number itself.
CREATE TABLE chd_incidents (
    id                serial PRIMARY KEY,
    gmail_message_id  text NOT NULL,
    client_id         text REFERENCES clients(id),
    locations         text[] NOT NULL,          -- "email body", "transactions.csv", ...
    finding_types     text[] NOT NULL,          -- pan | track_data | cvv
    match_count       integer NOT NULL,
    detected_at       timestamptz NOT NULL DEFAULT now()
);

-- Client questions, the AI draft, and what the assessor decided.
CREATE TABLE client_questions (
    id                serial PRIMARY KEY,
    gmail_message_id  text NOT NULL UNIQUE,
    thread_id         text NOT NULL,
    client_id         text REFERENCES clients(id),
    subject           text,
    draft_answer      text,
    decision          text NOT NULL DEFAULT 'pending'
                      CHECK (decision IN ('pending', 'approved', 'declined')),
    created_at        timestamptz NOT NULL DEFAULT now(),
    decided_at        timestamptz
);

-- Gmail label name -> id (the Gmail API labels messages by id). Filled by workflow 50.
CREATE TABLE gmail_labels (
    name      text PRIMARY KEY,
    label_id  text NOT NULL
);

-- Gmail push subscription state (users.watch expires after 7 days; workflow 50 renews it daily).
CREATE TABLE gmail_watch (
    email       text PRIMARY KEY,
    history_id  text,
    expiration  timestamptz,
    renewed_at  timestamptz NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------- demo data (fictional)
-- Contacts and assessor addresses are filled from .env by scripts/setup.ps1.
INSERT INTO clients (id, name, assessment_due) VALUES
    ('bluepeak',    'Bluepeak Payments Ltd',      CURRENT_DATE + 21),
    ('harbourline', 'Harbourline Retail Group',   CURRENT_DATE + 35);

-- The same PCI DSS v4.0.1 request list for both clients
INSERT INTO evidence_requests (client_id, requirement_id, item, due_date)
SELECT c.id, r.requirement_id, r.item, c.assessment_due - 7
FROM clients c
CROSS JOIN (VALUES
    ('1.2.3',  'Network diagram showing all connections to the cardholder data environment'),
    ('1.2.4',  'Data-flow diagram showing all account data flows'),
    ('2.2.1',  'System configuration (hardening) standards'),
    ('3.2.1',  'Data retention and disposal policy'),
    ('6.3.3',  'Patch records showing critical patches installed within one month'),
    ('8.3.6',  'Password configuration evidence (minimum length 12, complexity)'),
    ('10.4.1', 'Evidence of daily security log reviews'),
    ('11.3.1', 'Internal vulnerability scan reports, last four quarters'),
    ('11.3.2', 'External ASV scan reports (passing), last four quarters'),
    ('11.4.3', 'External penetration test report, last 12 months'),
    ('11.4.5', 'Segmentation test results'),
    ('12.1.1', 'Information security policy (approved, current)'),
    ('12.6.1', 'Security awareness program and training completion records'),
    ('12.8.1', 'List of third-party service providers and services provided'),
    ('12.10.1','Incident response plan')
) AS r(requirement_id, item);

-- Harbourline is further along, so the digest has something to show on day one
UPDATE evidence_requests SET status = 'received', received_at = now() - interval '3 days'
WHERE client_id = 'harbourline' AND requirement_id IN ('1.2.3', '12.1.1', '12.10.1', '11.3.2');
UPDATE evidence_requests SET status = 'accepted', received_at = now() - interval '9 days'
WHERE client_id = 'harbourline' AND requirement_id IN ('2.2.1', '3.2.1');
