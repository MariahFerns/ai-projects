# Scaling to 1 TB of documents and billions of vectors

How this design would grow if the evidence corpus reached 1 TB of documents, which components it would need, and whether an all-in-one engine such as RAGFlow would help.

**In short:** 1 TB of documents turns into somewhere between 100 million and a few billion vectors. Don't build one big app for that. Build separate layers that scale on their own:
- ingest as a batch pipeline;
- keep compressed vectors in RAM and the full ones on SSD;
- filter by permission *before* searching;
- use hybrid search with a reranker.

RAGFlow is a good pilot tool, but not the core of a platform at this size.

| Key figure | Value |
|---|---|
| Chunks per 1 TB of plain text (256 tokens a chunk) | ~1 billion |
| 1B vectors of 768 dimensions: float32 → PQ codes | 3 TB → 64 GB |
| GPU time to embed 1B chunks | 55–140 hours |
| Typical p95 for one query, rerank included | 50–120 ms |

Sizing and latency figures are planning estimates from public rules of thumb. The 92% → 98% hybrid-search figure is measured on this project's synthetic samples.

## The architecture

```mermaid
flowchart LR
  subgraph ingest["Ingest path: batch, runs for hours"]
    direction LR
    S["Sources<br/>file shares, S3, SharePoint, mail"] -->|files| O["Object storage<br/>raw files, versions, hash dedupe"]
    O -->|event| Q["Event queue<br/>Kafka or SQS"]
    Q -->|pull| P["Processing workers<br/>parse, OCR, chunk<br/>guardrails first"]
    P -->|chunks| E["Embedding GPUs<br/>TEI or vLLM, model tagged"]
  end

  subgraph idx["Indexes"]
    direction TB
    CS["Chunk text store"]
    V["Vector DB, sharded<br/>PQ/binary codes in RAM<br/>DiskANN graph on NVMe"]
    K["Keyword index<br/>OpenSearch BM25"]
    M["Metadata and ACL<br/>Postgres"]
    MR["Model registry"]
  end

  subgraph query["Query path: online, about 100 ms"]
    direction LR
    U["User<br/>SSO session"] -->|asks| A["Agent app<br/>LangGraph, output rails, review"]
    A -->|prompt| G["LLM gateway<br/>keys, limits, routing"]
    A -->|query| R["Retrieval service<br/>1 embed query, cached<br/>2 tenant + groups pre-filter<br/>3 BM25 and vector in parallel<br/>4 RRF merge, rescore<br/>5 rerank top 50 on GPU"]
    R -->|chunks| A
  end

  P -->|text, metadata, ACL| CS
  E -->|vectors| V
  R -->|filtered top-k| V
  R --> K
  R --> M
```

The two paths only meet at the indexes. That's the point: ingest can run for hours on cheap batch workers without slowing a single query, and each layer scales on its own knob.

Across everything:
- **Security:** SSO, RBAC, KMS, an audit log of every retrieval.
- **Governance:** retention, and a delete that reaches every index.
- **Observability:** traces, recall@k against exact search, cost.
- **Evaluation:** a golden set as a release gate.

## Sizing: 1 TB is not 1 TB of text

The arithmetic decides the design.

- **Mixed files (PDF, Word, scans):** most of the bytes are images and layout. Text is about 10–30%, so 100–300 GB, which is about 100–300 million chunks.
- **Plain text:** 1 TB ÷ ~4 bytes a token ≈ 250 billion tokens. Divided by 256 tokens a chunk, that is ≈ **1 billion chunks**.
- **"Billions" of vectors** comes from one of three places:
  - text-heavy corpora;
  - models that store several vectors a chunk (ColBERT style);
  - keeping two models side by side while re-embedding.
- **Embedding time:**
  - 1B chunks at 2,000–5,000 chunks a second per GPU = 200,000–500,000 s, so **55–140 GPU-hours**.
  - A pool of 8 GPUs does it in 7–18 hours.
  - A new model costs the same again, so tag every index with its model version from day one.

**Storage for 1B vectors of 768 dimensions:**

| Format | Bytes a vector | Per 1B vectors |
|---|--:|--:|
| float32 | 3,072 | 3,072 GB |
| float16 (halfvec) | 1,536 | 1,536 GB |
| binary | 96 | 96 GB |
| PQ (64 sub-codes of 1 byte) | 64 | 64 GB |

So the usual design is:
- **compressed codes in RAM** for the first, rough search;
- **full vectors on NVMe SSD** to rescore the few hundred candidates.

A graph index adds its own weight. HNSW links take roughly another 100–250 GB per billion vectors in RAM, which is why DiskANN-style indexes keep the graph on SSD. Index overhead varies by engine and settings.

## Components: six layers, each with its own scaling knob

| Layer | What it does | Typical tools | Scales by |
|---|---|---|---|
| Sources and landing | Connectors pull files in. Raw files go to object storage with versions. A content hash skips duplicates. Each new or changed file becomes one queue event. | S3, Azure Blob, GCS; Kafka or SQS | More connector workers |
| Processing | Parses layout and tables, OCRs scans, chunks by section and pulls out metadata. Guardrails run here, **before indexing**: card numbers (Luhn), PII masking, injection screening. Parsed text is saved, so re-chunking never needs re-parsing. | Docling, Tesseract or a GPU OCR model, Presidio | Stateless workers, autoscaled on queue depth |
| Embedding service | Turns chunks into vectors with dynamic batching. A registry records which model and version built each index. A re-embed builds a new index next to the old one (blue/green) and switches over. | Hugging Face TEI, vLLM, Triton | GPUs in the pool |
| Vector index | Approximate nearest-neighbour search. Sharded by tenant or hash, with replicas for more queries a second. Quantised codes sit in RAM and the graph on NVMe. | Milvus, Qdrant, Vespa, OpenSearch k-NN; pgvector + pgvectorscale up to ~100M | Shards for size, replicas for QPS |
| Keyword index | BM25 for exact words (IDs, error codes, product names), which embeddings often miss. | OpenSearch, Elasticsearch | Shards and replicas |
| Metadata and ACL | Tenant, document, owner, and the groups allowed to read each document. The retrieval service turns these into filters. | Postgres | Read replicas, partitions |
| Retrieval service | One API for every app. It embeds the query, adds permission filters, runs both searches, then merges, rescores and reranks. It logs who retrieved which chunk. | Own service; a cross-encoder reranker on GPU | Stateless pods, GPU for the reranker |
| Agents and apps | LangGraph workflows and agents call retrieval, and call the LLM through a gateway that holds keys, rate limits and model routing. Output guardrails and human review sit before anything leaves. | LangGraph, an LLM gateway; a hosted API, or vLLM / SGLang on own GPUs ([below](#serving-the-llm-a-hosted-api-or-your-own-gpus-vllm)) | Queue + workers for long runs; GPUs in the LLM pool |

## Query path: filter first, then search two ways

- **Permission filter first.** The user's tenant and groups go into the vector and keyword queries as pre-filters. Filtering after the search is a leak risk. It also returns too few results when most hits are not allowed.
- **Hybrid search.** BM25 and vector search run in parallel and are merged with Reciprocal Rank Fusion. On this project's samples it moved verdict agreement from 92% to 98% and retrieval hits from 94% to 100%. That makes it worth the second index.
- **Rescore and rerank.** The compressed search is rough. Rescore a few hundred candidates with full vectors, then run a cross-encoder on the top 20–50 and keep the best 5–10 for the prompt.

**Latency budget for one query** (typical figures for planning, not measured here):

| Step | Time |
|---|--:|
| Embed query (cache hit to miss) | 1–12 ms |
| ACL lookup | 2–5 ms |
| Vector search | 10–30 ms |
| BM25 search (in parallel with the vector search) | 10–25 ms |
| RRF merge + rescore | 5–10 ms |
| Rerank top 50 | 20–40 ms |
| Network, slack | 10–25 ms |
| **Total at p95** | **about 50–120 ms** |

The LLM call after retrieval takes seconds, so retrieval is rarely the slow part. Measure your own.

> **Two kinds of search.** Scoped search (one case, one client, one review, as in this project) is a B-tree lookup plus an exact scan over a few hundred rows. It takes milliseconds, whatever the corpus size. Only global search across everything needs the ANN tier. Many enterprise questions are scoped, so check that before building for the global case.

## Serving the LLM: a hosted API or your own GPUs (vLLM)

This project calls a hosted API (Groq). At scale, or when evidence may not leave the company network, the same open-weight models (GPT-OSS, Qwen, Llama, Mistral) can run on your own GPUs with an **inference engine**. The most common one is **vLLM**.

**What vLLM is:** open-source software that serves an LLM to many users at once, fast and cheap per token. It started at UC Berkeley. Why it is fast:
- **PagedAttention:** while generating, every request keeps a KV cache. vLLM stores it in small pages, the way an operating system manages RAM, instead of reserving big blocks up front. Far more requests fit on one GPU together.
- **Continuous batching:** a new request joins the running batch as soon as another finishes, so the GPU never waits for a whole batch.
- **Prefix caching:** requests that start the same way (a long system prompt, the same document) compute that part once.
- Quantisation (AWQ, GPTQ, FP8) so bigger models fit, a model split across several GPUs, speculative decoding, and JSON-schema output.
- An **OpenAI-compatible API**, so moving from a hosted provider is mostly a change of base URL.

**Alternatives:**

| Engine | What it is | Pick it when |
|---|---|---|
| SGLang | Open-source engine, vLLM's closest rival; RadixAttention reuses shared prefixes well | Agent workloads with many calls on the same context, lots of structured output |
| TensorRT-LLM (NVIDIA), with Triton or NIM | Compiles the model for NVIDIA GPUs | The last bit of speed on NVIDIA, accepting a build step and lock-in |
| Hugging Face TGI | Hugging Face's serving engine | A team already deep in Hugging Face tooling (check how active it is first) |
| LMDeploy | Engine from the InternLM team | High throughput with quantised models |
| llama.cpp, Ollama | Quantised models on CPUs, Macs, small GPUs | One developer or a laptop, not many users |
| Hosted APIs (Groq, Together, Fireworks, AWS Bedrock, Azure) | Someone else runs the engine | No GPUs or ops team; data may go to the provider |

For **embeddings** the usual choice is Hugging Face TEI (Text Embeddings Inference); vLLM can serve embedding models too.

**Hosted or self-hosted?**
- **Self-host** when evidence (or cardholder data) may not leave the network, when token volume is high and steady enough that owned GPUs cost less than per-token prices, or when you need a model the providers don't offer.
- **Stay hosted** while volume is small or spiky, there is no team to run GPUs, and the provider's data terms pass the security review.
- **Either way, behind the gateway.** The LLM gateway (keys, rate limits, routing, logging) points at the hosted API, at a vLLM pool, or at both. Because vLLM speaks the OpenAI API, the agents don't change. The same release gate and golden questions decide whether a self-hosted model is good enough before traffic moves.

## RAGFlow: a good pilot, not the core at this size

**What it is** (checked 2026-12-06):
- an open-source RAG engine from InfiniFlow, under the Apache-2.0 licence;
- its DeepDoc parser does OCR, table-structure and layout recognition;
- it stores full text and vectors in Elasticsearch by default, or in InfiniFlow's own Infinity database;
- it runs as a self-hosted Docker stack, with a UI for knowledge bases, chunking templates and chat.

**Where it helps:**
- a fast pilot, to show what RAG on your documents can do in days;
- a department-sized knowledge base with a ready UI;
- documents heavy in tables and scans, where DeepDoc's parsing is its strongest part;
- teams without ML engineers.

**Where it's the wrong core for billions of vectors:**
- it's an all-in-one app, not parts you can scale layer by layer;
- its scale is the scale of the Elasticsearch or Infinity cluster under it;
- you take its parsing, chunking and retrieval choices as they come;
- it's harder to put behind your own evaluation and release gate.

**Recommendation:** use it for a pilot or one department, or borrow its ideas (layout-aware parsing, chunk templates per document type). Build the core platform from separate components, as in the diagram, so each layer can be swapped and measured.

## Will companies allow it? It depends on these answers

Some will and some won't, and the reasons are predictable.

Companies that allow it usually:
- self-host it;
- point it only at approved LLM endpoints;
- put SSO in front;
- run it through a security review, with an internal owner.

Companies that refuse usually point to one of the rows below.

| Question | What to check | Who decides |
|---|---|---|
| Where does it run? | Self-hosted inside the network. Telemetry and any outbound calls turned off and tested. | Security architecture |
| Which LLM does it call? | Only approved endpoints or local models. Egress to anything else blocked at the network. | Security, data protection |
| Who can log in and see what? | SSO (SAML or OIDC), roles, per-knowledge-base permissions, and an audit log of who read what. Secondary sources say little on SSO. One third-party page describes three roles and a tenant id on every resource table. *Verify against the official docs and repo.* | Identity and access team |
| Is the code safe to run? | SBOM, dependency and image CVE scans, pinned versions. A fast release cadence needs a patch process that keeps up. | Application security |
| Who supports it? | Community support only, or a paid contract with an SLA. Either way, a named internal owner. | Procurement, platform owner |
| Vendor origin | InfiniFlow is a China-based company. Some regulated and public-sector buyers restrict this, even for self-hosted open source. *Verify current ownership.* | Legal, risk, procurement |
| Licence | Apache-2.0 allows commercial use. Also check the licences of bundled models and dependencies. | Legal |
| Regulated data (PCI, banking) | Prove where cardholder data can and cannot flow: it is scanned before indexing, kept out of indexes and prompts, and every retrieval is logged. | Compliance, assessor scope |

## From today to scale: swap the stores, keep the controls

| Part | Today | At 1 TB and beyond |
|---|---|---|
| Vector store | pgvector in the same Postgres ([components/vector_store.py](components/vector_store.py)) | pgvector + pgvectorscale up to ~100M vectors, then Milvus, Qdrant, Vespa or OpenSearch, sharded and quantised |
| Keyword search | BM25 in memory over the review's chunks (`BM25ChunkRetriever`) | OpenSearch BM25 index |
| Embeddings | fastembed (Nomic) on CPU | GPU embedding service with a model registry |
| LLM | Hosted API (Groq: GPT-OSS, Qwen for images) | The same models self-hosted on vLLM or SGLang behind the gateway, when data may not leave the network or volume makes owned GPUs cheaper |
| Queue | RQ on Redis ([agent/review_jobs.py](agent/review_jobs.py)) | Kafka, autoscaled workers |
| Parsing | Docling and OCR inside the worker | Separate GPU OCR pool, with parsed text kept in object storage |
| Monitoring | Langfuse and Grafana | The same, plus recall@k against exact search and ingestion lag |
| Carries over as is | Guardrails before indexing, hybrid search with RRF, the quote check, the release gate | Same |

## Sources

- [RAGFlow on GitHub (InfiniFlow)](https://github.com/infiniflow/ragflow): the licence, DeepDoc, Elasticsearch or Infinity, Docker deployment.
- [Infinity database on GitHub](https://github.com/infiniflow/infinity)
- [DataCamp: RAGFlow tutorial](https://www.datacamp.com/tutorial/ragflow)
- [Zilliz FAQ: what changed in the latest RAGFlow release](https://zilliz.com/ai-faq/what-changed-in-the-latest-ragflow-release)
- [DeepWiki on RAGFlow](https://deepwiki.com/infiniflow/ragflow): the source of the role and tenant notes, unverified.
- [vLLM on GitHub](https://github.com/vllm-project/vllm) and its [paper on PagedAttention](https://arxiv.org/abs/2309.06180)
- [SGLang on GitHub](https://github.com/sgl-project/sglang)
- [TensorRT-LLM on GitHub (NVIDIA)](https://github.com/NVIDIA/TensorRT-LLM)
- [Hugging Face Text Embeddings Inference](https://github.com/huggingface/text-embeddings-inference)
