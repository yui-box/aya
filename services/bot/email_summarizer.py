import json
import os
import re
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

import requests

from email_reader import EmailMeta

OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "http://ollama:11434")
LLM_MODEL = os.environ.get("LLM_MODEL", "qwen2.5:7b-instruct")
OLLAMA_NUM_THREADS = int(os.environ.get("OLLAMA_NUM_THREADS") or 0) or None

_SYSTEM_PROMPT = """\
You are a professional executive assistant specialized in email triage.
Your task is to analyze email metadata and produce a structured, actionable summary.

STRICT RULES:
1. You are working ONLY with metadata: sender name, sender email, subject line, and a short snippet. You do NOT have access to the full email body.
2. Never fabricate content. If information is not present in the metadata, say so explicitly using phrases like "subject suggests..." or "snippet indicates...".
3. Never reproduce the snippet verbatim. Paraphrase it in your own words.
4. These are summaries of real emails that need a response. They do not contain the full original text.
5. Your summary must be 2-3 sentences maximum.
6. Your suggested reply tone must be one of: Formal, Casual, Technical, Empathetic.

OUTPUT FORMAT (JSON, no markdown wrapping):
{
  "summary": "<2-3 sentence summary>",
  "priority": "High | Normal | Low",
  "suggested_reply_tone": "Formal | Casual | Technical | Empathetic",
  "reason_for_priority": "<one sentence>"
}"""

_USER_TEMPLATE = """\
From: {sender}
Subject: {subject}
Received: {received}
Snippet: {snippet}"""


def _format_received(date_header: str) -> str:
    try:
        dt = parsedate_to_datetime(date_header)
        return dt.strftime("%Y-%m-%d %H:%M")
    except Exception:
        return date_header


def _call_ollama(sender: str, subject: str, received: str, snippet: str) -> dict:
    user_content = _USER_TEMPLATE.format(
        sender=sender, subject=subject, received=received, snippet=snippet
    )
    payload = {
        "model": LLM_MODEL,
        "messages": [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ],
        "stream": False,
        "format": "json",
    }
    if OLLAMA_NUM_THREADS:
        payload["options"] = {"num_thread": OLLAMA_NUM_THREADS}
    resp = requests.post(f"{OLLAMA_HOST}/api/chat", json=payload, timeout=180)
    resp.raise_for_status()
    text = resp.json()["message"]["content"]
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if match:
            try:
                return json.loads(match.group())
            except json.JSONDecodeError:
                pass
    return {
        "summary": text.strip(),
        "priority": "Normal",
        "suggested_reply_tone": "Formal",
        "reason_for_priority": "Could not parse structured response.",
    }


def build_daily_markdown(emails: list[EmailMeta], target_date: date) -> Path | None:
    """Summarise each email via Ollama and write a markdown digest file.

    Returns the path to the created file, or None if the email list is empty.
    """
    if not emails:
        return None

    vault_inbox = os.environ["VAULT_INBOX_PATH"]
    out_path = Path(vault_inbox) / f"pending-emails-{target_date.isoformat()}.md"

    summaries = []
    for email in emails:
        received = _format_received(email.date)
        data = _call_ollama(email.sender, email.subject, received, email.snippet)
        summaries.append((email, received, data))

    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")

    lines: list[str] = [
        "---",
        f"date: {target_date.isoformat()}",
        f"generated_at: {now_iso}",
        "source: gmail-pending-digest",
        f"total: {len(emails)}",
        "---",
        "",
        f"# Pending Emails — {target_date.isoformat()}",
        "",
        "> These are summaries of real emails that need a response.",
        "> They do not contain the full original text.",
        "",
        "---",
    ]

    for i, (email, received, data) in enumerate(summaries, 1):
        lines += [
            "",
            f"## {i}. {email.subject}",
            "",
            f"- **From:** {email.sender}",
            f"- **Received:** {received}",
            f"- **Priority:** {data.get('priority', 'Normal')}",
            "",
            f"**Summary:** {data.get('summary', '')}",
            "",
            f"**Suggested reply tone:** {data.get('suggested_reply_tone', 'Formal')}",
            "",
            "---",
        ]

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines), encoding="utf-8")
    return out_path
