# AI projects

Agentic AI projects. Every project uses synthetic data only.

| Project | What it does |
|---|---|
| [PCI DSS pre-check agent](1_pci_precheck_agent/) [![CI](https://github.com/MariahFerns/ai-projects/actions/workflows/pci-precheck-agent.yml/badge.svg)](https://github.com/MariahFerns/ai-projects/actions/workflows/pci-precheck-agent.yml) | Reads evidence documents (policies, pentest reports, firewall screenshots) and checks them against PCI DSS requirements before an assessor looks at them. LangGraph agent with hybrid RAG (pgvector + BM25), quote checking, guardrails, an MCP server, a review queue and a release gate. |

Each project has its own README with setup steps.

## Licence

[MIT](LICENSE). The PCI DSS standard itself is not included anywhere in this repo.
