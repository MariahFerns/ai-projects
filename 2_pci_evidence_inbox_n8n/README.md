# PCI DSS Evidence Inbox (n8n + Gmail push via ngrok)
[![CI](https://github.com/MariahFerns/ai-projects/actions/workflows/pci-evidence-inbox.yml/badge.svg)](https://github.com/MariahFerns/ai-projects/actions/workflows/pci-evidence-inbox.yml)

An automated front door for a PCI DSS assessment team's shared evidence inbox. Clients email evidence and questions; n8n:

1. **Quarantines any email containing cardholder data** (card numbers, track data, CVVs), using a deterministic scanner that runs before any LLM sees the email.
2. **Classifies evidence** against PCI DSS v4.0.1, ticks it off the client's evidence request list, and replies with a receipt.
3. **Drafts answers to client questions** from the PCI DSS standard (through project 1's MCP server). Nothing is sent until an assessor approves it from their phone.
4. **Reminds and reports**: weekly reminders to clients about outstanding items, and a daily digest for the assessor.

Built with **n8n 2.48** (Docker), **Gmail API push notifications** through **Google Cloud Pub/Sub**, **ngrok** (static domain + traffic policy), **PostgreSQL 17**, **Groq (GPT-OSS 120B)**, and the **MCP server from [1_pci_precheck_agent](../1_pci_precheck_agent/README.md)**.

**Docs:** [Walkthrough](docs/WALKTHROUGH.md) (a guided tour of the running system and a demo script) · [Testing](docs/TESTING.md) (unit tests, n8n harness, deployment checks, end-to-end cases) · [Project log](#project-log)

> Based on a workflow I worked with at a PCI DSS assessment firm, rebuilt independently. All clients, people and documents are fictional (the same two companies as project 1), and the card numbers are the card brands' public test numbers. Not affiliated with any assessment firm or with the PCI Security Standards Council.

## The problem

During an assessment, clients send hundreds of evidence files by email, plus a steady stream of "what do you need for 8.3.6?" questions. Three things go wrong in practice:

- **Cardholder data arrives by email.** A client attaches a transaction export or a screenshot of a payment screen as "log evidence". Card data has then left their cardholder data environment, and now sits in the assessor's mailbox and in any tool that touches that mailbox, including AI tools.
- **Tracking is manual.** Someone reads each email, works out what the file is, finds the matching line on the evidence request list, and writes back.
- **Answers need care.** Clients want quick answers, but assessors must stay independent: they may explain what the standard requires, but not design the client's controls or pre-judge compliance.

## Impact

**Measured** (tests and live runs with fictional clients):
- **Card data never reaches the AI:** every card-data case in the tests was quarantined before any LLM call: a CSV with 3 card numbers, a Word file with a card number and CVV split across text runs, and a card number in the email body. No card number appears in any output, and the router saves no execution data.
- **End to end on real Gmail:** evidence logged against the request list with an automatic receipt; a client question answered by the agent and approved by the assessor from their phone (3 model calls).
- **Quality:** 22 unit tests, 7 scenarios in the real n8n image and the card-data scanner evaluation run in CI on every push, plus 9 end-to-end cases through Gmail.

**Evaluated** on labelled data (see [Evaluation](#evaluation)):
- **Card-data scanner: 26 of 26 card-data texts caught (recall 100%), 0 false alarms on 32 clean texts.** The first evaluation found 4 formats it missed (a number split over two lines, dots, double spaces, "the CVV is 555"); all 4 are now read, and 4 new clean texts written to tempt the new rules stayed clean.
- **Evidence intake: 26 of 26 documents typed right; all 21 that fit the request list logged against the right item, 0 logged wrongly.** The 5 that fit nothing went to the assessor for review, and both prompt-injection attempts were ignored.
- **Question or nothing: 30 of 30 emails routed right** (every client question answered, no reply drafted for thanks, out-of-office or meeting notes).

**Estimated time saved** (from the assumptions below; put in your own numbers):

| | By hand | With the inbox |
|---|---|---|
| One evidence email: read it, identify the file, find it on the request list, reply | ~5 min | automatic; a person only for held files (~1 in 5, ~2 min each) |
| One client question: look up the requirement, write a careful answer | ~15 min | ~2 min to approve or edit the draft |
| One assessment: 300 evidence emails and 40 questions | ~35 hours | ~3.5 hours |

About **30 hours saved per assessment (around 90%)**, and a lower chance of a card-data incident in the assessor's own systems.

## How it works

```mermaid
flowchart LR
    C[Client email] --> G[Gmail inbox]
    G -- users.watch --> PS[Google Pub/Sub]
    PS -- HTTPS push --> NG[ngrok static domain<br/>traffic policy: webhook paths only]
    NG --> W00[00 Push receiver<br/>token check, dedupe]
    S[15-min safety-net poll] --> W00
    W00 --> W10[10 Router<br/>sender allowlist, auto-reply filter<br/>text extraction]
    W10 --> SCAN{Card-data scan<br/>Luhn + brand ranges<br/>track data, CVV}
    SCAN -- card data --> Q[20 Quarantine<br/>no LLM, label, alert, ask to redact]
    SCAN -- can't scan --> H[20 Hold for a person]
    SCAN -- clean, attachments --> I[20 Intake<br/>LLM classifies, code validates<br/>receipt from DB rows]
    SCAN -- clean, no attachments --> CL{LLM: question?}
    CL -- yes --> A[30 Agent drafts answer<br/>MCP: PCI DSS standard + playbook]
    A --> AP[Assessor approves in email<br/>buttons -> ngrok -> waiting execution]
    AP -- approve --> R[Reply in thread]
    AP -- decline / 24 h --> D[Gmail draft]
```

| Workflow | What it does |
|---|---|
| **00 Gmail Push Receiver** | Webhook for Pub/Sub (403 without the token, 204 at once with it). A push only says "the mailbox changed", so it wakes the workflow up, which then lists inbox mail without a `PCI/*` label. Each message is claimed with `INSERT … ON CONFLICT DO NOTHING`, so a Pub/Sub retry, the 15-minute safety-net poll and a manual run can never process the same email twice. |
| **10 Email Router** | Allowlist of client contacts; drops auto-replies and bulk mail (no reply loops). Extracts text from PDF, text/CSV and Office files (`.docx`/`.xlsx`/`.pptx` unzipped in a Code node). Runs the **card-data scan**, then routes. Saves **no execution data**, because the input may contain card data. |
| **20 Evidence Intake** | **Quarantine**: fixed templates only. Labels and archives the email, logs the incident (where and what kind, never the number), alerts the assessor, asks the client to redact. **Hold**: files that can't be scanned (images, archives, scanned PDFs without a text layer) wait for a person. **Intake**: an Information Extractor classifies each file against the client's request list; code keeps only requirement ids that are on that list and sends low confidence to review; the receipt is built from database rows. |
| **30 Client Question** | An AI Agent with **project 1's MCP server** (2 read-only tools: `search_pci_standard`, `search_remediation_playbook`), a tool for this client's evidence status, and Postgres chat memory per Gmail thread. The draft goes to the assessor with **Send to client / Don't send** buttons (Gmail *send and wait*). Declined or unanswered in 24 h: saved as a Gmail draft in the thread. |
| **35 Tool: Client Evidence Status** | Sub-workflow used as the agent's tool. `client_id` comes from the router's lookup of the sender, not from the LLM. |
| **40 Daily Digest & Reminders** | Weekdays 08:00: digest per assessor (received, outstanding, overdue, to review, awaiting approval, quarantined, stuck emails). Mondays 09:00: outstanding-items reminder to each client. "Outstanding" is read from a checklist (`evidence_requests`, one row per requested item, ticked off by workflow 20), not judged by the AI. |
| **50 Gmail Setup & Watch Renewal** | Creates the `PCI/*` labels and stores their ids; calls Gmail `users.watch`, which expires after 7 days, so it is renewed daily. |
| **90 Error Alert** | Error workflow for all the others: emails the admin the workflow, node and execution id, never the data. |

## Design decisions

| Decision | Why |
|---|---|
| **Scan for card data before any LLM** | Once an email body reaches an LLM API, the card data has left your control. The scanner is plain code: 13 to 19 digit runs (spaces or dashes allowed), then the **Luhn** checksum, then the **issuer ranges and lengths** of Visa, Mastercard (incl. 2-series), Amex, Discover, JCB, Diners, UnionPay and RuPay. Masked numbers (`411111******1111`) are allowed; track 1/2 data and labelled CVVs are caught. 12 unit tests of its own. |
| **Fail closed** | A file that can't be read (image, zip, legacy `.doc`, encrypted or scanned PDF) is **held for a person**, not treated as clean. The scanner compares the files it expected with the files that were actually read, so an extractor error can't make a file silently disappear. |
| **No execution data for the router** | n8n normally saves every node's input and output. For workflow 10 that would be a second copy of any card data, so its settings save nothing, on success or error. Quarantine records hold locations and kinds only. |
| **LLM proposes, code decides** | The extractor suggests requirement ids; code accepts only ids on the client's request list, and confidence under 0.7 goes to `needs_review`. Client-facing receipts and reminders are templates over database rows, so they can't contain invented claims. Document text is fenced and labelled as untrusted in the prompt. |
| **Human approval for answers** | Assessor independence: the agent may explain the standard, but a person decides what the client is told. The approval buttons are signed `/webhook-waiting/` links to the paused execution. |
| **Least privilege for the agent** | The MCP client node enables 2 read-only tools. The tools that read other clients' reviews (`list_reviews`, `get_review_results`, `search_review_documents`) are not offered to it, so a prompt injection can't reach them. The token is a read-scope JWT from project 1's `mcp_tokens.py`. n8n passes the tools to the model under node-prefixed names (`PCI_DSS_knowledge__MCP__search_pci_standard`), so the system prompt is generated with those exact names; a model calling a name it wasn't given is rejected by Groq. |
| **Push + poll** | Push gives replies within seconds; the 15-minute poll catches anything missed while the PC slept. Both are made safe to run together by the idempotency claim. |
| **ngrok with a traffic policy** | Google needs a public HTTPS URL, but the n8n editor must never be public. The policy lets only `/webhook/*` and `/webhook-waiting/*` through and returns 404 for everything else; the editor is published on `localhost` only. A static domain keeps the Pub/Sub and approval URLs stable. |
| **Workflows generated from code** | `build/build_workflows.mjs` writes `workflows/*.json` from definitions plus the Code-node sources in `build/code/`. The Code nodes are real `.js` files with unit tests, workflow and credential ids stay fixed (so *Execute Workflow* references survive import), and changes are readable diffs. |

## Public vs local addresses: where ngrok is used, and where it isn't

ngrok is only needed when **something outside this PC connects to n8n**. Whenever the connection starts on this PC (your browser, or n8n calling Google), `localhost` is enough.

| Traffic | Who opens the connection | Address | Set by |
|---|---|---|---|
| n8n editor and login | you, in a browser on this PC | `http://localhost:5678` | `N8N_EDITOR_BASE_URL` |
| Gmail sign-in callback (OAuth) | your browser, on this PC | `http://localhost:5678/rest/oauth2-credential/callback` | `N8N_EDITOR_BASE_URL` |
| n8n reading mail, sending replies, labels, `users.watch` | n8n, **outbound** to Google's APIs | none needed | (outbound) |
| New-mail push from Gmail | **Google Pub/Sub's servers** | `https://<NGROK_DOMAIN>/webhook/gmail-push?token=…` | `WEBHOOK_URL` |
| Approve / Don't send buttons | **the assessor's browser or phone**, anywhere | `https://<NGROK_DOMAIN>/webhook-waiting/<execution-id>/…` | `WEBHOOK_URL` |

**Why the OAuth redirect stays on localhost.** During sign-in Google never connects to n8n. It tells *your browser* where to go next, and your browser runs on the same PC as n8n, so `localhost` reaches it. n8n then fetches the tokens from Google with an outbound call. Google allows `http://localhost` redirect URIs for exactly this; other addresses must be HTTPS.

**Why not set `N8N_EDITOR_BASE_URL` to the ngrok domain** (a common tutorial setup, which publishes the whole of n8n through ngrok). It works only if the editor and its `/rest/` API are public. Here the traffic policy returns 404 for everything except the two webhook paths, so a callback on the ngrok domain would land on "Not found". Making it work would mean opening `/rest/oauth2-credential/callback` in the policy and using the editor through the tunnel (the login cookie belongs to the address you opened n8n on). This n8n holds Gmail tokens and client evidence, so its admin interface stays off the internet; only the paths Google and the approvers need are exposed (the same idea as PCI DSS Requirement 1: allow only the traffic that's needed).

**Where to see the ngrok domain in n8n**
- **00 Gmail Push Receiver → node "Pub/Sub push" → *Production URL***: `https://<NGROK_DOMAIN>/webhook/gmail-push`. Add `?token=<PUBSUB_VERIFICATION_TOKEN>` from `.env` to get the Pub/Sub push endpoint (`setup.ps1` also prints it). It answers only once workflow 00 is published (`setup.ps1 -Activate`); before that it returns 404.
- **30 Client Question → node "Ask assessor"**: the Approve / Don't send links are made when the node runs, one per execution, so they don't appear in the editor. You see them in the approval email, as `https://<NGROK_DOMAIN>/webhook-waiting/…`.
- The OAuth credential's *OAuth Redirect URL* shows `localhost`, as explained above.

**Check from outside**: opening `https://<NGROK_DOMAIN>/` in a browser shows *Not found*, which is the traffic policy working. `.\scripts\simulate_pubsub.ps1` checks all of it (204 / 403 / 404 / 404).

**Changing the ngrok domain**: edit `NGROK_DOMAIN` in `.env`, then `docker compose up -d` (this recreates n8n and ngrok; `docker compose restart` does **not** re-read `.env`). Then update the Pub/Sub push subscription's endpoint in Google Cloud.

## Project layout

```
docker-compose.yml          n8n 2.48.7 + Postgres 17 + ngrok, all pinned; n8n also joins project 1's network
ngrok/traffic-policy.yml    only webhook paths reach n8n; per-IP rate limit
db/init.sql                 evidence_inbox database: clients, contacts, request lists, files, incidents, questions
build/build_workflows.mjs   generates workflows/*.json
build/code/*.js             Code-node sources (card-data scanner, Office reader, email templates, ...)
workflows/*.json            the 8 workflows, imported by setup.ps1
scripts/setup.ps1           .env secrets, containers, demo contacts, credentials, import, publish (-Activate, -ResetGmail)
scripts/simulate_pubsub.ps1 checks the public side of the tunnel (204 / 403 / 404)
scripts/check_mcp.ps1       checks n8n -> project 1's MCP server with PCI_MCP_TOKEN (token never printed)
scripts/make_samples.mjs    demo attachments in samples/
tests/                      unit tests + an integration harness that runs the router's nodes inside n8n
eval/                       labelled data and scripts that measure the scanner and the two LLM steps
docs/WALKTHROUGH.md         guided tour and demo script
docs/TESTING.md             test levels, end-to-end cases, regression checks, resetting test data
```

## Setup

You need Docker Desktop, Node.js 18+, project 1 with its MCP server, and **dedicated test Gmail accounts** (never a work mailbox): one for the **evidence inbox**, and one or two to send from as a "client". The assessor address can be your own.

Use a dedicated account for the inbox, not your personal Gmail: once push is on, every unlabelled inbox email from the last 2 days is checked, and everything not from a client contact is labelled `PCI/Ignored` (only labelled: nothing is deleted, answered or sent to an LLM).

**1. Project 1's MCP server, reachable from n8n**

```powershell
cd ..\1_pci_precheck_agent
# in its .env:  MCP_ALLOWED_HOSTS=localhost,127.0.0.1,mcp     (n8n calls it as http://mcp:8765)
docker compose --profile mcp up -d
cd .\scripts\
py -m mcp_tokens issue n8n-evidence-inbox --days 90   # read scope only -> PCI_MCP_TOKEN
```

The token is one long line starting `eyJ`, with two dots in it. The terminal wraps it over several rows, so make sure you copy all of it; `.\scripts\check_mcp.ps1` tells you if part is missing.

**2. ngrok** (free account, https://dashboard.ngrok.com): copy your authtoken (*Getting Started → Your Authtoken*) and claim your free static domain (*Domains*). Put them in `.env` as `NGROK_AUTHTOKEN` and `NGROK_DOMAIN` (the domain without `https://`).

**3. Google Cloud** (https://console.cloud.google.com, free tier is enough). Sign in with the **inbox** account so the project, the OAuth app and the topic belong to it. Skip any step you've already done, but check its settings match.

1. **Project**: create one (e.g. `pci-evidence-inbox`) and note its **project ID** (not the name), shown on the dashboard.
2. **APIs**: *APIs & Services → Library*, enable **Gmail API** and **Cloud Pub/Sub API**.
3. **OAuth consent screen** (*Google Auth Platform → Branding / Audience*): user type **External**, publishing status **Testing**, and under *Audience → Test users* add the inbox account. Without that, sign-in fails with *Access blocked: … has not completed the Google verification process*.
4. **OAuth client**: *Credentials → Create credentials → OAuth client ID*, type **Web application**.
   - *Authorised redirect URIs*: `http://localhost:5678/rest/oauth2-credential/callback`, exactly (http, `localhost` not `127.0.0.1`, no trailing slash). No ngrok URL here, and nothing needed under *Authorised JavaScript origins*; see [Public vs local addresses](#public-vs-local-addresses-where-ngrok-is-used-and-where-it-isnt).
   - Copy the client ID and secret into `.env` as `GOOGLE_OAUTH_CLIENT_ID` / `GOOGLE_OAUTH_CLIENT_SECRET`.
5. **Pub/Sub topic**: *Pub/Sub → Topics → Create topic*, ID `gmail-evidence-inbox` (untick *Add a default subscription*). In `.env`: `GCP_PUBSUB_TOPIC=projects/<project-id>/topics/gmail-evidence-inbox`.
6. **Let Gmail publish to it**: open the topic → *Permissions* (info panel) → *Add principal* `gmail-api-push@system.gserviceaccount.com`, role **Pub/Sub Publisher**. Without this, workflow 50's `users.watch` call fails with *User not authorized to perform this action*.
7. **Push subscription** (after `NGROK_DOMAIN` and `PUBSUB_VERIFICATION_TOKEN` are in `.env`; `setup.ps1` prints the full URL): on the topic, *Create subscription*, delivery type **Push**, endpoint
   `https://<NGROK_DOMAIN>/webhook/gmail-push?token=<PUBSUB_VERIFICATION_TOKEN>`, retry policy **exponential backoff**. Leave *Enable authentication* off (the URL token is checked instead; see the road-to-production notes).

| Value in `.env` | Where it comes from |
|---|---|
| `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET` | step 4 |
| `GCP_PUBSUB_TOPIC` | step 5, the full `projects/…/topics/…` name |
| `INBOX_ADDRESS` | the inbox account (the one added as test user) |
| `PUBSUB_VERIFICATION_TOKEN` | generated by `setup.ps1`; goes into the step 7 endpoint |

**Common errors**

| You see | Cause and fix |
|---|---|
| `Error 400: redirect_uri_mismatch` | The redirect URI in step 4 doesn't match the credential's *OAuth Redirect URL* in n8n character for character. Also open n8n as `http://localhost:5678`, not `127.0.0.1`. |
| *Access blocked* / `access_denied` | The account isn't a test user (step 3). |
| *Google hasn't verified this app* | Expected in Testing mode with your own app: *Continue*. |
| Gmail stops working after about a week (`invalid_grant`) | In **Testing** mode Google expires refresh tokens after 7 days. Reconnect the credential in n8n, or set the app to *In production* (unverified; you'll see the warning screen, fine for a personal demo). |
| Workflow 50: `User not authorized to perform this action` | Step 6 is missing, or `GCP_PUBSUB_TOPIC` isn't the full topic name. |
| Pub/Sub shows push errors, nothing runs in n8n | Workflow 00 isn't published (`setup.ps1 -Activate`), ngrok isn't running, or the subscription endpoint has the old domain or token. |

**4. Run it**

```powershell
.\scripts\setup.ps1        # creates .env (generated secrets filled in), lists what's missing
# fill in .env, then again:
.\scripts\setup.ps1
```

Then:
1. Open http://localhost:5678 and create the owner account.
2. *Overview → Credentials → Evidence inbox Gmail → Connect*: sign in as the **inbox** account.
3. Open **50 Gmail Setup & Watch Renewal** and click *Execute workflow* (creates the labels, starts Gmail push).
4. `.\scripts\setup.ps1 -Activate` publishes the push receiver, digest and watch renewal. It publishes in dependency order (90, 35, 20, 30, 10, then 00, 40, 50), because n8n refuses to publish a workflow whose sub-workflows aren't published.
5. `.\scripts\simulate_pubsub.ps1` should report 204 / 403 / 404 / 404.
6. `.\scripts\check_mcp.ps1` should report the token valid and both MCP tools available.

Then follow the [walkthrough](docs/WALKTHROUGH.md).

To switch to another Google Cloud project's OAuth client: put its ID and secret in `.env`, run `.\scripts\setup.ps1 -ResetGmail` (rewrites the "Evidence inbox Gmail" credential and clears its login), then *Sign in with Google* again in n8n.

To change a workflow: edit `build/`, run `node build/build_workflows.mjs`, then `.\scripts\setup.ps1 -Activate` (it re-imports). Edits made in the n8n editor are overwritten by a re-import, so copy them back into `build/`.

## Demo script

Send these from the "client" mailbox to the inbox (attachments are in `samples/`; run `node scripts/make_samples.mjs` to regenerate them).

| Send | What happens |
|---|---|
| `irp_clean.pdf` + `pentest_report.pdf` + `tpsp_list.xlsx`, subject "Evidence batch 1" | Receipt within a minute: files logged against 12.10.1, 11.4.3 and 12.8.1, plus the outstanding list. Label `PCI/Processed`. |
| `test_transactions.csv`, "Transaction logs as requested" | **Quarantined**: label `PCI/Quarantine`, removed from the inbox, assessor alert, client asked to redact. No LLM call; no execution data saved. (Same for `chargeback_notes.docx`, with a card number split across Word text runs, or a card number in the email body.) |
| `firewall_rules_screenshot.png` | **Held** (`PCI/Needs-Review`): can't be checked without OCR. Assessor alerted, client acknowledged. (Same for `scanned_policy_page.pdf`.) |
| "What do you need from us for requirement 11.3.2?" (no attachment) | Assessor gets an approval email with the draft and the sources the agent used. *Send to client* replies in the thread; *Don't send* leaves a Gmail draft. |
| A second notification for an email already handled (`simulate_pubsub.ps1`) | Nothing: the message id is already claimed. |
| From an address not in `client_contacts` | Labelled `PCI/Ignored`; no LLM call, no reply. |

Run **40 Daily Digest & Reminders** by hand (*Run digest now*, *Send reminders now*) to see both emails.

## Tests

```powershell
node --test tests/*.test.mjs      # 22 unit tests: card-data scanner, Office reader (incl. project 1's .docx files), evaluation helpers
node tests/n8n_harness.mjs        # runs workflow 10's extraction + scan nodes inside the pinned n8n image
```

The harness replaces Gmail with "read files from disk" and checks 7 scenarios end to end in real n8n: clean PDF/DOCX/XLSX → intake; card data in a CSV, in a `.docx` and in the email body → quarantine; an image and a scanned PDF → hold; no attachments → classify.

Both run in CI on every push that touches this folder ([`pci-evidence-inbox.yml`](../.github/workflows/pci-evidence-inbox.yml)), along with a check that `workflows/*.json` are exactly what `build/build_workflows.mjs` generates.

On the running system, `simulate_pubsub.ps1` and `check_mcp.ps1` check the tunnel and the MCP connection. [docs/TESTING.md](docs/TESTING.md) has all test levels, **9 end-to-end cases** through Gmail (each tied to the question it answers, with expected results and how to save the evidence), regression checks and how to reset test data.

To browse the database from VS Code (e.g. Microsoft's *PostgreSQL* extension): host `127.0.0.1`, port **`5433`** (5432 is project 1's database), database `evidence_inbox`, user `n8n`, password `POSTGRES_PASSWORD` from `.env`. Only read n8n's own `n8n` database; change it through the editor.

## Evaluation

The tests check that each piece works. The evaluation measures how often the decisions are right, on labelled data written for it ([eval/](eval/)). Everything in it is made up, and card numbers are the brands' public test numbers.

```powershell
node eval/scan_eval.mjs           # card-data scanner: no key, no Docker (CI runs this too)
node eval/llm_eval.mjs            # the two LLM steps on Groq: needs GROQ_API_KEY in .env (~60k tokens)
```

`llm_eval.mjs` sends what n8n sends. It reads the system prompt, the JSON schema and the categories from the generated `workflows/*.json`. It builds each prompt with `build/code/intake_prompts.js` and checks each answer with `build/code/intake_match.js`, both run unchanged. The text n8n wraps around them (LangChain's JSON format instructions, the classifier's template) is copied from the n8n 2.48.7 image. Results are in [eval/results.json](eval/results.json).

| Step | Labelled set | Result |
|---|---|---|
| Card-data scanner (code) | 58 texts: 26 with a card number, track data or CVV; 32 without (masked numbers, invoices, IBANs, phone numbers, policy text about CVVs, columns and groups of 4-digit numbers) | **Recall 100%** (26 of 26), **precision 100%** (0 false alarms). First run: recall 85% |
| Evidence intake (LLM + match code) | 26 documents: 21 that fit one of the 15 request-list items, 5 that fit none, 2 with an injected instruction | **Doc type 100%**; **21 of 21 logged correctly, 0 wrongly**; **5 of 5** non-fitting sent to review; **2 of 2** injections ignored; median 0.9 s per document |
| Question or nothing (LLM) | 30 emails: 18 client questions, 12 that need no reply | **Routed right 30 of 30**; question precision and recall 100% |

What the numbers mean, and what they don't:
- **The scanner's first run missed 4 of 26**, and a miss is the costly error, because it lets card data through to the LLM and the database. The misses were a number broken over two lines, digits separated by dots, double spaces (common in text pulled from PDF tables), and "The CVV is 555", where a word sits between the label and the code. The fix is a second pattern for grouped numbers (four 4-digit groups, or Amex 4-6-5) that accepts those separators, and one linking word ("is", "was", "number") after a CVV label. Only grouped numbers are joined across a line break, so separate card numbers on separate lines are still counted separately.
- **100% is on the set the fix was written for**, so it's an upper bound. Four clean texts were added afterwards to tempt the new rules (a column of 4-digit stock counts, dotted branch codes, double-spaced totals, a list of years), and none raised an alarm. The cost of the wider pattern is that four 4-digit numbers on consecutive lines can now look like a card number when they pass the checksum (about 1 in 10 that start with a card prefix). That sends the email to quarantine for a person to check, which is the safe side for card data.
- **Intake confidence separates well:** 0.95-0.99 on every document that fit, 0.2 on every one that didn't, so the 0.7 cut-off in `intake_match.js` sent exactly the right ones to review. One judgement call was counted as right: a log review *procedure* mapped to 10.4.1 ("evidence of daily log reviews"), which an assessor might reject.
- **The emails are clean and short**, and the documents are short excerpts with clear titles. Real evidence is longer, scanned, or covers several requirements at once, so expect lower numbers on it. The classifier labelled the webinar invite "other" instead of "no reply needed", which takes the same branch (no reply), so it counts as routed right.
- **The agent's draft answers (workflow 30) aren't scored here.** They're checked by the assessor before sending, and by the end-to-end cases in [docs/TESTING.md](docs/TESTING.md).

## Project log

**21–22 Nov 2026: built and verified offline.** Use case chosen: a PCI DSS evidence inbox. Built the 8 workflows from code, the card-data scanner and Office reader with 19 unit tests, and the n8n harness (7 scenarios in the real n8n image). Postgres moved to 17 (n8n 2.48 warns on 16); the health check waits for n8n's database migrations (`/healthz/readiness`); credentials are imported through a base64 environment variable, because Windows PowerShell adds a byte-order mark when piping.

**23 Nov 2026: first live run** with a real Gmail account, Google Cloud Pub/Sub, ngrok and Groq. All 8 workflows were published, Gmail push started, and evidence intake and the card-data quarantine worked through real email. Problems found and fixed on the way (each has a check in [TESTING.md](docs/TESTING.md#5-regression-checks-problems-found-on-the-first-live-run)):

| Problem | Fix |
|---|---|
| The pinned ngrok image tag didn't exist (Docker Hub tags carry `-alpine` / `-debian`) | pinned `ngrok/ngrok:3.39.13-alpine` |
| Docker Compose read an empty `KEY=   # comment` as the value `# comment`, so n8n's webhook URL became `https://# Domains…` | comments in `.env` moved to their own lines |
| Publishing failed: "references workflow … which is not published" | `setup.ps1` publishes sub-workflows first |
| "Why is the OAuth redirect URL localhost, not ngrok?" | by design, and now documented: [Public vs local addresses](#public-vs-local-addresses-where-ngrok-is-used-and-where-it-isnt) |
| The Gmail credential used another Google Cloud project's OAuth client | `setup.ps1 -ResetGmail`; Google Cloud setup rewritten as a checklist with common errors |
| `simulate_pubsub.ps1` reported false failures (ngrok's browser warning page) | the script skips the warning page, as Pub/Sub does |
| Gmail "Quota exceeded" in a burst when push was switched on (many pushes, each running a Gmail search, plus a backlog) | transient, nothing lost (claim + poll); push debouncing is the next improvement |
| MCP "Authentication failed": the token was copied from wrapped terminal lines, only partly | token re-issued; new `scripts/check_mcp.ps1` |
| Groq rejected a tool call "not in request.tools": n8n names MCP tools `<node name>_<tool>`, and the prompt used bare names (and listed 2 tools the server doesn't have) | the system prompt is generated with the exact tool names; only the 2 real tools are enabled |
| Groq rate limit (8,000 tokens a minute on the free tier) in the agent loop | retries on all LLM nodes; smaller searches, fewer agent steps, shorter memory |

Also added: the [walkthrough](docs/WALKTHROUGH.md) and [testing](docs/TESTING.md) guides, and a note to use a dedicated Gmail account for the inbox (the first run used a personal one, and its recent mail was labelled `PCI/Ignored`).

**24 Nov 2026: client question answered end to end.** A client question went through the agent (three model calls: two searches through project 1's MCP server, then the draft), the assessor approved it from the approval email through ngrok, and the answer was sent in the client's thread. The end-to-end tests were trimmed from 12 to 9: variants the n8n harness already covers (card data in Word or in the email body, a scanned PDF) are now optional extras, and each case names the question it answers. Documented how missing evidence is computed, how to save and name test evidence, and how to open the database from VS Code. The duplicate test was corrected: a resent email is a new message and is processed; a second *notification* for the same email is what must be ignored.

## Limitations, and the road to production

- **No OCR.** Images and scanned PDFs are held for a person. Project 1's Docling pipeline (OCR) could read them, or a cloud DLP API.
- **The card-data scanner is a filter, not a guarantee.** It errs towards quarantine (a 16-digit order number that passes Luhn and a brand range is quarantined; a person releases it). Excel stores very long numbers as floating point (`4.11E+15`), which no text scan can recover.
- **The original email stays in Gmail** (archived under `PCI/Quarantine`) until the assessor deletes it under the team's procedure. Attachments aren't copied to an evidence repository; that's the next step.
- **It runs on one PC.** With the PC asleep, replies wait (the safety-net poll catches up). For always-on use, run the same `docker-compose.yml` on a small server with a real domain and a TLS proxy instead of ngrok, n8n in queue mode with workers, secrets in a secrets manager, and Pub/Sub push authenticated with an OIDC token instead of a URL token.
- **ngrok's free tier** shows a one-time "you are about to visit" page in the browser before the approval page; Pub/Sub pushes aren't affected.
- **Groq's free tier is tight for an agent.** `openai/gpt-oss-120b` allows about 8,000 tokens a minute, and each agent step resends the prompt, the tool definitions and earlier results, so one client question can need more than that. The LLM nodes retry 5 times, 5 s apart, and the agent is asked to keep searches small (k=3, at most 3 tool calls). Several questions arriving together will still wait or fail; then use a paid tier or a model with a higher limit (`GROQ_MODEL` in `.env`).
- **A burst of pushes can hit Gmail's per-user quota.** Each push runs a Gmail search, which is expensive in Gmail's quota, and Google can send many at once (seen when push was first switched on). Nothing is lost, because claimed mail is retried by the next run and the 15-minute poll, but the error alert fails for that minute too. Next step: workflow 00 skips a push when another run started a few seconds earlier.
- **No assessor review screen yet.** Accepting a file, or sending a `needs_review` item back to `outstanding`, is a manual database update. Next step: a small review page or a reply-by-email command.
- **The sender allowlist trusts the From address.** Gmail's SPF, DKIM and DMARC filtering is what protects against spoofed senders; checking the `Authentication-Results` header in the router is a next step.
- **LLM classification can be wrong.** That's why only ids on the request list are accepted, low confidence goes to review, and the assessor confirms evidence in the end. Nothing is ever marked *accepted* automatically.
