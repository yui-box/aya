# [AYA-15] Refactor Email Reader: Async Daily Pipeline → Markdown in Vault

**Labels:** `enhancement` · `bot` · `email` · `rag` · `async`
**Story Points:** 5

---

## 1. Role Definition

The **Principal Software Architect / Staff Engineer** role is the right fit here because this task crosses three technical boundaries simultaneously: external API integration (Gmail OAuth2), asynchronous automation with persistent state (Markdown files as daily artifacts), and AI prompt design that interfaces with an already-running RAG pipeline (Qdrant + LlamaIndex). A less senior engineer would optimize within the current function; an architect recognizes that the entire execution model must change — from synchronous pull-on-demand to an async, file-oriented pipeline — and that this change has contract implications between the bot, the indexer, and the vault.

---

## 2. Description / Problem

**Current state**

The `fetch_unread()` function in `services/bot/email_reader.py` runs synchronously when a user invokes the Discord command. It returns up to 10 unread emails as in-memory metadata dicts and the bot prints them directly to chat as plain text. This creates three problems:

1. **No temporal filter** — returns any unread email regardless of when it arrived. A message from 3 weeks ago carries the same weight as one from yesterday.
2. **No actionability criterion** — `is:unread` does not equal "needs a reply". Newsletters, automated notifications, and closed threads pollute the output.
3. **No persistence** — the result is never written to the vault. Aya's RAG cannot reason about email history because it never exists as an indexable document.

**Need**

Migrate to a file-based model where the logic runs on a schedule (or on explicit demand), filters only the previous day's emails that require a human reply, and materializes the result as a Markdown file inside the vault. This turns the inbox into knowledge that the existing pipeline (LlamaIndex → Qdrant) can index and query.

---

## 3. Proposed Solution

### Flow Diagram

```
[Scheduler / Discord cmd]
         │
         ▼
email_reader.fetch_pending_yesterday()
  ├─ query Gmail: after:YYYY/MM/DD before:YYYY/MM/DD+1
  ├─ filter: exclude newsletters, noreply, automated notifications
  ├─ filter: exclude threads where the last message is from the user
  └─ returns list[EmailMeta]
         │
         ▼
summarizer.build_daily_markdown(emails, date)
  ├─ applies AI_PROMPT (see Prompt section below)
  └─ writes → /test-vault/inbox/pending-emails-YYYY-MM-DD.md
         │
         ▼
[indexer watchdog detects new .md → automatic reindex]
```

### Filtering Logic (Gmail query)

```python
# Target date: yesterday
yesterday = date.today() - timedelta(days=1)
query = (
    f"after:{yesterday.strftime('%Y/%m/%d')} "
    f"before:{date.today().strftime('%Y/%m/%d')} "
    f"-from:noreply -from:no-reply "
    f"-label:promotions -label:updates -label:forums "
    f"is:inbox"
)
```

Additionally, post-fetch, discard messages where `From` contains known notification domains (GitHub, Jira, Linear, etc.) via a configurable allowlist in `.env`.

### Output Format — Markdown

**Path:** `/Users/ouzcategui/GitHub/aya/test-vault/inbox/pending-emails-YYYY-MM-DD.md`

**File structure:**

```markdown
---
date: 2026-05-21
generated_at: 2026-05-22T08:00:00
source: gmail-pending-digest
total: 3
---

# Pending Emails — 2026-05-21

> These are summaries of real emails that need a response.
> They do not contain the full original text.

---

## 1. [Subject line here]

- **From:** First Last <email@domain.com>
- **Received:** 2026-05-21 14:32
- **Priority:** High / Normal

**Summary:** [2-3 AI-generated sentences describing what the email is about and what action is expected.]

**Suggested reply tone:** Formal / Casual / Technical / Empathetic

---

## 2. ...
```

### Code Changes

| File | Change |
|---|---|
| `services/bot/email_reader.py` | Replace `fetch_unread()` with `fetch_pending_yesterday()` using temporal query + filters |
| `services/bot/email_summarizer.py` | **New** — takes `list[EmailMeta]`, calls local LLM (Ollama), writes the `.md` |
| `services/bot/main.py` | Discord command `!digest` triggers the pipeline; output: confirmation + file path |
| `.env.example` | Add `EMAIL_BLOCK_DOMAINS`, `VAULT_INBOX_PATH` |

---

## 4. Detailed AI Prompt

This prompt is passed to the LLM (`qwen2.5:7b-instruct` via Ollama) per email inside `email_summarizer.py`:

```
SYSTEM:
You are a professional executive assistant specialized in email triage.
Your task is to analyze email metadata and produce a structured, actionable summary.

STRICT RULES — follow these without exception:
1. You are working ONLY with metadata: sender name, sender email, subject line,
   and a short snippet. You do NOT have access to the full email body.
2. Never fabricate content. If information is not present in the metadata, say so
   explicitly using phrases like "subject suggests..." or "snippet indicates...".
3. Never reproduce the snippet verbatim. Paraphrase it in your own words.
4. These are summaries of real emails that need a response.
   They do not contain the full original text.
5. Your summary must be 2-3 sentences maximum.
6. Your suggested reply tone must be one of: Formal, Casual, Technical, Empathetic.

OUTPUT FORMAT (JSON, no markdown wrapping):
{
  "summary": "<2-3 sentence summary of what the email is about and what action is expected>",
  "priority": "High | Normal | Low",
  "suggested_reply_tone": "Formal | Casual | Technical | Empathetic",
  "reason_for_priority": "<one sentence>"
}

USER:
Analyze this email metadata and produce the structured summary.

From: {sender}
Subject: {subject}
Received: {date}
Snippet: {snippet}
```

---

## 5. Acceptance Criteria

- [ ] `fetch_pending_yesterday()` returns only emails from the previous day, excluding newsletters and automated notifications
- [ ] The `.md` file is created at the correct vault path with valid YAML frontmatter
- [ ] The indexer watchdog detects the new file and reindexes it without manual intervention
- [ ] The prompt never exposes or reproduces the raw snippet; all output is AI paraphrase
- [ ] The Discord `!digest` command confirms the operation with the path of the generated file
- [ ] If there are no pending emails, no file is created and Discord replies with an informative message

---

## 6. Architecture Note

The most critical piece of this design is the last step in the flow diagram: the `.md` file produced by this pipeline is automatically detected by the existing indexer watchdog, meaning Aya can answer questions about pending emails with zero additional changes to the RAG pipeline.

---

## 7. Result

⏺ Everything looks correct. Here's a summary of all changes made:

  ---
  services/bot/email_reader.py — fully rewritten:
  - Added EmailMeta dataclass with sender, subject, snippet, date, thread_id,
  message_id
  - Added _is_blocked() helper that handles both domain suffixes (github.com)
  and address-substring patterns (notifications@)
  - Added fetch_pending_yesterday() — queries Gmail for yesterday only with
  spam/newsletter exclusions, then post-filters by block domain and by whether
  the last message in the thread is from the authenticated user
  - Removed fetch_unread()

  services/bot/email_summarizer.py — new file:
  - _call_ollama() hits OLLAMA_HOST/api/chat with the exact system/user prompt
  from the spec, requests format: "json", and falls back gracefully if the model
   returns unparseable JSON
  - build_daily_markdown() returns None for empty lists; otherwise generates
  summaries for each email and writes pending-emails-YYYY-MM-DD.md with correct
  YAML frontmatter and the specified section structure

  services/bot/main.py:
  - Imports swapped: fetch_pending_yesterday + build_daily_markdown replace the
  old fetch_unread
  - !emails handler replaced with !digest — calls both functions in thread
  offloads, replies with path on success or the empty-inbox message

  .env.example:
  - Added EMAIL_BLOCK_DOMAINS and VAULT_INBOX_PATH with the specified defaults
  and explanatory comments; updated !emails reference to !digest