# AI projects

Agentic AI projects. Every project uses synthetic data only.

| Project | What it does |
|---|---|
| [PCI DSS pre-check agent](1_pci_precheck_agent/) [![CI](https://github.com/MariahFerns/ai-projects/actions/workflows/pci-precheck-agent.yml/badge.svg)](https://github.com/MariahFerns/ai-projects/actions/workflows/pci-precheck-agent.yml) | Reads evidence documents (policies, pentest reports, firewall screenshots) and checks them against PCI DSS requirements before an assessor looks at them. LangGraph agent with hybrid RAG (pgvector + BM25), quote checking, guardrails, an MCP server, a review queue and a release gate. |
| [PCI DSS evidence inbox](2_pci_evidence_inbox_n8n/) [![CI](https://github.com/MariahFerns/ai-projects/actions/workflows/pci-evidence-inbox.yml/badge.svg)](https://github.com/MariahFerns/ai-projects/actions/workflows/pci-evidence-inbox.yml) | An n8n front door for an assessment team's shared evidence inbox. Quarantines emails that contain card data before any LLM sees them, logs evidence against the client's request list and sends a receipt, and drafts answers to client questions through the pre-check agent's MCP server, which an assessor approves before anything is sent. Gmail push through Pub/Sub and ngrok, PostgreSQL, Groq. |

Each project has its own README with setup steps.

## Licence

[MIT](LICENSE). The PCI DSS standard itself is not included anywhere in this repo.
