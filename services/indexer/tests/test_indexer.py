"""Indexing flow against an in-memory Qdrant with a mock embedding: no external services."""
import importlib
import os

import pytest
from llama_index.core.embeddings import MockEmbedding
from qdrant_client import QdrantClient

import main

DIM = 8


@pytest.fixture
def vault(tmp_path, monkeypatch):
    (tmp_path / "notes").mkdir()
    (tmp_path / "_aya").mkdir()
    (tmp_path / "a.md").write_text("# Alpha\n\nfirst note\n\n## Beta\n\nsecond section\n")
    (tmp_path / "notes" / "b.md").write_text("# Gamma\n\nnested note\n")
    (tmp_path / "_aya" / "persona.md").write_text("# Persona\n\nmust NOT be indexed\n")
    (tmp_path / "ignored.txt").write_text("not markdown")
    monkeypatch.setattr(main, "VAULT_DIR", str(tmp_path))
    return tmp_path


@pytest.fixture
def mem_qdrant(monkeypatch):
    client = QdrantClient(":memory:")
    monkeypatch.setattr(main, "QdrantClient", lambda **kw: client)
    monkeypatch.setattr(main, "OllamaEmbedding", lambda **kw: MockEmbedding(embed_dim=DIM))
    monkeypatch.setattr(main, "COLLECTION", "vault_v2_test")
    return client


def _indexed_files(client):
    points, _ = client.scroll("vault_v2_test", limit=100, with_payload=True)
    return {os.path.basename(p.payload["file_path"]) for p in points}


def test_default_collection_is_vault_v2():
    assert "QDRANT_COLLECTION" not in os.environ
    assert importlib.reload(main).COLLECTION == "vault_v2"


def test_build_index_indexes_markdown_only_and_skips_aya_dir(vault, mem_qdrant):
    main.build_index()
    assert _indexed_files(mem_qdrant) == {"a.md", "b.md"}
    info = mem_qdrant.get_collection("vault_v2_test")
    assert info.config.params.vectors.size == DIM
    assert info.points_count >= 2


def test_only_configured_collection_is_touched(vault, mem_qdrant):
    """The rebuild must never delete a different collection (e.g. the legacy 'vault')."""
    mem_qdrant.create_collection("vault", vectors_config={"size": DIM, "distance": "Cosine"})
    main.build_index()
    assert mem_qdrant.collection_exists("vault")


def _count(client):
    return client.get_collection("vault_v2_test").points_count


def _texts(client):
    points, _ = client.scroll("vault_v2_test", limit=200, with_payload=True)
    return " ".join(p.payload["_node_content"] for p in points)


def test_destructive_reindex_is_off_by_default():
    assert "ALLOW_DESTRUCTIVE_REINDEX" not in os.environ
    assert importlib.reload(main).ALLOW_DESTRUCTIVE_REINDEX is False


def test_ordinary_indexing_never_deletes_the_collection(vault, mem_qdrant, monkeypatch):
    main.build_index()
    first = _count(mem_qdrant)

    def forbidden(*a, **k):
        raise AssertionError("delete_collection must not be called in ordinary mode")

    monkeypatch.setattr(mem_qdrant, "delete_collection", forbidden)
    main.build_index()
    main.build_index()
    assert _count(mem_qdrant) == first  # synced, not appended


def test_changed_file_replaces_its_chunks(vault, mem_qdrant):
    main.build_index()
    assert "first note" in _texts(mem_qdrant)
    (vault / "a.md").write_text("# Alpha\n\nbrand new content\n")
    main.build_index()
    text = _texts(mem_qdrant)
    assert "brand new content" in text and "first note" not in text


def test_deleted_file_is_removed_from_collection(vault, mem_qdrant):
    main.build_index()
    (vault / "notes" / "b.md").unlink()
    main.build_index()
    assert _indexed_files(mem_qdrant) == {"a.md"}


def test_vault_with_no_markdown_does_not_wipe_collection(vault, mem_qdrant):
    """E.g. the vault mount failed: 'no files' must never be read as 'delete everything'."""
    main.build_index()
    before = _count(mem_qdrant)
    for f in list(vault.rglob("*.md")):
        f.unlink()
    with pytest.raises(ValueError):
        main.build_index()
    assert _count(mem_qdrant) == before


def test_only_excluded_files_left_does_not_wipe_collection(vault, mem_qdrant):
    main.build_index()
    before = _count(mem_qdrant)
    (vault / "a.md").unlink()
    (vault / "notes" / "b.md").unlink()  # only _aya/persona.md remains -> 0 docs after exclusion
    main.build_index()  # refuses quietly
    assert _count(mem_qdrant) == before


def test_destructive_mode_with_empty_vault_does_not_wipe_either(vault, mem_qdrant, monkeypatch):
    main.build_index()
    before = _count(mem_qdrant)
    for f in list(vault.rglob("*.md")):
        f.unlink()
    monkeypatch.setattr(main, "ALLOW_DESTRUCTIVE_REINDEX", True)
    with pytest.raises(ValueError):
        main.build_index()
    assert _count(mem_qdrant) == before


def test_failed_embedding_keeps_previous_data(vault, mem_qdrant, monkeypatch):
    main.build_index()
    before = _count(mem_qdrant)

    class Down(MockEmbedding):
        def _get_text_embeddings(self, texts):
            raise ConnectionError("ollama down")

        def _get_text_embedding(self, text):
            raise ConnectionError("ollama down")

    monkeypatch.setattr(main, "OllamaEmbedding", lambda **kw: Down(embed_dim=DIM))
    (vault / "a.md").write_text("# Alpha\n\nchanged\n")
    with pytest.raises(Exception):
        main.build_index()
    assert _count(mem_qdrant) == before and "first note" in _texts(mem_qdrant)


def test_destructive_flag_drops_and_rebuilds(vault, mem_qdrant, monkeypatch):
    main.build_index()
    calls = []
    real = mem_qdrant.delete_collection
    monkeypatch.setattr(mem_qdrant, "delete_collection", lambda name: (calls.append(name), real(name))[1])
    monkeypatch.setattr(main, "ALLOW_DESTRUCTIVE_REINDEX", True)
    main.build_index()
    assert calls == ["vault_v2_test"]
    assert _indexed_files(mem_qdrant) == {"a.md", "b.md"}


def test_num_threads_is_forwarded_to_embeddings(vault, mem_qdrant, monkeypatch):
    seen = []

    def spy(**kw):
        seen.append(kw)
        return MockEmbedding(embed_dim=DIM)

    monkeypatch.setattr(main, "OllamaEmbedding", spy)
    monkeypatch.setattr(main, "OLLAMA_NUM_THREADS", 4)
    main.build_index()
    assert seen[-1]["ollama_additional_kwargs"] == {"num_thread": 4}
    monkeypatch.setattr(main, "OLLAMA_NUM_THREADS", None)
    main.build_index()
    assert seen[-1]["ollama_additional_kwargs"] is None


def test_embedding_service_down_propagates(vault, mem_qdrant, monkeypatch):
    class Down(MockEmbedding):
        def _get_text_embeddings(self, texts):
            raise ConnectionError("ollama down")

        def _get_text_embedding(self, text):
            raise ConnectionError("ollama down")

    monkeypatch.setattr(main, "OllamaEmbedding", lambda **kw: Down(embed_dim=DIM))
    with pytest.raises(Exception):
        main.build_index()


def test_debounce_ignores_non_markdown_and_directories():
    h = main.DebouncedReindex()

    class Ev:
        def __init__(self, path, is_directory=False):
            self.src_path, self.is_directory = path, is_directory

    h.on_any_event(Ev("/v/x.txt"))
    h.on_any_event(Ev("/v/dir.md", is_directory=True))
    assert h._pending is False
    h.on_any_event(Ev("/v/x.md"))
    assert h._pending is True


def test_debounce_waits_then_reindexes_once(monkeypatch):
    calls = []
    monkeypatch.setattr(main, "build_index", lambda: calls.append(1))
    h = main.DebouncedReindex()
    h._pending, h._last_event = True, 1000.0

    monkeypatch.setattr(main.time, "time", lambda: 1001.0)  # < 3 s: not yet
    h.tick()
    assert calls == []

    monkeypatch.setattr(main.time, "time", lambda: 1004.0)  # >= 3 s: fire once
    h.tick()
    h.tick()
    assert calls == [1]


def test_reindex_failure_is_logged_not_raised(monkeypatch):
    def boom():
        raise RuntimeError("qdrant down")

    monkeypatch.setattr(main, "build_index", boom)
    h = main.DebouncedReindex()
    h._pending, h._last_event = True, 0.0
    h.tick()  # must not raise
    assert h._pending is False
