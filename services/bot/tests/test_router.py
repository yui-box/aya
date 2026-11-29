import pytest

from router import route_query


@pytest.fixture
def with_key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")


def test_without_api_key_everything_is_local(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert route_query("please analyze this and draft a reply") == "local"


@pytest.mark.parametrize("q", ["Analyze my week", "draft an email", "give me pros and cons"])
def test_cloud_keywords(with_key, q):
    assert route_query(q) == "cloud"


def test_long_question_goes_to_cloud(with_key):
    assert route_query("x" * 201) == "cloud"


def test_short_plain_question_is_local(with_key):
    assert route_query("What is RAG?") == "local"
