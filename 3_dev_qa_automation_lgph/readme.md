# QA Agent Pipeline
[![CI](https://github.com/MariahFerns/ai-projects/actions/workflows/qa-agent-pipeline.yml/badge.svg)](https://github.com/MariahFerns/ai-projects/actions/workflows/qa-agent-pipeline.yml)

Four agents, with a human approval step after each one:

```
JIRA ticket ─► 1 Spike analysis ─HIL─► 2 Test cases ─HIL─► 3 Automation scripts ─HIL─► 4 Execute + report ─HIL─► done
               RAG: wiki/Confluence,     RAG: dev code,       RAG: automation repo        local pytest or Jenkins
                    dev code                  architecture docs    (framework conventions)
```

- **LLM:** Groq (`GROQ_MODEL`, default `openai/gpt-oss-120b`)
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
- **Quality:** 22 tests (graph routing, chunking, path safety, JUnit and Jenkins parsing, the evaluation's checks) run in CI on every push.

**Evaluated** on 4 stories for a small test web shop (19 acceptance criteria; see [Evaluation](#evaluation)):
- **Spike and test cases are strong:** every spike listed all its acceptance criteria, and the 59 test cases covered **19 of 19 criteria**, judged by a model from a different family. Every story got negative and edge cases.
- **The scripts stage failed in the evaluation, and is now fixed:** `openai/gpt-oss-120b` returned invalid JSON for the script bundle in **12 of 12 attempts**. With Groq's strict JSON-schema mode it produced a page object and 15 tests in 9 seconds, which pytest collects. The full re-run (tests against the shop and each planted bug) is still to do.

**Estimated time saved per feature** (from the assumptions below; put in your own numbers):

| Stage | By hand | With the pipeline (review and edit) |
|---|---|---|
| Spike analysis | ~2 h | ~20 min |
| Test case design | ~3 h | ~30 min |
| Automation scripts | ~6 h | ~1.5 h |
| Run and report | ~1 h | ~10 min |
| **Total** | **~12 h** | **~2.5 h** |

About **9 hours saved per feature (around 80%)**. A team that tests 8 features a sprint would get back about 75 hours. This assumes a working scripts stage. Until it's fixed (see the evaluation), the saving is in the spike and test cases: about 4 hours a feature.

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

## Evaluation

The tests check the plumbing with fake agents. The evaluation runs the real agents (Groq, `openai/gpt-oss-120b`) on four stories for **Kirana Mart**, a small test web shop in [eval/fixture/](eval/fixture/). The shop has four pages (checkout coupons, sign-in lockout, delivery fees, order cancellation), architecture notes, wiki pages, and an automation repo with a `conftest.py`, settings and a page object. These are indexed into a throwaway Chroma folder, so the agents get real RAG context. Each story runs spike → test cases → scripts with no human gate, so the numbers are for **first drafts**.

```powershell
.venv\Scripts\python eval\run_eval.py --automation-python <a Python with pytest-playwright>
.venv\Scripts\python eval\run_eval.py --rescore     # re-check saved drafts, no LLM calls
```

How each draft is checked:
- **Spike:** does it list every acceptance criterion (AC-1 ... AC-n)?
- **Test cases:** traceability to each criterion; at least one negative and one edge case. A judge from another model family (`qwen/qwen3.8-27b`) decides whether some case *really* tests each criterion, meaning its steps and expected result check the stated outcome, not only its traceability field.
- **Scripts:** compiled and collected by pytest (the pipeline's own check), then **run against the shop**, and run again on a copy with **one planted bug** (a second coupon stacks instead of replacing; a successful sign-in doesn't reset the lockout count; free shipping starts above ₹999 instead of at ₹999; shipped orders can be cancelled). A good suite passes on the real shop and fails on the buggy one. The bugs live in `eval/fixture/mutants/`, outside anything the agents read.
- **The fixture is checked first:** 19 hand-written reference tests pass on the shop, and each planted bug fails at least one of them. The run stops if not.

Results ([eval/results.json](eval/results.json)):

| Stage | Result |
|---|---|
| Spike lists every acceptance criterion | 4 of 4 stories |
| Test cases | 59 for 4 stories (12-16 each); every story has negative and edge cases |
| Criteria traced by the test cases | 19 of 19 |
| Criteria really covered (independent judge) | 19 of 19 |
| Script bundle produced | **0 of 4**: invalid JSON from the model in 12 of 12 attempts (3 per story) |
| Generated tests passing on the shop / planted bugs caught | not measured yet: no scripts |
| Time per story | about 3.5 min (spike ~30 s, test cases ~40 s, scripts ~2.5 min until they failed) |

What the scripts failure means. The automation agent asks for the whole bundle (page objects and test files, often 10-15 tests) as one structured-output tool call. With `gpt-oss-120b` on Groq the JSON broke every time, for example a string missing its opening quote. Groq rejects that as `tool_use_failed`, and in the app the stage errors out. The test-case stage uses the same mechanism and passed every time, so long code inside JSON looks like the trigger. The default model changed because `llama-3.3-70b-versatile`, the old default, is no longer on Groq.

The fix (22 Dec), one step at a time on DEMO-1's saved test cases:
1. **Groq's `json_schema` mode** (`STRUCTURED_METHOD`, now the default for test cases and scripts). The JSON is the model's answer instead of tool-call arguments. The model answered, but wrapped its files in the schema's own shape (`{"properties": {"files": ...}}`).
2. **`strict=True`**, so Groq enforces the exact shape. The answer was then cut off at the completion-token limit: gpt-oss spends completion tokens on hidden reasoning before it writes the files.
3. **Low reasoning effort for structured calls** (`STRUCTURED_REASONING=low`). The bundle came back in 9 seconds: a checkout page object and 15 tests, which compile and are collected by pytest.

On the way it showed a second bug that the JSON failure had hidden: saving the scripts failed on a fresh output folder, because `save_output` didn't create the `scripts/` sub-folder. Fixed and tested.

**Not measured yet:** pass rates on the shop and the planted bugs. That needs a full run (about 3.5 minutes and much of a day's free Groq quota per story).

## Layout
```
config.py  state.py  llm.py  graph.py  app.py
prompts/     spike.md testcases.md automation.md report.md
ingestion/   chunker, code_loader, confluence_loader, wiki_loader, docs_loader, index (CLI)
rag/         retriever (Chroma)
tools/       jira_client, git_client, runner (validate / local / Jenkins)
agents/      spike_agent, testcase_agent, automation_agent, execution_agent
eval/        run_eval (the agents on 4 stories), metrics, fixture/ (test shop, docs, automation repo, stories, planted bugs)
```
