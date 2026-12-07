# AI projects

Agentic AI projects. Every project uses synthetic data only.

| Project | What it does |
|---|---|
| [PCI DSS pre-check agent](1_pci_precheck_agent/) [![CI](https://github.com/MariahFerns/ai-projects/actions/workflows/pci-precheck-agent.yml/badge.svg)](https://github.com/MariahFerns/ai-projects/actions/workflows/pci-precheck-agent.yml) | Reads evidence documents (policies, pentest reports, firewall screenshots) and checks them against PCI DSS requirements before an assessor looks at them. LangGraph agent with hybrid RAG (pgvector + BM25), quote checking, guardrails, an MCP server, a review queue and a release gate. |
| [PCI DSS evidence inbox](2_pci_evidence_inbox_n8n/) [![CI](https://github.com/MariahFerns/ai-projects/actions/workflows/pci-evidence-inbox.yml/badge.svg)](https://github.com/MariahFerns/ai-projects/actions/workflows/pci-evidence-inbox.yml) | An n8n front door for an assessment team's shared evidence inbox. Quarantines emails that contain card data before any LLM sees them, logs evidence against the client's request list and sends a receipt, and drafts answers to client questions through the pre-check agent's MCP server, which an assessor approves before anything is sent. Gmail push through Pub/Sub and ngrok, PostgreSQL, Groq. |
| [QA agent pipeline](3_dev_qa_automation_lgph/) [![CI](https://github.com/MariahFerns/ai-projects/actions/workflows/qa-agent-pipeline.yml/badge.svg)](https://github.com/MariahFerns/ai-projects/actions/workflows/qa-agent-pipeline.yml) | Four LangGraph agents take a JIRA feature from analysis to a test report: spike analysis, test cases, pytest + Playwright scripts, then a run (local or Jenkins) with each failure classified. A person approves, edits or rejects each stage. RAG over wiki/Confluence, the dev code and the automation repo (Chroma), Groq, Streamlit. |
| [AI testing agent](4_testing_automation_lgph/) [![CI](https://github.com/MariahFerns/ai-projects/actions/workflows/testing-agent.yml/badge.svg)](https://github.com/MariahFerns/ai-projects/actions/workflows/testing-agent.yml) | Give it a website URL: it opens the page in headless Chromium, writes functional, negative and edge test cases and a Playwright test script with Gemini, and saves an HTML and PDF report. LangGraph, Playwright, Streamlit. |
| [Payment fraud monitoring](5_fraud_monitoring_lgph/) [![CI](https://github.com/MariahFerns/ai-projects/actions/workflows/fraud-monitoring.yml/badge.svg)](https://github.com/MariahFerns/ai-projects/actions/workflows/fraud-monitoring.yml) | A Streamlit dashboard that streams payment transactions through a LangGraph flow: each gets a rule-based fraud score and a LOW / MEDIUM / HIGH risk, high-risk ones are flagged for a person, and an LLM (Groq) explains any transaction on request. Three versions: random samples, then CSV or web-table input with RAG over similar transactions (Chroma), then LangSmith tracing. |

Each project has its own README with setup steps.

## Licence

[MIT](LICENSE). The PCI DSS standard itself is not included anywhere in this repo.
