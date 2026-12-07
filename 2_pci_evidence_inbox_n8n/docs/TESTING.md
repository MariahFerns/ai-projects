# Testing

How the PCI DSS Evidence Inbox is tested, from unit tests that need nothing but Node.js to end-to-end runs through Gmail. For a guided tour of the running system, see [WALKTHROUGH.md](WALKTHROUGH.md).

| Level | What it covers | Needs | Command |
|---|---|---|---|
| 1. Unit tests | card-data scanner, Office file reader | Node.js 18+ | `node --test tests/*.test.mjs` |
| 2. n8n harness | workflow 10's extraction and scan nodes inside the real, pinned n8n image | Docker | `node tests/n8n_harness.mjs` |
| 3. Deployment checks | containers, published workflows, tunnel, MCP connection, Gmail watch | the running stack | `simulate_pubsub.ps1`, `check_mcp.ps1`, SQL below |
| 4. End-to-end | real emails through Gmail, Pub/Sub, ngrok, n8n, Groq and the MCP server | everything, plus two Gmail accounts | test cases E2E-01 … E2E-09 |
| 5. Regression checks | the problems found on the first live run (23 Nov 2026) | the running stack | R-01 … R-09 |

Levels 1 and 2 need no accounts or keys and run in a minute. Run them after every change in `build/`. CI runs both on every push that touches this folder ([`pci-evidence-inbox.yml`](../../.github/workflows/pci-evidence-inbox.yml)), and also fails if `workflows/*.json` differ from what `build/build_workflows.mjs` generates.

## 1. Unit tests

```powershell
node --test tests/*.test.mjs
```

Expected: `# pass 19`, `# fail 0`. The tests load the Code-node sources from `build/code/` (the part above the `// ---- n8n glue ----` marker), so they test exactly the code that runs in n8n.

**`tests/pan_scan.test.mjs`** (12 tests, the card-data scanner)

| Test | Checks |
|---|---|
| Luhn checksum | valid and invalid check digits |
| brand ranges and lengths | Visa, Mastercard incl. 2-series, Amex, Discover, JCB, Diners, UnionPay, RuPay; wrong lengths rejected |
| finds PANs written in the usual ways | plain, spaced, dashed |
| counts several PANs | more than one number in a text |
| ignores masked and truncated numbers | `411111******1111`, first six / last four: allowed to be displayed |
| ignores ordinary numbers | phone numbers, invoice ids, dates |
| a PAN next to other digits is still found | boundaries |
| track data | track 1 (`%B…^…^`) and track 2 (`;…=…`) |
| CVV next to its label, but not text about CVVs | "CVV: 123" is caught, "we never store the CVV" isn't |
| policy text full of numbers is clean | requirement numbers, versions, dates in a real policy |
| scanAll reports kinds and locations, never the numbers | the output can't leak a PAN |
| clean input | no false positives on empty or plain text |

**`tests/office_text.test.mjs`** (7 tests, the `.docx`/`.xlsx` reader written for the Code node)

| Test | Checks |
|---|---|
| docx: paragraphs become lines | basic text extraction |
| docx: a card number split across runs is found | Word splits text into formatting runs; they're joined before scanning |
| docx: XML entities are decoded | `&amp;` etc. |
| xlsx: shared-string cells are read | Excel's shared-strings table |
| not a zip → throws | the caller then marks the file unscannable (fail closed) |
| styles and metadata parts are skipped | only document text is scanned |
| project 1 sample .docx files read cleanly | real documents (skipped if project 1 isn't next to this one) |

## 2. n8n integration harness

```powershell
node tests/n8n_harness.mjs
```

The harness copies workflow 10's nodes from *Split attachments* to *Scan for card data* into scenario workflows, puts a "read files from disk" node in front of them instead of Gmail, and runs each with `n8n execute` in the pinned n8n image, with file access limited to `samples/`. Output goes to `.tmp/harness/`.

| Scenario | Attachments | Expected |
|---|---|---|
| clean evidence | `irp_clean.pdf`, `pentest_report.pdf`, `isp_clean.docx`, `tpsp_list.xlsx` | route `intake`, 4 files with text, excerpts present |
| card data in a CSV, next to a clean PDF | `test_transactions.csv`, `irp_clean.pdf` | route `quarantine` (one bad file quarantines the email), 3 PANs located in `test_transactions.csv` only, **no card number anywhere in the output** |
| card data in Word | `chargeback_notes.docx` | `quarantine`, types `pan` + `cvv`, body text blanked |
| image, next to a clean document | `firewall_rules_screenshot.png`, `isp_clean.docx` | `hold`, only the image listed as unscannable |
| scanned PDF | `scanned_policy_page.pdf` | `hold`, unscannable (no text layer) |
| card data in the email body | none | `quarantine`, location `email body` |
| question | none | `classify` |

Expected: 7 lines starting with `ok`. Regenerate the sample files with `node scripts/make_samples.mjs` if needed.

## 3. Deployment checks

Run these after `.\scripts\setup.ps1 -Activate`, after changing `.env`, or whenever something looks wrong.

```powershell
docker compose ps                  # n8n and postgres "healthy", ngrok "Up"
.\scripts\simulate_pubsub.ps1      # the public side of the tunnel
.\scripts\check_mcp.ps1            # n8n -> project 1's MCP server
```

**`simulate_pubsub.ps1`** sends what Google and the internet would send through the ngrok address:

| Check | Expected | Shows |
|---|---|---|
| push with the right token | 204 | Pub/Sub can reach workflow 00 (and it runs once) |
| push with a wrong token | 403 | the verification token is enforced |
| `/` through the tunnel | 404 | the editor isn't public |
| `/rest/settings` through the tunnel | 404 | the API isn't public |

**`check_mcp.ps1`**: the token in `.env` is a whole JWT and not expired; *initialize* with it returns 200 and without it 401, from inside the n8n container; the server offers `search_pci_standard` and `search_remediation_playbook`, the two tools workflow 30 enables. The token is never printed.

**Database checks.** PowerShell mangles double quotes inside native-command arguments, so send SQL through stdin:

```powershell
# all 8 workflows published?
'SELECT name, active FROM workflow_entity ORDER BY name;' | docker exec -i pci_inbox_postgres psql -U n8n -d n8n
# Gmail push active, and labels created?
'SELECT email, expiration FROM gmail_watch; SELECT * FROM gmail_labels;' | docker exec -i pci_inbox_postgres psql -U n8n -d evidence_inbox
# who counts as a client sender?
'SELECT * FROM client_contacts;' | docker exec -i pci_inbox_postgres psql -U n8n -d evidence_inbox
```

Expected: 8 rows `t`; a watch expiring about 7 days ahead; 5 `PCI/*` labels; your test sender(s) listed.

## 4. End-to-end test cases

Nine cases, one per behaviour. Each is tied to the question a reviewer would ask about it, so the test list doubles as a demo script. Variants of the same behaviour (card data in Word or in the email body, a scanned PDF) aren't separate cases: the [n8n harness](#2-n8n-integration-harness) checks them on every run, and you can send them as optional extras.

Send from the client test account (listed in `client_contacts` as a Bluepeak contact) to the inbox account. Attachments are in `samples/`.

**Wait about a minute between test emails.** Groq's free tier allows about 8,000 tokens a minute, and a client question alone can use most of that.

| ID | Scenario | Question it answers |
|---|---|---|
| E2E-01 | Evidence email gets a receipt | "How do you know what was received? Does the AI decide?" |
| E2E-02 | Card data in an attachment is quarantined | "What if a client emails card data? Does the LLM ever see it?" |
| E2E-03 | A file that can't be scanned is held | "What if the card number is in a screenshot or a scanned PDF?" |
| E2E-04 | Client question → draft and approval email | "How do you stop the AI giving wrong advice, or advice that breaks assessor independence?" |
| E2E-05 | Assessor approves → answer sent | "How does approval work from a phone? Why do you need ngrok?" |
| E2E-06 | Assessor declines → Gmail draft | "What if the draft is wrong?" |
| E2E-07 | Duplicate notification ignored | "What if Google sends the notification twice?" |
| E2E-08 | Unknown sender ignored | "What about spam, or someone who isn't the client?" |
| E2E-09 | Daily digest and weekly reminders | "How do you track and chase missing evidence?" |

| ID | Send / do | Expected | Verify |
|---|---|---|---|
| E2E-01 | `irp_clean.pdf` + `pentest_report.pdf` + `tpsp_list.xlsx`, subject "Evidence batch 1" | receipt in the thread listing 12.10.1, 11.4.3, 12.8.1 and the items still outstanding; label `PCI/Processed` | those 3 `evidence_requests` rows `received`; 3 `evidence_files` rows `mapped` |
| E2E-02 | `test_transactions.csv`, subject "Transaction logs as requested" | label `PCI/Quarantine`, removed from the inbox; assessor alert; client asked to redact and resend; **no LLM call** | `chd_incidents`: location `test_transactions.csv`, type `pan`, count 3; the number appears in neither email; workflow 10's execution has no saved data. *Optional variants:* `chargeback_notes.docx` (types `pan`, `cvv`), or `4111 1111 1111 1111` in the email body (location `email body`) |
| E2E-03 | `firewall_rules_screenshot.png` | label `PCI/Needs-Review`; assessor alerted; client acknowledged; no LLM call | `processed_messages.category = 'unscannable'`. *Optional variant:* `scanned_policy_page.pdf` (a PDF with no text layer), same result |
| E2E-04 | no attachment: "What do you need from us for requirement 11.3.2?" | approval email to the assessor with the draft and the sources used; the run shows *Waiting* in n8n | `client_questions.decision = 'pending'`; label `PCI/Awaiting-Approval`; *Draft answer → Logs* shows `search_pci_standard` calls |
| E2E-05 | click **Send to client** in E2E-04's approval email | the client gets the answer in the same thread, citing 11.3.2; label `PCI/Processed` | `decision = 'approved'`, `decided_at` set; the ngrok inspector shows the `/webhook-waiting/` request |
| E2E-06 | send another question, click **Don't send** (no click for 24 h has the same result) | a Gmail draft in the client's thread; nothing sent | `decision = 'declined'` |
| E2E-07 | after E2E-01 has finished, run `.\scripts\simulate_pubsub.ps1` (a second notification) | workflow 00 runs and finds nothing new; no second receipt | still one `processed_messages` row for E2E-01's message. A resent or forwarded email is a *new* message with a new id, so it would be processed: that's correct |
| E2E-08 | any email from an address not in `client_contacts` | label `PCI/Ignored`; no reply; no LLM call | `outcome` = `ignored: sender is not a registered client contact` |
| E2E-09 | in *40 Daily Digest & Reminders*, click *Run digest now*, then *Send reminders now* | assessor digest (received, outstanding, overdue, to review, awaiting approval, quarantined, stuck); a reminder to the client listing exactly the items still outstanding | the reminder's items = `SELECT requirement_id FROM evidence_requests WHERE client_id = 'bluepeak' AND status = 'outstanding'` (see below) |

### How missing evidence is computed (E2E-09)

Missing evidence is a **checklist**, not an AI judgement.

1. **The checklist.** `evidence_requests` holds one row per item the assessor asked each client for: requirement id, item, due date, and status. Every row starts as `outstanding`. In a real engagement this is the evidence request list loaded at kickoff; here `db/init.sql` seeds 15 items per fictional client.
2. **Ticking items off.** When a file arrives, workflow 20's LLM *suggests* requirement ids with a confidence score. Code (`build/code/intake_match.js`) keeps only ids that are on that client's list. The *Save evidence* query then sets the matching rows to `received` (confidence ≥ 0.7) or `needs_review` (lower, so a person decides). Only rows that are still `outstanding` or `needs_review` can change. Nothing is ever set to `accepted` automatically: that's the assessor's decision.
3. **Reading it.** "Missing" means `status = 'outstanding'`. The weekly reminder lists those rows, flagging any past their due date as overdue. Items in `needs_review` aren't chased, because the client did send something; they're counted in the assessor's digest instead. The receipt after each email and the agent's status tool (workflow 35) read the same table, so all three always agree.

```sql
-- what the Monday reminder lists for a client
SELECT requirement_id, item, due_date, due_date < CURRENT_DATE AS overdue
FROM evidence_requests
WHERE client_id = 'bluepeak' AND status = 'outstanding'
ORDER BY string_to_array(requirement_id, '.')::int[];
```

### Saving test evidence

Name files `<test id>_<step>_<what>_<date>`: emails as PDF (Gmail → *Print all* → *Save as PDF*), screenshots as PNG. Keep one folder per test, e.g. `evidence\E2E-02_card-data-quarantine\`. For anything you'll share, black out email addresses and add `_redacted` to that copy. Keep the originals, and the `.eml` downloads, private.

| Test | Files |
|---|---|
| E2E-01 | `E2E-01_01_client-evidence-email`, `_02_receipt-reply`, `_03_gmail-label-processed`, `_04_n8n-intake-execution`, `_05_db-evidence-files`, `_06_db-request-list` |
| E2E-02 | `E2E-02_01_client-csv-email`, `_02_assessor-chd-alert`, `_03_client-redact-request`, `_04_gmail-label-quarantine`, `_05_n8n-router-no-data`, `_06_db-chd-incident` |
| E2E-03 | `E2E-03_01_client-image-email`, `_02_assessor-hold-alert`, `_03_client-acknowledgement`, `_04_db-processed-unscannable` |
| E2E-04 | `E2E-04_01_client-question`, `_02_approval-request`, `_03_n8n-execution` (*Draft answer → Logs*) |
| E2E-05 | `E2E-05_01_client-answer`, `_02_db-decision-approved` |
| E2E-06 | `E2E-06_01_approval-request`, `_02_gmail-draft-in-thread`, `_03_db-decision-declined` |
| E2E-07 | `E2E-07_01_simulate-pubsub-output`, `_02_n8n-push-run-no-new-work`, `_03_db-single-claim` |
| E2E-08 | `E2E-08_01_unknown-sender-email_redacted`, `_02_gmail-label-ignored`, `_03_db-processed-ignored` |
| E2E-09 | `E2E-09_01_assessor-daily-digest`, `_02_client-reminder`, `_03_db-outstanding-items` |

If the question and the answer are in one client thread, save it once as `E2E-04-05_client-thread_<date>.pdf`. Before saving `E2E-02_01`, check that the PDF shows only the CSV's file name, not its contents.

Useful queries while testing:

```sql
-- the last emails handled, and how
SELECT gmail_message_id, client_id, category, outcome, claimed_at FROM processed_messages ORDER BY claimed_at DESC LIMIT 10;
-- the client's request list
SELECT requirement_id, status, received_at FROM evidence_requests WHERE client_id = 'bluepeak' ORDER BY requirement_id;
-- card data incidents (never contain the number)
SELECT * FROM chd_incidents ORDER BY id DESC;
-- questions and decisions
SELECT subject, decision, created_at, decided_at FROM client_questions ORDER BY id DESC;
```

```powershell
# the last runs of every workflow (n8n's own database)
'SELECT e.id, w.name, e.mode, e.status, e."startedAt" FROM execution_entity e JOIN workflow_entity w ON w.id = e."workflowId" ORDER BY e.id DESC LIMIT 15;' |
    docker exec -i pci_inbox_postgres psql -U n8n -d n8n
```

## 5. Regression checks: problems found on the first live run

These came up on 23 Nov 2026, the first run with a real Gmail account, ngrok and Pub/Sub. Each one is fixed; the check makes sure it stays fixed.

| ID | Problem | Fix | Check |
|---|---|---|---|
| R-01 | `ngrok/ngrok:3.39.13` doesn't exist on Docker Hub (tags carry a suffix) | pinned `3.39.13-alpine` | `docker compose pull ngrok` succeeds |
| R-02 | Docker Compose read `KEY=   # comment` as the value `# comment` for empty settings; n8n's webhook URL became `https://# Domains…` | comments moved to their own lines in `.env.example` and `.env` | `docker exec pci_inbox_n8n sh -c 'echo $WEBHOOK_URL'` shows `https://<NGROK_DOMAIN>/` |
| R-03 | publishing failed: "references workflow … which is not published" | `setup.ps1` publishes sub-workflows first: 90, 35, 20, 30, 10, then 00, 40, 50 | `setup.ps1 -Activate` prints 8 `published` lines |
| R-04 | `simulate_pubsub.ps1` reported 200 instead of 404: ngrok's free-plan warning page answers browser-like clients | the script sends `ngrok-skip-browser-warning` | 4 × `ok` |
| R-05 | the Gmail credential pointed at the OAuth client of another Google Cloud project | new `-ResetGmail` switch rewrites it from `.env` | the quota/consent errors name the intended project number |
| R-06 | Gmail "Quota exceeded … Total Query Cost" in a burst right after push was switched on: many pushes at once, each running a Gmail search, plus a backlog of mail | transient; the claim and the 15-minute poll mean nothing is lost (see "Known limits") | no new errors after the first minute of push |
| R-07 | MCP "Authentication failed": only part of the token was copied from a wrapped terminal line | `check_mcp.ps1` checks the token's shape and the connection | `check_mcp.ps1` all `ok` |
| R-08 | Groq rejected `search_remediation_playbook` "not in request.tools": n8n gives MCP tools node-prefixed names (`PCI_DSS_knowledge__MCP__…`), while the prompt used the bare names; it also listed 2 tools that don't exist | the prompt is generated with the exact prefixed names; only the 2 real tools enabled | E2E-04 completes; *Draft answer → Logs* shows prefixed tool calls only |
| R-09 | Groq "rate limit … tokens per minute (TPM): Limit 8000" during the agent loop | 5 retries 5 s apart on the 3 LLM nodes; k=3, at most 3 tool calls, 5 agent steps, 4 messages of memory | E2E-04 completes even right after another test (it may take up to a minute) |

## Resetting between test runs

**An email stuck in "processing".** A run that failed after claiming an email (for example R-07 or R-09) leaves it claimed, and it won't be retried by itself. To let the next push or 15-minute poll pick it up again (only works for mail from the last 2 days with no `PCI/*` label):

```sql
SELECT gmail_message_id, claimed_at FROM processed_messages WHERE outcome = 'processing';
DELETE FROM processed_messages WHERE outcome = 'processing' AND claimed_at < now() - interval '10 minutes';
```

**Start Bluepeak's request list again** (Harbourline keeps its seeded progress):

```sql
DELETE FROM evidence_files WHERE client_id = 'bluepeak';
UPDATE evidence_requests SET status = 'outstanding', received_at = NULL WHERE client_id = 'bluepeak';
```

**Re-send the same test email**: it's claimed by message id, so send a new email (a forward has a new id) rather than expecting a resend to be processed.

**Labels in Gmail**: search `label:PCI-Ignored` (or another `PCI-*` label), select all, remove the label.

**Everything from scratch**: `docker compose down -v` deletes **all** data, including n8n's owner account, credentials and Gmail login. Then run the setup again.

## Testing tips and known limits

- **Use a dedicated inbox account.** When push is switched on, workflow 00 handles every inbox email from the last 2 days that has no `PCI/*` label. In a personal mailbox, all of it gets labelled `PCI/Ignored`: nothing is deleted, answered or sent to an LLM, but it's noise.
- **ngrok's free-plan warning page**: browsers (and PowerShell, whose user agent looks like one) get a "You are about to visit" page first. Pub/Sub doesn't. Approval links work after one *Visit Site* click.
- **Don't run `n8n execute` inside the running container** for workflows other than the harness: it collides with the running instance's task broker on port 5679. Run workflows from the editor instead.
- **Windows PowerShell 5.1**: `2>&1` on a native command (like `docker`) turns its progress output into errors. Run the scripts without redirecting stderr.
- **Gmail quota**: a burst of pushes at once can exceed Gmail's per-user query quota for a minute (R-06). Planned improvement: workflow 00 skips a push if another run started a few seconds earlier, leaving the mail to that run or the poll.
- **Groq free tier**: space test questions about a minute apart (R-09). For heavier testing use a model with a higher tokens-per-minute limit (`GROQ_MODEL`) or a paid tier.
- **Gmail login lasts 7 days in Google's Testing mode**: if Gmail calls fail with `invalid_grant`, sign in again in the credential.
