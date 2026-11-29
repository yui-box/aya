import json
from datetime import date

import pytest
import requests

import email_summarizer
from email_reader import EmailMeta


def _email(subject="Hi"):
    return EmailMeta("Ann <ann@corp.com>", subject, "snippet", "Mon, 25 May 2026 10:00:00 +0000", "t", "m")


class _Resp:
    def __init__(self, content):
        self._content = content

    def raise_for_status(self):
        pass

    def json(self):
        return {"message": {"content": self._content}}


def test_empty_list_returns_none():
    assert email_summarizer.build_daily_markdown([], date(2026, 5, 25)) is None


def test_writes_digest_markdown(monkeypatch, tmp_path):
    monkeypatch.setenv("VAULT_INBOX_PATH", str(tmp_path))
    reply = json.dumps({"summary": "S", "priority": "High", "suggested_reply_tone": "Casual"})
    monkeypatch.setattr(email_summarizer.requests, "post", lambda *a, **k: _Resp(reply))

    out = email_summarizer.build_daily_markdown([_email("Budget")], date(2026, 5, 25))

    assert out == tmp_path / "pending-emails-2026-05-25.md"
    text = out.read_text()
    assert "total: 1" in text and "## 1. Budget" in text
    assert "**Priority:** High" in text and "Casual" in text


def test_non_json_model_output_falls_back(monkeypatch):
    monkeypatch.setattr(email_summarizer.requests, "post", lambda *a, **k: _Resp("just words"))
    data = email_summarizer._call_ollama("a", "b", "c", "d")
    assert data["summary"] == "just words" and data["priority"] == "Normal"


def test_json_embedded_in_text_is_recovered(monkeypatch):
    monkeypatch.setattr(email_summarizer.requests, "post",
                        lambda *a, **k: _Resp('Sure! {"summary": "ok", "priority": "Low"} done'))
    assert email_summarizer._call_ollama("a", "b", "c", "d")["priority"] == "Low"


def test_ollama_unavailable_propagates(monkeypatch):
    def boom(*a, **k):
        raise requests.exceptions.ConnectionError("ollama down")
    monkeypatch.setattr(email_summarizer.requests, "post", boom)
    with pytest.raises(requests.exceptions.ConnectionError):
        email_summarizer._call_ollama("a", "b", "c", "d")


def test_num_threads_is_sent_to_ollama_options(monkeypatch):
    sent = {}

    def fake_post(url, json=None, **kw):
        sent.update(json)
        return _Resp("{}")

    monkeypatch.setattr(email_summarizer.requests, "post", fake_post)
    monkeypatch.setattr(email_summarizer, "OLLAMA_NUM_THREADS", 4)
    email_summarizer._call_ollama("a", "b", "c", "d")
    assert sent["options"] == {"num_thread": 4}

    sent.clear()
    monkeypatch.setattr(email_summarizer, "OLLAMA_NUM_THREADS", None)
    email_summarizer._call_ollama("a", "b", "c", "d")
    assert "options" not in sent
