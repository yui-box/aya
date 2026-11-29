# RAG + SLM Discord Bot — Architecture Plan

**Goal:** Local, containerized Discord bot that answers questions based on an Obsidian vault using RAG + a small language model.

---

## High-Level Architecture

```
┌─────────────────────┐                          ┌─────────────────────┐
│  Obsidian vault     │                          │  Discord            │
│  (markdown files)   │                          │  (bot account)      │
└──────────┬──────────┘                          └──────────┬──────────┘
           │ mounted (ro)                                   │ gateway
           ▼                                                ▼
╔══════════════════════════ Docker host (docker-compose) ══════════════════════════╗
║                                                                                  ║
║   ┌──────────────────┐      ┌──────────────────┐      ┌──────────────────┐       ║
║   │  Indexer service │      │  Discord bot app │      │  Ollama          │       ║
║   │  - Watches vault │◄────►│  - discord.py    │◄────►│  - Qwen 2.5 7B   │       ║
║   │  - Chunks + embeds      │  - LlamaIndex    │      │  - nomic-embed   │       ║
║   └────────┬─────────┘      └────────┬─────────┘      └──────────────────┘       ║
║            │                         │                                           ║
║            ▼                         ▼                                           ║
║         ┌──────────────────────────────┐    ┌──────────────────────────────┐     ║
║         │  Qdrant (vector DB)          │    │  Shared volumes              │     ║
║         │  - Persistent volume         │    │  - vault mount (ro)          │     ║
║         └──────────────────────────────┘    │  - model cache, qdrant data  │     ║
║                                             └──────────────────────────────┘     ║
╚══════════════════════════════════════════════════════════════════════════════════╝
```

---

## Data Flow

### Indexing (one-time + on file changes)
1. Indexer watches `/vault` mount
2. Chunks markdown (respecting headers, wikilinks)
3. Calls Ollama → embeddings
4. Stores vectors + metadata in Qdrant

### Query (per Discord message)
1. User mentions bot in Discord
2. Bot receives event via Discord gateway
3. Bot embeds question (Ollama)
4. Bot retrieves top-k chunks (Qdrant)
5. Bot builds prompt + context, calls Ollama SLM
6. Bot posts answer back to Discord

---

## Tech Stack

| Layer | Tech | Purpose |
|---|---|---|
| **SLM runtime** | Ollama | Serves Qwen 2.5 7B + nomic-embed-text |
| **LLM model** | Qwen 2.5 7B Instruct | Answer generation |
| **Embedding model** | nomic-embed-text | Markdown-friendly vectors |
| **Vector DB** | Qdrant | Persistent vector store |
| **Orchestration** | LlamaIndex | RAG pipeline, chunking, retrieval |
| **Discord client** | discord.py | Official bot integration |
| **File watcher** | watchdog (Python) | Auto-reindex on vault change |
| **Language** | Python 3.13 | Indexer + bot |
| **Package manager** | uv 0.13.10 | Locked, reproducible installs (`pyproject.toml` + `uv.lock` per service) |
| **Containerization** | Docker Compose | Multi-service orchestration |
| **GPU passthrough** | NVIDIA Container Toolkit | If GPU available |

---

## Container Layout

### 5 services in `docker-compose.yml`

1. **`ollama`** — official `ollama/ollama` image, GPU-enabled, exposes port 11434
2. **`qdrant`** — official `qdrant/qdrant` image, exposes port 6333, persistent volume
3. **`model-init`** — one-shot service that pulls `EMBED_MODEL` and `LLM_MODEL` into Ollama on first boot, then exits
4. **`indexer`** — custom Python image, mounts vault read-only, runs file watcher
5. **`bot`** — custom Python image, holds Discord token via env var

### Volumes
- `./vault` → `/vault` (read-only, both indexer and bot)
- `ollama_data` → model cache
- `qdrant_data` → vector store persistence

### Network
- Single internal Docker network
- Only `bot` needs outbound to Discord
- Nothing inbound from outside

---

## Hardware Requirements

- **GPU:** 8–12 GB VRAM (NVIDIA recommended for Ollama GPU support)
- **RAM:** 16 GB minimum
- **Disk:** ~10 GB for models + vault size

---

## Discord Setup Notes

- Use **official Discord Bot account** (not self-bot with username/password)
- Self-bots violate Discord ToS and risk account ban
- Bot uses a token from the Discord Developer Portal
- Invite bot to your server with `MESSAGE_CONTENT` and `GUILD_MESSAGES` intents

---

## Local Testing

### Prerequisites

- Docker Desktop (or Docker Engine + Compose v2)
- ~10 GB free disk for models
- A Discord bot token ([Developer Portal](https://discord.com/developers/applications) → New Application → Bot → Reset Token)
  - Enable **Privileged Gateway Intents**: `MESSAGE CONTENT INTENT`
  - Invite to your test server via OAuth2 URL Generator with scopes `bot`, permissions `Send Messages` + `Read Message History`
- A folder with some markdown files to act as your vault (a small test vault is fine)

### 1. Configure environment

```bash
cp .env.example .env
```

Edit `.env`:
```
DISCORD_TOKEN=your_bot_token_here
VAULT_PATH=/absolute/path/to/your/test-vault
```

### 2. Start the stack

```bash
docker compose up -d --build
```

On first run, `model-init` automatically pulls the required models before `indexer` and `bot` start. This takes a few minutes depending on your connection. Follow progress with:

```bash
docker compose logs -f model-init
```

### 3. Verify services

```bash
# Ollama responding
curl http://localhost:11434/api/tags

# Qdrant responding
curl http://localhost:6333/collections

# Indexer chunked + uploaded the vault
docker compose logs indexer | tail -20

# Bot connected to Discord gateway
docker compose logs bot | tail -20
# expect: "Logged in as <bot-name>"
```

### 4. Test from Discord

In the channel where the bot is invited, mention it with a question:

```
@your-bot what does my note about X say?
```

The bot should reply with an answer grounded in your vault notes.

### 5. Test indexer reactivity

Add or edit a markdown file in your vault folder. The indexer should pick it up within a few seconds:

```bash
docker compose logs -f indexer
```

Then ask the bot about the new content.

### Development with uv

Python 3.13 and [uv](https://docs.astral.sh/uv/) are the only supported toolchain. Each service (`services/bot`, `services/indexer`) is an independent uv project with its own `pyproject.toml`, `uv.lock` and `.python-version`; the lockfile is the source of truth (there is no `requirements.txt`).

```bash
cd services/bot            # or services/indexer
uv sync --locked           # creates .venv with exactly the locked versions
uv run pytest              # runs the test suite (no external services needed)
uv add <package>           # add a dependency (updates pyproject.toml + uv.lock)
uv lock --upgrade-package <package>   # upgrade one dependency deliberately
```

Docker builds use `uv sync --locked`, so the image fails to build if `pyproject.toml` and `uv.lock` disagree. Run `uv lock` and commit both files together.

To reproduce the environment on another machine: install uv 0.13.10, clone the repo, and run `uv sync --locked` in each service (uv downloads Python 3.13 if it is missing), or just `docker compose up -d --build`.

### Ollama performance (`OLLAMA_NUM_THREADS`)

`OLLAMA_NUM_THREADS` caps the llama.cpp threads used per request (LLM, embeddings and the email summarizer all honour it). The default is **4**. Leave it empty to let Ollama decide; if Ollama is not already tuned for your machine this can be much slower, especially CPU-only inside Docker Desktop, where using every vCPU of the VM oversubscribes it.

Measured on an Intel Mac (12 vCPUs given to Docker, 16 GB RAM, CPU only, `qwen2.5:0.5b-instruct`, 349-token RAG prompt, 48 generated tokens, machine idle at start):

| Threads | Embed 5 chunks | Generate 48 tok | Tokens/s |
|---|---|---|---|
| 2 | 0.21 s | 4.8 s | 33 |
| **4** | 0.22 s | 3.2 s | 44 |
| 6 | 0.12 s | 2.8 s | 47 |
| 8 | 0.17 s | 2.8 s | 43 |
| 12 (all) | 1.1 s | 6.6 s | 12 |

4, 6 and 8 are within noise of each other; 12 was 3.5x slower here, and consistently the slowest in a second, noisier run. Absolute numbers vary with whatever else the host is doing, so compare thread counts under similar load.

**Tuning on another machine:** start at roughly half the physical cores (or the vCPUs given to Docker Desktop, whichever is smaller), then try neighbouring values with a fixed prompt and keep the fastest. Set it in `.env`, then `docker compose up -d`. On a machine with a GPU or a native (non-Docker) Ollama, leave it empty. Giving Docker Desktop fewer CPUs (Settings > Resources) has a similar effect.

### Tests

```bash
(cd services/indexer && uv run pytest)
(cd services/bot && uv run pytest)
```

The suites use an in-memory Qdrant, mock embeddings/LLM and a fake Gmail client. They never contact Ollama, Qdrant, Discord, Gmail or Anthropic.

### Indexing modes: sync vs. full rebuild

The collection is named by `QDRANT_COLLECTION` (default `vault_v2`).

| | **Ordinary indexing (sync)** | **Full rebuild (destructive)** |
|---|---|---|
| When | Default: first start, and every vault change | Only if `ALLOW_DESTRUCTIVE_REINDEX=true` |
| Drops the collection | **Never** | Yes, then recreates it |
| What it does | Embeds the current files, inserts their chunks, **then** removes the previous points. Deleted/renamed files disappear; edited files are replaced, not duplicated | Deletes the collection and indexes everything from scratch |
| If it fails midway (e.g. Ollama down) | Old data stays intact | Collection may be empty until the next successful run |
| Cost | Re-embeds every file (not only changed ones; per-file change tracking is a known future improvement) | Same |

Safety nets in sync mode: if the vault yields **no** markdown files (for example the mount is missing) the indexer refuses to touch a non-empty collection. In destructive mode the vault is read **before** anything is deleted, so an empty vault cannot wipe the collection either.

Use the destructive mode deliberately, e.g. after changing `EMBED_MODEL` (vector size changes), and switch it off again:

```bash
ALLOW_DESTRUCTIVE_REINDEX=true docker compose up -d indexer   # one-off rebuild
docker compose up -d indexer                                  # back to safe sync mode
```

### Migration and rollback

- The Python 3.13 stack (LlamaIndex 0.14, qdrant-client 1.19) reads collections written by the old stack (LlamaIndex 0.11): same vector layout (768-d, cosine) and payload. It was verified against an existing collection with identical top results.
- Migrate into a **new** collection name (`vault_v2`) so the old one stays untouched.
- Optional safety net before experimenting: `curl -X POST localhost:6333/collections/<name>/snapshots`.
- **Rollback:** `git checkout feature/poc`, set `QDRANT_COLLECTION` back to the old collection name in `.env`, then `docker compose up -d --build`. The previous images are also tagged locally as `aya-bot:py311-baseline` and `aya-indexer:py311-baseline`. Note the *old* code does delete and rebuild its collection on every start, so only point it at a collection you are happy to have rebuilt.

### Troubleshooting

```bash
# Force a full reindex
docker compose restart indexer

# Wipe the vector store and reindex from scratch
docker compose down
docker volume rm aya_qdrant_data
docker compose up -d

# Rebuild after editing service code
docker compose up -d --build bot
docker compose up -d --build indexer
```

If the bot doesn't respond to mentions, confirm the **MESSAGE CONTENT INTENT** is enabled in the Developer Portal — without it, `discord.py` receives empty message content.
