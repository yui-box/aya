# [AYA-16] Email Draft Generation

**Labels:** `feature` · `bot` · `email` · `claude-api`  
**Story Points:** 3

---

## 1. Role Definition

The **Backend / Bot Engineer** role is the right fit here because this is a well-scoped feature that integrates two existing subsystems: the Gmail email reader (already working) and the Claude API client (already in use for `@mention` queries). The work is primarily about state management (caching email references), command parsing, and prompt engineering — straightforward integration without architectural changes to the bot or RAG pipeline.

---

## 2. Description / Problem

**Current state**

The `!digest` command in `services/bot/main.py` fetches and summarizes yesterday's pending emails, writing them to a vault Markdown file. Users see summaries but have no way to quickly draft a reply to a specific email without opening Gmail. If a user wants to draft a reply, they must:
1. Note the email number from `!digest` output
2. Remember which email was which
3. Manually open Gmail and compose (or compose without the email context visible in Discord)

**Need**

Enable `!draft reply to email <N>` where `<N>` is the email number from the most recent `!digest` output. The bot should:
- Retrieve the cached email by its index
- Attempt to draft via Claude (via Anthropic API)
- Fall back to local Ollama if Claude is unavailable or out of credits
- Draft a reply in Andrea's voice
- Display the draft in a code block, clearly marked as "DRAFT — NOT SENT"
- Indicate which LLM was used (Claude or Ollama)

This keeps the email workflow inside Discord without requiring external tools, while gracefully degrading to local generation if needed.

---

## 3. Proposed Solution

### Flow Diagram

```
User: !draft reply to email 2
         │
         ▼
Parse command → extract N=2
         │
         ▼
Lookup user's cached emails[2]
  (cached from most recent !digest call)
         │
         ▼
Permission check: _can_use_email_command()
  (must have EMAIL_ALLOWED_USER_IDS)
         │
         ▼
Load Andrea's persona from /vault/_aya/
Build prompt with email metadata
         │
         ▼
Try Claude API (claude-sonnet-4-6)
         │
    ┌────┴────┐
    │          │
  YES         NO (missing key,
 Success    rate limit, or error)
    │          │
    │          ▼
    │      Fall back to Ollama
    │      (qwen2.5:7b-instruct)
    │          │
    └────┬─────┘
         │
         ▼
Format response as:
  [DRAFT — NOT SENT] [via Claude] or [via Ollama]
  
  {draft_text}
  
  ─── Reply to: {sender} ({subject})
```

### Email Caching

**Location:** Module-level dict in `services/bot/main.py`

```python
# Per-user email cache: {user_id: list[EmailMeta]}
_email_cache: dict[int, list[EmailMeta]] = {}
```

**Refresh:** When `!digest` completes successfully, populate the cache:

```python
_email_cache[message.author.id] = emails  # list[EmailMeta] from fetch_pending_yesterday()
```

**Lifetime:** Cache lives for the duration of the Discord session. If the bot restarts, all caches are cleared. Users can re-run `!digest` to repopulate.

### Command Parsing

```python
import re

# Parse: !draft reply to email <N>
match = re.match(r"!draft reply to email (\d+)", message.content.strip())
if match:
    email_number = int(match.group(1))
    # email_number is 1-indexed; convert to 0-indexed for list access
    email_index = email_number - 1
```

### Validation

1. **User has permission:** `_can_use_email_command(message)`
2. **Email exists in cache:**
   ```python
   if message.author.id not in _email_cache:
       reply: "No emails cached. Run !digest first."
   if email_index >= len(_email_cache[message.author.id]):
       reply: f"Email #{email_number} not found (only {len(cache)} cached)."
   ```
3. **Claude API is available:** Check `ANTHROPIC_API_KEY` is set
4. **Persona context available:** Load from `/vault/_aya/` (reuse existing `load_aya_context()`)

### LLM Routing & Prompt Design

**Routing Logic:**

1. Check if `ANTHROPIC_API_KEY` is set and non-empty
2. If yes: attempt Claude call with timeout (30s) and error handling
3. If no, or if Claude fails (rate limit, bad credit, timeout): fall back to Ollama
4. Always include the LLM source in the final response

**Claude Prompt Design**

The system prompt establishes Andrea's voice. The user message includes the email metadata and a request to draft a reply.

**System Prompt:** (reuse existing `_persona` from vault)

```
You are Andrea, an AI assistant embedded in a personal knowledge base.
Answer questions strictly based on the notes retrieved from the vault.
Be concise and direct. Use plain language. If the retrieved context does
not contain enough information to answer confidently, say so — do not
invent facts. Never mention Qdrant, LlamaIndex, Ollama, or any internal
infrastructure detail. Address the user as you would a colleague.
```

**User Prompt:**

```
Draft a professional email reply to the following message.
Your reply should match Andrea's typical tone and style.
Keep the draft concise (100–200 words).
Do NOT send this; it is a draft for review.

From: {sender}
Subject: {subject}
Received: {date}

Email:
{snippet}

Draft reply:
```

---

**Ollama Prompt Design** (fallback)

Since Ollama models are less capable, the prompt is more prescriptive and structured.

**Prompt:**

```
You are Andrea, a professional who works with technology and clients.
Draft a brief, professional email reply to the message below.
Your tone should be friendly but professional.
Keep it to 100–150 words maximum.
Do NOT say this is a draft or mention you cannot send it — that will be noted separately.

From: {sender}
Subject: {subject}
Received: {date}

Message:
{snippet}

Reply:
```

(Note: Ollama does not use a separate system prompt in this context; the entire instruction is part of the user message to ensure consistent behavior.)

---

## 4. Code Changes

| File | Change |
|---|---|
| `services/bot/main.py` | Add `_email_cache` dict; update `!digest` handler to cache emails; add `!draft` handler with parsing, validation, LLM routing (try Claude → fall back to Ollama), formatted output with LLM source |
| `.env.example` | Document that `ANTHROPIC_API_KEY` enables Claude drafts; without it, Ollama is used automatically (already present, no change needed) |

---

## 5. Error Handling

| Scenario | Response |
|---|---|
| User runs `!draft` before `!digest` | "No emails cached. Run `!digest` first." |
| Email # is out of range | "Email #5 not found (only 3 cached)." |
| User lacks permission | "You don't have permission to use this command." |
| `ANTHROPIC_API_KEY` not set | (Skips Claude, uses Ollama automatically) |
| Claude API call fails (timeout, rate limit, bad credit, etc.) | (Falls back to Ollama silently) |
| Both Claude and Ollama fail | "Failed to draft reply — both Claude and Ollama unavailable. Try again in a moment." |
| User runs `!draft invalid syntax` | (Silently ignored; message falls through to @mention handler) |

**Key behavior:** Claude is tried first if configured. Any failure (missing key, timeout, error) triggers automatic fallback to Ollama. The user is not notified of the fallback unless both fail.

---

## 6. Acceptance Criteria

- [ ] `!draft reply to email <N>` parses correctly for any valid N (1-indexed)
- [ ] Permission check enforces `_can_use_email_command()`
- [ ] Email cache is populated when `!digest` completes
- [ ] Out-of-range email numbers return a helpful error message
- [ ] Draft is formatted with clear "[DRAFT — NOT SENT]" header
- [ ] Draft includes LLM source: "[via Claude]" or "[via Ollama]"
- [ ] Draft includes reply-to info (sender, subject) in footer
- [ ] Draft respects Andrea's persona from `/vault/_aya/`
- [ ] Claude is attempted first if `ANTHROPIC_API_KEY` is set
- [ ] Claude failure (timeout, rate limit, bad credit) silently falls back to Ollama
- [ ] Missing `ANTHROPIC_API_KEY` skips Claude attempt and uses Ollama automatically
- [ ] If both Claude and Ollama fail, user sees single error message with context
- [ ] Cache survives multiple `!digest` calls (overwriting on each call)
- [ ] Cache is cleared on bot restart (acceptable behavior)
- [ ] Ollama draft is shorter/simpler than Claude but still professional and useful

---

## 7. Architecture Notes

1. **Email cache is in-memory only** — simple, safe, and expires naturally on bot restart
2. **Draft does NOT touch Gmail** — it only reads metadata that was fetched by `!digest`
3. **Draft does NOT persist** — it exists only in Discord chat, as the ticket specifies ("clearly marked as draft, not sent")
4. **LLM routing: Claude-first with Ollama fallback** — Claude is attempted if `ANTHROPIC_API_KEY` is configured; any failure silently falls back to Ollama. This gives high-quality drafts when credits exist, but gracefully degrades to local generation if needed
5. **Persona reuse** — both Claude and Ollama receive the same persona context from `/vault/_aya/`, so drafts match Aya's vault-based voice
6. **Timeout protection** — Claude calls must complete within 30 seconds; timeout triggers fallback to Ollama to prevent bot from hanging
7. **Quality trade-off** — Ollama (7B) drafts are simpler but still professional and usable; Claude (Sonnet) drafts are more nuanced and polished

---

## 8. Testing Strategy

1. **Happy path (Claude):** Set `ANTHROPIC_API_KEY` → Run `!digest` → Run `!draft reply to email 1` → Verify draft appears with "[via Claude]" tag and correct sender/subject footer
2. **Fallback (Ollama):** Unset `ANTHROPIC_API_KEY` or exhaust Claude credits → Run `!draft reply to email 1` → Verify draft appears with "[via Ollama]" tag
3. **Claude timeout:** Mock Claude call with 35s delay → Run `!draft` → Verify falls back to Ollama after 30s timeout
4. **Out of bounds:** `!digest` returns 2 emails → `!draft reply to email 5` → Verify helpful error
5. **Permission denied:** Run `!draft` with non-authorized user ID → Verify "You don't have permission"
6. **Missing cache:** Bot restarted → `!draft reply to email 1` (without fresh `!digest`) → Verify "No emails cached"
7. **Both LLMs fail:** Mock both Claude and Ollama failures → Run `!draft` → Verify user sees "Failed to draft reply — both Claude and Ollama unavailable"
8. **Quality comparison:** Compare a Claude draft vs Ollama draft for same email → Verify Claude is more detailed, Ollama is simpler but still usable

---

## 9. Implementation Checklist

- [ ] Add `_email_cache: dict[int, list[EmailMeta]]` to `main.py`
- [ ] Update `!digest` handler to populate cache: `_email_cache[message.author.id] = emails`
- [ ] Add `!draft reply to email <N>` handler in `on_message()`
  - [ ] Regex parse for `<N>`
  - [ ] Permission check
  - [ ] Cache lookup with bounds validation
  - [ ] Load persona via `load_aya_context()`
  - [ ] **Try Claude first (if `ANTHROPIC_API_KEY` is set)**
    - [ ] Build Claude user + system prompts
    - [ ] Call `ac.messages.create()` with 30s timeout
    - [ ] Catch all exceptions (timeout, rate limit, bad credit, network)
  - [ ] **Fall back to Ollama on Claude failure**
    - [ ] Build Ollama prompt (combined instruction + email)
    - [ ] Call Ollama via `query_engine.query()` or direct HTTP
  - [ ] **Format response** with "[DRAFT — NOT SENT] [via Claude]" or "[via Ollama]" header
  - [ ] Include sender + subject footer
- [ ] Add error handling: if both Claude and Ollama fail, show "Failed to draft reply — both unavailable"
- [ ] Add timeout handling: Claude calls must complete within 30s or fall back to Ollama
- [ ] Test locally with:
  - [ ] Discord bot + real Gmail credentials
  - [ ] Claude available (normal case)
  - [ ] Claude unavailable / out of credits (fallback to Ollama)
  - [ ] Both Claude and Ollama failing (error message)
- [ ] Document in README that `!draft` works with or without `ANTHROPIC_API_KEY`; with it, drafts are via Claude; without, Ollama is used

