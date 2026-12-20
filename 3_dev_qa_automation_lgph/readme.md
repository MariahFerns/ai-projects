# QA Agent Pipeline
[![CI](https://github.com/MariahFerns/ai-projects/actions/workflows/qa-agent-pipeline.yml/badge.svg)](https://github.com/MariahFerns/ai-projects/actions/workflows/qa-agent-pipeline.yml)

Four agents, with a human approval step after each one:

```
JIRA ticket ─► 1 Spike analysis ─HIL─► 2 Test cases ─HIL─► 3 Automation scripts ─HIL─► 4 Execute + report ─HIL─► done
               RAG: wiki/Confluence,     RAG: dev code,       RAG: automation repo        local pytest or Jenkins
                    dev code                  architecture docs    (framework conventions)
```

- **LLM:** Groq (`GROQ_MODEL`, default `llama-3.3-70b-versatile`)
- **Orchestration:** LangGraph. Each review step is an `interrupt()`, and the state is checkpointed in SQLite, so a run can wait for review for days. One run per JIRA key.
- **RAG:** local Chroma with sentence-transformers embeddings, in 4 collections: `wiki`, `dev_code`, `architecture`, `automation_repo`
- **HIL UI:** Streamlit. At each stage you can **approve**, **edit then approve**, or **reject with feedback**. A rejection reruns the same agent with your feedback, up to `MAX_RETRIES` times.


**The four agents (agents/):**

- **Spike analysis:** pulls the feature from JIRA and looks up the wiki/Confluence background and the dev code. It writes acceptance criteria, impacted modules, risks and open questions.
- **Test cases:** uses the approved spike plus the dev code and the architecture docs. You review the cases as an editable table.
- **Automation scripts:** pulls conventions from your automation repo (conftest, fixtures, page objects, similar tests) and writes pytest + Playwright files. They go on branch qa-agent/<KEY> and are checked with py_compile and pytest --collect-only before you see them.
- **Execute and report:** commits the scripts, runs them locally or on Jenkins, reads the JUnit results and writes a report. Each failure is classified as a product defect, script issue or environment problem. It can optionally post the report back to JIRA.

**Things you should know:**

- **Your spike prompts:** paste your existing spike-analysis prompts into prompts/spike.md.
- **GitHub Copilot can't run the tests.** Copilot has no API for running tests, so Agent 4 runs them through pytest or Jenkins. You can still use Copilot in the IDE to fix the generated scripts while they wait for review at stage 3.
- **Groq free-tier limits:** the free tier has low tokens-per-minute limits. Each retrieved chunk is capped at 1500 characters and the top 5 are used (RAG_CHUNK_CHARS, RAG_TOP_K) to stay under them.
- **Local test runs need Playwright:** set AUTOMATION_PYTHON to your automation repo's own Python environment, with Playwright and its browsers installed.
- **Jenkins:** the job must take a branch parameter and publish JUnit results.

## Impact

**What it does in numbers:**
- **4 stages, 4 review gates:** a person approves, edits or rejects each stage; a rejection reruns that agent with the feedback, up to 3 times.
- **Broken scripts never reach the reviewer:** every generated file is compiled and collected by pytest before stage 3 is shown.
- **One run, 6 outputs:** spike, test cases (JSON and Markdown), scripts on a branch, JUnit results, and an HTML/Markdown report with each failure classified.
- **Quality:** 14 tests (graph routing, chunking, path safety, JUnit and Jenkins parsing) run in CI on every push.

**Estimated time saved per feature** (from the assumptions below; put in your own numbers):

| Stage | By hand | With the pipeline (review and edit) |
|---|---|---|
| Spike analysis | ~2 h | ~20 min |
| Test case design | ~3 h | ~30 min |
| Automation scripts | ~6 h | ~1.5 h |
| Run and report | ~1 h | ~10 min |
| **Total** | **~12 h** | **~2.5 h** |

About **9 hours saved per feature (around 80%)**. A team that tests 8 features a sprint would get back about 75 hours.

## Setup

```powershell
cd 3_dev_qa_automation_lgph
py -3.12 -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy .env.example .env      # then fill in GROQ_API_KEY and whatever sources you have
```

Paste your team's existing spike-analysis prompts into [prompts/spike.md](prompts/spike.md). Keep the `{{placeholders}}`.

## 1. Index the knowledge sources

| Collection | Source | Config |
|---|---|---|
| `wiki` | Confluence spaces + MediaWiki pages | `CONFLUENCE_*`, `WIKI_*` |
| `dev_code` | development repo checkout | `DEV_CODE_PATH` |
| `architecture` | architecture docs (PDF/Word/PPT/MD, via Docling) | `ARCHITECTURE_DOCS_PATH` |
| `automation_repo` | pytest + Playwright framework repo | `AUTOMATION_REPO_PATH` / `AUTOMATION_REPO_URL` |

```powershell
.venv\Scripts\python -m ingestion.index --all           # or --wiki --dev-code --architecture --automation, add --reset to rebuild
```

## 2. Run

```powershell
.venv\Scripts\streamlit run app.py
```

Enter a JIRA key and click **Start / Resume**. If JIRA isn't configured, use `DEMO-1` (reads [samples/DEMO-1.json](samples/DEMO-1.json)), or paste the feature details into the sidebar.

| Stage | What you review | On approve |
|---|---|---|
| 1 Spike | Markdown analysis: ACs, impacted modules, risks, open questions | goes to test-case design |
| 2 Test cases | editable table (add, delete or edit rows) | goes to automation |
| 3 Scripts | generated files, already written to branch `qa-agent/<KEY>` and checked with `py_compile` + `pytest --collect-only` | commits (and pushes if enabled), then runs the tests |
| 4 Report | pass/fail metrics, per-test results, LLM failure analysis | optionally posts the report as a JIRA comment |

To execute the tests again at stage 4, reject with feedback that contains "re-run".

Outputs are saved in `outputs/<KEY>/`: `spike.md`, `testcases.json/.md`, `scripts/`, `junit.xml`, `report.html`, `report.md`.

### Execution modes
- **local:** runs `pytest` inside the automation repo using `AUTOMATION_PYTHON`. Point this at the repo's own venv, which must have Playwright and its browsers installed.
- **jenkins:** pushes the branch, then triggers `JENKINS_JOB` with `JENKINS_BRANCH_PARAM=<branch>`, polls until the build finishes, and reads the Jenkins test report. The job has to publish JUnit results.

GitHub Copilot has no API for running tests, so execution goes through pytest or Jenkins. During the stage-3 review, the generated files are already on the branch, so you can fix them in your IDE with Copilot before you approve.

## Tests

```powershell
.venv\Scripts\python -m pytest -q tests
```
These tests cover the graph routing (approve, edit, reject, retry limit) using fake agents, plus chunking, path safety, and JUnit/Jenkins parsing. They don't need any API keys. CI runs them on every push that touches this folder ([`qa-agent-pipeline.yml`](../.github/workflows/qa-agent-pipeline.yml)), after a lint that fails only on real errors (syntax errors, undefined names, unused imports).

## Layout
```
config.py  state.py  llm.py  graph.py  app.py
prompts/     spike.md testcases.md automation.md report.md
ingestion/   chunker, code_loader, confluence_loader, wiki_loader, docs_loader, index (CLI)
rag/         retriever (Chroma)
tools/       jira_client, git_client, runner (validate / local / Jenkins)
agents/      spike_agent, testcase_agent, automation_agent, execution_agent
```
