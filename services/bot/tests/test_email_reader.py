import email_reader
from email_reader import EmailMeta, _is_blocked, fetch_pending_yesterday


def test_is_blocked_domain_suffix():
    pats = ["github.com"]
    assert _is_blocked("GitHub <noreply@github.com>", pats)
    assert _is_blocked("x <a@mail.github.com>", pats)
    assert not _is_blocked("x <a@notgithub.com>", pats)


def test_is_blocked_address_substring():
    assert _is_blocked("Bot <notifications@foo.io>", ["notifications@"])
    assert not _is_blocked("Ann <ann@foo.io>", ["notifications@"])


def test_is_blocked_empty_patterns():
    assert not _is_blocked("a@b.com", [])
    assert not _is_blocked("a@b.com", ["", "  "])


class _Exec:
    def __init__(self, value):
        self._value = value

    def execute(self):
        return self._value


class FakeGmail:
    """Minimal stand-in for the Gmail API client; no network."""

    def __init__(self, own, messages, last_sender_by_thread):
        self.own, self.msgs, self.last = own, messages, last_sender_by_thread

    def users(self):
        return self

    def getProfile(self, userId):
        return _Exec({"emailAddress": self.own})

    # users().messages() / users().threads() are different objects in the real API
    def messages(self):
        outer = self

        class M:
            def list(self, userId, q):
                return _Exec({"messages": [{"id": m["id"]} for m in outer.msgs]})

            def get(self, userId, id, format, metadataHeaders):
                m = next(x for x in outer.msgs if x["id"] == id)
                return _Exec({
                    "threadId": m["thread"],
                    "snippet": m["snippet"],
                    "payload": {"headers": [
                        {"name": "From", "value": m["from"]},
                        {"name": "Subject", "value": m["subject"]},
                        {"name": "Date", "value": "Mon, 25 May 2026 10:00:00 +0000"},
                    ]},
                })
        return M()

    def threads(self):
        outer = self

        class T:
            def get(self, userId, id, format, metadataHeaders):
                return _Exec({"messages": [{"payload": {"headers": [
                    {"name": "From", "value": outer.last[id]}]}}]})
        return T()


def test_fetch_pending_filters_blocked_and_own_threads(monkeypatch):
    msgs = [
        {"id": "1", "thread": "t1", "from": "Ann <ann@corp.com>", "subject": "Hello",
         "snippet": "Tom &amp; Jerry"},
        {"id": "2", "thread": "t2", "from": "GH <noreply@github.com>", "subject": "PR", "snippet": ""},
        {"id": "3", "thread": "t3", "from": "Bob <bob@corp.com>", "subject": "Re: you", "snippet": ""},
    ]
    last = {"t1": "Ann <ann@corp.com>", "t3": "Me <me@corp.com>"}
    monkeypatch.setattr(email_reader, "_get_credentials", lambda: object())
    monkeypatch.setattr(email_reader, "build", lambda *a, **k: FakeGmail("me@corp.com", msgs, last))
    monkeypatch.setenv("EMAIL_BLOCK_DOMAINS", "github.com")

    result = fetch_pending_yesterday()

    assert [e.message_id for e in result] == ["1"]  # 2 blocked, 3 already answered by me
    assert isinstance(result[0], EmailMeta)
    assert result[0].snippet == "Tom & Jerry"  # html entities unescaped
