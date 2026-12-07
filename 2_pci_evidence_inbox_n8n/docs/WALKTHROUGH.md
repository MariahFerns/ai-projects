# Walkthrough

A guided tour of the running system: what to open, what to send, and what to look at as each email goes through. It assumes the [setup in the README](../README.md#setup) is done (all 8 workflows published, Gmail connected, ngrok running). For test cases with expected results, see [TESTING.md](TESTING.md).

Allow about 20 minutes. All names, companies and card numbers are fictional (see the README's disclaimer).

## 0. Before you start

Open these four windows side by side. Together they show every hop of an email.

| Window | Address | What it shows |
|---|---|---|
| n8n editor | http://localhost:5678 | the workflows, and *Executions* (every run, with its data, except workflow 10's) |
| ngrok inspector | http://localhost:4040 | every request that came in through the tunnel: Pub/Sub pushes and approval clicks |
| Gmail, inbox account | gmail.com | the `PCI/*` labels being applied, the replies the system sends |
| Gmail, "client" account | gmail.com | the test sender (a contact of the fictional client Bluepeak Payments Ltd) |

Optional, to see the database side: `docker exec -it pci_inbox_postgres psql -U n8n -d evidence_inbox`.

Check that everything is up:

```powershell
docker compose ps                 # n8n and postgres "healthy", ngrok "Up"
.\scripts\simulate_pubsub.ps1     # 204 / 403 / 404 / 404
.\scripts\check_mcp.ps1           # n8n can reach project 1's MCP server
```

## 1. A tour of n8n

In the editor, *Overview → Workflows* lists eight workflows. Every one has a yellow sticky note explaining it; open them in this order:

| Workflow | What to notice |
|---|---|
| **00 Gmail Push Receiver** | Two triggers into the same path: the **Pub/Sub push** webhook and a **15-minute schedule** (the safety net). Open *Pub/Sub push → Production URL*: it's the ngrok address, the only part of n8n Google can reach. The *Claim message* node is the idempotency lock (`INSERT … ON CONFLICT DO NOTHING`). |
| **10 Email Router** | *Settings → Save successful/failed production executions = Do not save*. This workflow sees raw email, possibly with card data, so n8n keeps no copy of it. *Scan for card data* runs **before** the only LLM node in the workflow (*Question or nothing?*). |
| **20 Evidence Intake** | Three branches from *Mode*: quarantine (no LLM, fixed templates), hold (for a person), intake (LLM classifies, code checks the result against the request list). |
| **30 Client Question** | The AI Agent with its four sub-nodes: Groq model, Postgres memory, **PCI DSS knowledge (MCP)** (only 2 read-only tools enabled) and **Client evidence status** (a sub-workflow). Then *Ask assessor*: Gmail "send and wait", which pauses the run until the assessor clicks. |
| **35 Tool: Client Evidence Status** | Tiny: one SQL query. The `client_id` comes from the router, not from the LLM, so the agent can only ever see its own client's list. |
| **40 Daily Digest & Reminders** | Two schedules (weekdays 08:00 digest, Mondays 09:00 reminders) and two manual triggers for demos. |
| **50 Gmail Setup & Watch Renewal** | Creates the `PCI/*` labels and calls Gmail `users.watch`, which expires after 7 days, so it runs daily. |
| **90 Error Alert** | The error workflow for all the others: emails the admin the workflow, node and execution link, never the data. |

The workflows are generated from `build/build_workflows.mjs`; the Code nodes' sources are real files in `build/code/` with unit tests. Edits made in the editor are overwritten by the next `setup.ps1`.

## 2. Follow an evidence email

**Send** from the client account to the inbox, subject "Evidence batch 1", attaching `samples/irp_clean.pdf`, `samples/pentest_report.pdf` and `samples/tpsp_list.xlsx`.

**Watch it go through** (usually within 30 seconds; up to a minute when Groq is busy):

1. **ngrok inspector**: a `POST /webhook/gmail-push?token=…` from Google, answered `204`. Google's push only says "the mailbox changed"; it carries no email content.
2. **n8n → Executions**: *00 Gmail Push Receiver* lists unlabelled inbox mail, claims the new message and starts the router.
3. *10 Email Router* shows as a run **without data**, by design. It downloads the email, checks the sender is a Bluepeak contact, extracts the text of each file (PDF, and `.xlsx` unzipped in a Code node), scans it for card data, finds none, and passes the files to intake.
4. *20 Evidence Intake*: open it. *Classify document* (the LLM) proposes a document type and requirement ids for each file; *Match to request list* keeps only ids that are on Bluepeak's request list, and sends anything under 0.7 confidence to review.
5. **Client mailbox**: a receipt in the same thread, listing each file against its requirement (12.10.1 incident response plan, 11.4.3 penetration test, 12.8.1 service-provider list) and the items still outstanding. It's a template filled from database rows, not LLM prose, so it can't promise anything the database doesn't say.
6. **Inbox mailbox**: the email now has the label `PCI/Processed`.

**How the system knows what's received and what's missing:** each client has a checklist, the `evidence_requests` table, with one row per item the assessor asked for. Every row starts as `outstanding`. This email ticked three rows off: `received` when the match was confident, `needs_review` when it wasn't. The LLM can only suggest requirement ids; code accepts only ids that are on this client's list, and only the assessor can mark an item `accepted`. The receipt, the agent's status tool and the weekly reminder all read this table. See [How missing evidence is computed](TESTING.md#how-missing-evidence-is-computed-e2e-09).

**In the database:**

```sql
SELECT requirement_id, item, status, received_at FROM evidence_requests
WHERE client_id = 'bluepeak' ORDER BY status, requirement_id;
SELECT file_name, doc_type, requirement_ids, confidence, status FROM evidence_files ORDER BY id DESC LIMIT 5;
```

## 3. Card data arrives by email

**Send** `samples/test_transactions.csv` with the subject "Transaction logs as requested". It contains public test card numbers.

1. *10 Email Router*: the scanner finds 3 card numbers (13–19 digits, Luhn checksum, card brand ranges). The email goes to quarantine. **No LLM is called**, so the card data never leaves this PC.
2. *20 Evidence Intake*, quarantine branch: the email is labelled `PCI/Quarantine` and removed from the inbox. An incident is logged, the assessor gets an alert, and the client is asked to redact and resend.
3. Look at what was stored:
   ```sql
   SELECT locations, finding_types, match_count, detected_at FROM chd_incidents ORDER BY id DESC LIMIT 1;
   ```
   It records **where** (`test_transactions.csv`) and **what kind** (`pan`), but never the number itself. The assessor alert and the client email don't contain it either.
4. In *Executions*, the router's run has no data, so n8n hasn't kept a copy of the card numbers.

Optional variant: `samples/chargeback_notes.docx`. Its card number is split across Word formatting runs, and it has a labelled CVV. Both are caught, because the Office reader joins the runs before scanning. The n8n harness checks this case, and a card number in the email body, on every run, so you don't need to send them for the demo.

## 4. A file that can't be checked

**Send** `samples/firewall_rules_screenshot.png` (optional variant: `samples/scanned_policy_page.pdf`, a PDF with no text layer). The scanner can't read either one (no OCR), so it can't say the file is free of card data. The design **fails closed**: the email is labelled `PCI/Needs-Review` and held for a person. The assessor is alerted and the client gets an acknowledgement. Nothing is sent to the LLM.

## 5. A client question, with assessor approval

**Send**, with no attachment: "What do you need from us for requirement 11.3.2?"

1. *10 Email Router*: no attachments, no card data, so the classifier (*Question or nothing?*) decides it's a `client_question` and starts workflow 30.
2. *30 Client Question* → open *Draft answer* → *Logs*. You'll see the agent call `PCI_DSS_knowledge__MCP__search_pci_standard` (project 1's MCP server, the PCI DSS v4.0.1 text) and possibly the remediation playbook and the client's evidence status. Then it writes a draft that cites requirement numbers. It's instructed to explain what the standard requires but not to judge compliance or design controls, because the assessor has to stay independent.
3. The run then **pauses** at *Ask assessor*. Its status in *Executions* is *Waiting*.
4. **Assessor mailbox**: an approval email with the draft, the sources the agent used, and two buttons. The buttons are `https://<NGROK_DOMAIN>/webhook-waiting/…` links to the paused run. That's why they work from a phone, away from this PC. On ngrok's free plan, the browser first shows a one-time "You are about to visit" page: click *Visit Site*.
5. Click **Send to client**. The ngrok inspector shows the click arriving, the run resumes, the client gets the answer in their thread, and the email is labelled `PCI/Processed`.
6. Send another question and click **Don't send** this time (or leave it for 24 hours). The draft is saved as a **Gmail draft** in the client's thread, so the assessor can edit it and send it by hand.

```sql
SELECT subject, decision, created_at, decided_at FROM client_questions ORDER BY id DESC LIMIT 3;
```

## 6. Things that are ignored on purpose

- **A second notification for the same email** (run `.\scripts\simulate_pubsub.ps1`, or wait for the 15-minute poll). Workflow 00 runs, but nothing happens: the message id is already claimed. A forwarded or resent email is a new message, so it's processed, as it should be.
- **Send from an address that isn't a client contact.** The email is labelled `PCI/Ignored`, with no LLM call and no reply.
- **Auto-replies, newsletters and mailing lists** (`Auto-Submitted`, `Precedence: bulk`, `List-Id`) are ignored the same way, so the system never gets into a reply loop with another robot.

## 7. Digest, reminders, renewal, errors

- **40 Daily Digest & Reminders**: in the editor, click the *Run digest now* trigger. The assessor gets one email per client with what was received, what's outstanding or overdue, what needs review, what's awaiting approval, and any quarantines or stuck emails. *Send reminders now* sends each client their outstanding list: the checklist rows still `outstanding`, with overdue ones flagged. Items in `needs_review` aren't chased, because the client did send something; they appear in the assessor's digest instead.
- **50 Gmail Setup & Watch Renewal** runs daily on its own. `SELECT * FROM gmail_watch;` shows the watch expiring about 7 days ahead.
- **90 Error Alert**: any failed run emails `ADMIN_EMAIL` with a link to the execution, never the email's content.

## Where everything is recorded

| Question | Where to look |
|---|---|
| Did Google push? Did the approval click arrive? | ngrok inspector, http://localhost:4040 |
| What did a workflow do? | n8n → Executions (workflow 10: status only, no data) |
| What happened to an email? | its `PCI/*` label in Gmail; `processed_messages` (category, outcome) |
| What's still outstanding for a client? | `evidence_requests` |
| Which files arrived, and how were they classified? | `evidence_files` |
| Card data incidents | `chd_incidents` (locations and kinds only) |
| Questions and the assessor's decisions | `client_questions` |
| Is Gmail push active? | `gmail_watch` |

## Talking points for a demo

- **Card data never reaches an LLM.** A deterministic scanner runs first, the router keeps no execution data, and incidents record where card data was found, never the number.
- **Fail closed.** A file that can't be read is held for a person instead of being treated as clean.
- **The LLM proposes, code decides.** Requirement ids are checked against the client's request list, low confidence goes to review, and client-facing receipts are built from database rows.
- **Missing evidence is a checklist, not an AI judgement.** Items start as outstanding and are ticked off only for requirement ids on the client's own list. Reminders and the digest read that table.
- **A person approves every answer to a client.** That keeps the assessor independent.
- **Least privilege.** The agent gets 2 read-only MCP tools with a read-scope token. Its client is fixed by the workflow, not by the LLM.
- **Only the webhooks are public.** ngrok exposes just the two webhook paths; the editor and API stay on localhost (the idea behind PCI DSS Requirement 1).
- **Every email is processed exactly once.** Push and poll can both fire, and the claim makes them safe together.
