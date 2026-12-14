# Doctor Sarah Hensley AI — Multi-Agent RAG System (`DSH-RAG`)

A production-oriented **Retrieval-Augmented Generation (RAG)** and multi-agent conversational backend built with **FastAPI** for **Doctor Sarah Hensley's Relationship & Attachment Theory Practice**.

The system powers **6 specialized agent modes** (`generic`, `sales`, `platform`, `owner`, `learning`, `coaching`) across **9 isolated Qdrant vector collections**, combining **dense semantic search**, **BM25 sparse keyword scoring**, **Weighted Reciprocal Rank Fusion (RRF)**, **Cross-Encoder re-ranking**, **semantic query caching**, **Google Drive ingestion**, **multi-tier user profile lookup**, **persistent conversation memory**, and **Owner Voice TTS**.

---

## Table of Contents

1. [Project Overview](#project-overview)
2. [Key Features](#key-features)
3. [Technology Stack](#technology-stack)
4. [Project Architecture](#project-architecture)
5. [Project Directory Structure](#project-directory-structure)
6. [Prerequisites](#prerequisites)
7. [Installation Instructions](#installation-instructions)
8. [Environment Variable Configuration](#environment-variable-configuration)
9. [How to Run the Project](#how-to-run-the-project)
10. [API Documentation (Publicly Safe Overview)](#api-documentation-publicly-safe-overview)
11. [Usage Instructions](#usage-instructions)
12. [Testing Instructions](#testing-instructions)
13. [Error Handling and Troubleshooting](#error-handling-and-troubleshooting)
14. [Security Considerations](#security-considerations)
15. [Future Improvements](#future-improvements)
16. [Contribution Guidelines](#contribution-guidelines)
17. [License](#license)

---

## Project Overview

`DSH-RAG` provides grounded, persona-aware AI guidance while maintaining strict separation between clinical psychoeducation, commercial program recommendations, portal help, founder voice, Socratic course tutoring, and interactive coaching.

- **Clinical Educator (`generic`):** Pure attachment and relationship psychoeducation across 4 clinical collections (`journals`, `tools`, `reflections`, `other`). Commercial pitching is forbidden.
- **Program Advisor (`sales`):** Consultative program recommendations (`documents` collection) excluding courses the user already owns.
- **Platform Help (`platform`):** Step-by-step portal navigation and account troubleshooting (`platform_guide` collection).
- **Owner Agent (`owner`):** First-person digital twin grounded in Dr. Hensley's podcast, bio, and philosophy (`owner_voice` + clinical collections), with optional TTS audio synthesis.
- **Learning Agent (`learning`):** Socratic course tutor (`learning_curriculum` + clinical collections) that guides students without completing assignments.
- **Coaching Agent (`coaching`):** Structured 4-phase interactive coaching loop (`coaching_playbook` + clinical collections).

---

## Key Features

- **Hybrid Retrieval & Re-Ranking (`src/search.py`, `src/reranker.py`):**
  - Dense embeddings (`sentence-transformers/all-MiniLM-L6-v2`, 384d cosine) + custom Okapi TF BM25 (`k1=1.5`, `b=0.75`).
  - Weighted RRF (`K=60`): **60% Dense / 40% BM25** for `generic`, `owner`, `learning`, and `coaching`; **50% Dense / 50% BM25** for `sales` and `platform`.
  - Soft clinical intent boosting (never hard-excluding sibling clinical tool collections).
  - Cross-Encoder re-ranking (`cross-encoder/ms-marco-MiniLM-L-6-v2`) on top 16 candidates, bypassed only if rank-1 `vector_score >= 0.90`.
- **Tier 0 Safety & Domain Guardrails (`src/rag_service.py`, `src/generator.py`):**
  - Deterministic `< 1 ms` regex interception (`CRISIS_REGEX`) for self-harm and domestic violence, returning 24/7 crisis hotlines (`988`, `741741`, `1-800-799-7233`).
  - `DEF-06` relevance gating and `DEF-08` reasoning-token floor (`max(1200)` for `sales`, `max(800)` for other modes).
- **Semantic Query Cache (`src/semantic_cache.py`):**
  - In-memory cache (`max_size=500`, `SEMANTIC_CACHE_THRESHOLD=0.95` default, `SEMANTIC_CACHE_TTL_SECONDS=86400` 24h TTL) with **negation-polarity parity checking** to prevent opposite questions from colliding.
- **Observability & Telemetry (`src/rag_service.py`, `app.py`):**
  - Per-request stage timings (`cache_lookup_ms`, `retrieval_ms`, `llm_ms`, `total_ms`), LLM token `usage`, cache hit/similarity, and `psutil` CPU/RAM metrics.
- **Multi-Source User Profile & Memory (`src/user_db.py`, `src/conversation_memory.py`):**
  - Profile cascade: in-RAM cache → MySQL 8.4 → WordPress PAB / WooCommerce REST API → SQLite (`users_data.db`) fallback.
  - Persistent per-user, per-bot conversation history (`CHAT_HISTORY_TURNS = 5`).
- **Owner Voice TTS (`src/tts_service.py`):**
  - ElevenLabs (`eleven_flash_v2_5`) primary synthesis with `edge-tts` fallback.

---

## Technology Stack

- **Backend:** Python 3.13, FastAPI (`v2.1.0`), Uvicorn, Pydantic
- **Vector Database:** Qdrant (`qdrant-client`) — 9 collections, 384-dim cosine
- **ML / NLP:** `sentence-transformers` (`all-MiniLM-L6-v2`, `ms-marco-MiniLM-L-6-v2`), PyTorch (CPU), `tiktoken`
- **LLM Providers:** Groq (`openai/gpt-oss-120b` primary) with OpenAI (`gpt-4o-mini`) fallback
- **Relational Storage:** MySQL 8.4 (`mysql-connector-python`) + SQLite (`users_data.db`, `ingestion_tracker.db`)
- **Document Parsing & Sync:** `pypdf`, `python-docx`, Google Drive API (`drive_service.py`, `drive_monitor.py`)
- **Frontend & TTS:** Vanilla HTML/JS Studio UI (`templates/index.html`, `marked` + `DOMPurify`), `elevenlabs`, `edge-tts`
- **Monitoring & Testing:** `psutil`, `pytest`, `playwright`

---

## Project Architecture

```text
Client (Studio UI / WordPress Widget / API)
   │
   ▼
FastAPI (app.py) — Auth, Rate Limiting, SSE Streaming
   │
   ├──► Tier 0 / 0.5 / 0.7 / 1 Regex Gates (< 1 ms)
   │
   ├──► SemanticQueryCache (cosine >= 0.95 + negation parity + 24h TTL)
   │
   ├──► Hybrid Search (src/search.py)
   │      ├── Dense: all-MiniLM-L6-v2 -> Qdrant (9 collections)
   │      ├── Sparse: Custom BM25 TF + Slang Expansion
   │      └── Weighted RRF (60/40 or 50/50) -> Cross-Encoder (top 16)
   │
   └──► LLM Synthesis (src/generator.py)
          ├── Primary: Groq (openai/gpt-oss-120b) + 429/503 retry
          ├── Fallback: OpenAI (gpt-4o-mini)
          └── Post-process: strip_citation_markers + clean_trailing_truncation
```

---

## Project Directory Structure

```text
RAG-DSH/
├── app.py                     # FastAPI entry point, routes, auth & SSE streaming
├── requirements.txt           # Python dependencies
├── Dockerfile                 # Container build definition
├── docker-compose.yml         # Multi-service orchestration (app, qdrant, drive_sync)
├── schema_mysql.sql           # MySQL schema for users, purchases, and chat turns
├── .env.example               # Safe environment variable template
├── src/
│   ├── config.py              # Collection routing & environment configuration
│   ├── rag_service.py         # End-to-end RAG orchestration & stage telemetry
│   ├── search.py              # Hybrid dense + BM25 search, RRF & soft intent boost
│   ├── reranker.py            # Cross-Encoder re-ranking service
│   ├── embeddings.py          # all-MiniLM-L6-v2 embedding service
│   ├── generator.py           # LLM prompts, Groq/OpenAI calls, retries & cleanup
│   ├── semantic_cache.py      # In-memory semantic cache (TTL + negation parity)
│   ├── qdrant_service.py      # Qdrant client wrapper & collection management
│   ├── chunker.py             # Sentence-bounded chunking (default 105 words)
│   ├── ingestion.py           # Document ingestion pipeline
│   ├── drive_monitor.py       # 60s Google Drive polling worker
│   ├── user_db.py             # MySQL / WP PAB / WooCommerce / SQLite profile lookup
│   ├── conversation_memory.py # Per-user, per-bot multi-turn history
│   ├── sales_catalog.py       # Program catalog metadata & unowned filtering
│   ├── session_auth.py        # HMAC-SHA256 session tokens & sliding rate limits
│   └── tts_service.py         # ElevenLabs & edge-tts audio synthesis
├── templates/                 # Studio SPA HTML/JS (DOMPurify-sanitized)
├── docs/                      # SLA & architecture documentation
├── scripts/                   # Deployment & maintenance scripts
└── tests/                     # Automated pytest & QA suites
```

---

## Prerequisites

- **Python:** 3.11+ (tested on Python 3.13)
- **Git**
- **API Keys:** Groq API key (and optional OpenAI API key for fallback)
- **Optional:** Docker & Docker Compose, MySQL 8.4, Qdrant server (embedded local Qdrant works out of the box for development)

---

## Installation Instructions

```bash
git clone <YOUR_REPOSITORY_URL>
cd RAG-DSH

python -m venv venv
# Windows:
venv\Scripts\activate
# Linux/macOS:
# source venv/bin/activate

pip install -r requirements.txt
```

---

## Environment Variable Configuration

Copy `.env.example` to `.env` and fill in your own values. **Never commit `.env` to Git.**

| Variable | Purpose | Example Placeholder |
|---|---|---|
| `GROQ_API_KEY` | Primary LLM provider key | `YOUR_GROQ_API_KEY` |
| `OPENAI_API_KEY` | Fallback LLM provider key | `YOUR_OPENAI_API_KEY` |
| `LLM_PROVIDER` | Primary provider (`groq` or `openai`) | `groq` |
| `RAG_API_KEY` | Admin API key for protected routes | `YOUR_ADMIN_API_KEY` |
| `CHAT_SESSION_SECRET` | HMAC secret for session tokens | `YOUR_RANDOM_64_CHAR_SECRET` |
| `QDRANT_URL` | Optional remote/Docker Qdrant URL | `http://127.0.0.1:6333` |
| `MYSQL_HOST` | Optional MySQL host (empty = SQLite fallback) | `127.0.0.1` |
| `SEMANTIC_CACHE_THRESHOLD` | Cosine threshold for cache hits | `0.95` |
| `SEMANTIC_CACHE_TTL_SECONDS` | Cache entry expiration in seconds | `86400` |
| `CHUNK_SIZE` | Target words per chunk on ingestion | `105` |

---

## How to Run the Project

### Local Development

```bash
# Windows PowerShell
$env:ENVIRONMENT="development"
python -m uvicorn app:app --host 127.0.0.1 --port 8000

# Linux/macOS
ENVIRONMENT=development python -m uvicorn app:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000` for the Studio UI, or `http://127.0.0.1:8000/health` for liveness status.

### Docker Compose

```bash
docker compose up --build -d
```

---

## API Documentation (Publicly Safe Overview)

| Method & Path | Auth | Description |
|---|---|---|
| `GET /health` | Public | Returns sanitized FastAPI, Qdrant, and embedding readiness |
| `POST /chat` | Session Token / API Key | Synchronous multi-turn RAG chat with telemetry |
| `POST /chat/stream` | Session Token / API Key | Server-Sent Events (SSE) streaming chat |
| `POST /api/v1/agents/{platform,owner,learning,coaching}` | Session Token / API Key | Mode-locked dedicated agent endpoints |
| `POST /api/v1/tts/stream` | Session Token / API Key | Synthesizes MP3 audio for Owner responses |
| `GET /api/chat/sessions` | Session Token / API Key | Lists user- and bot-scoped chat sessions |
| `POST /drive/sync` | Admin API Key | Triggers manual Google Drive ingestion scan |

---

## Usage Instructions

1. Open the Studio UI at `http://127.0.0.1:8000`.
2. Select one of the 6 agent modes (`Clinical Educator`, `Program Advisor`, `Platform Help`, `Owner Agent`, `Learning Agent`, or `Coaching Agent`).
3. Send a message; conversation history is automatically isolated per `(user_id, mode, conversation_id)`.

---

## Testing Instructions

Run the isolated unit test suite (no live LLM calls or external network required):

```bash
python -m pytest tests/test_admin_auth.py tests/test_wc_order_status_filtering.py tests/test_webhook_security.py tests/test_generator_truncation.py tests/test_drive_ingestion_routing.py -v
```

---

## Error Handling and Troubleshooting

- **Groq `429 rate_limit_exceeded`:** Free-tier accounts have tight Tokens-Per-Minute/Day limits. `src/generator.py` retries transient `429`/`503` errors briefly before falling back to `OPENAI_API_KEY` (if configured).
- **Qdrant local lock error:** Embedded `qdrant_db/` supports only one process at a time. For multi-worker deployments, run Qdrant as a standalone service and set `QDRANT_URL`.
- **MySQL offline:** If `MYSQL_HOST` is unreachable or empty, `UserDatabaseManager` automatically falls back to local `users_data.db`.

---

## Security Considerations

Before deploying to public production, ensure the following are addressed:

- **Session Token Minting (`POST /api/auth/token`):** Currently unauthenticated to support the local Studio UI; gate behind OAuth/login or `RAG_API_KEY` before public exposure.
- **Admin/Stats Endpoints:** Protect `/api/system/stats` and `/api/qdrant/status` in production.
- **Webhook Secrets:** Set `DRIVE_WEBHOOK_TOKEN` and `WC_WEBHOOK_SECRET` in production so webhook verification fails closed.
- **Secret Hygiene:** Keep `.env`, `service_account.json`, `*.db`, and `qdrant_db/` excluded via `.gitignore`.

---

## Future Improvements

- Add deleted-file vector cleanup to `DriveMonitor.scan_and_process()`.
- Move `SemanticQueryCache` and `SlidingWindowRateLimiter` to Redis for multi-worker deployments.
- Add full-lane sparse BM25 indexing (`rank_bm25`) alongside Qdrant dense retrieval.

---

## Contribution Guidelines

1. Create a feature branch from `main`.
2. Never commit `.env`, database files, or API keys.
3. Run the `pytest` unit suite before opening a pull request.

---

## License

No `LICENSE` file is currently present in this repository. All rights reserved by the repository owner unless a license is added.
