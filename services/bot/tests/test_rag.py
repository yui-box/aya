"""RAG flow with an in-memory Qdrant and mock embedding/LLM: no external services."""
import pytest
from llama_index.core import Document, Settings, StorageContext, VectorStoreIndex
from llama_index.core.embeddings import MockEmbedding
from llama_index.core.llms import MockLLM
from llama_index.vector_stores.qdrant import QdrantVectorStore
from qdrant_client import QdrantClient

import main

DIM = 8


@pytest.fixture
def mem_qdrant(monkeypatch):
    client = QdrantClient(":memory:")
    monkeypatch.setattr(main, "QdrantClient", lambda **kw: client)
    monkeypatch.setattr(main, "OllamaEmbedding", lambda **kw: MockEmbedding(embed_dim=DIM))
    monkeypatch.setattr(main, "Ollama", lambda **kw: MockLLM())
    monkeypatch.setattr(main, "COLLECTION", "vault_v2_test")
    return client


def _populate(client):
    Settings.embed_model = MockEmbedding(embed_dim=DIM)
    store = QdrantVectorStore(client=client, collection_name="vault_v2_test")
    VectorStoreIndex.from_documents(
        [Document(text="Aya answers questions about notes.", metadata={"file_name": "aya.md", "file_path": "/vault/aya.md"})],
        storage_context=StorageContext.from_defaults(vector_store=store),
    )


def test_default_collection_is_vault_v2():
    # QDRANT_COLLECTION is not set by conftest, so the code default applies.
    import importlib, os
    assert "QDRANT_COLLECTION" not in os.environ
    assert importlib.reload(main).COLLECTION == "vault_v2"


def test_points_count_available_for_indexing_guard(mem_qdrant):
    # main.on_message uses points_count (vectors_count was removed in qdrant-client 1.19+).
    _populate(mem_qdrant)
    assert mem_qdrant.get_collection("vault_v2_test").points_count == 1


def test_retrieve_and_query_end_to_end(mem_qdrant):
    _populate(mem_qdrant)
    engine = main.build_query_engine()

    nodes = main.retriever.retrieve("what does Aya do?")
    assert nodes and nodes[0].metadata["file_name"] == "aya.md"

    response = engine.query("what does Aya do?")
    assert response.source_nodes[0].metadata["file_name"] == "aya.md"
    assert str(response).strip()


def test_persona_with_braces_does_not_break_template(mem_qdrant, tmp_path, monkeypatch):
    # Obsidian notes can contain Dataview/Templater braces; must not collide with str.format.
    (tmp_path / "persona.md").write_text("Use ```dataview {x}``` blocks")
    monkeypatch.setattr(main, "AYA_DIR", str(tmp_path))
    _populate(mem_qdrant)
    assert main.build_query_engine().query("hi") is not None


def test_persona_falls_back_to_default_when_dir_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(main, "AYA_DIR", str(tmp_path / "missing"))
    assert main.load_aya_context() == main.DEFAULT_PERSONA


def test_qdrant_unavailable_raises(monkeypatch):
    bad = QdrantClient(url="http://127.0.0.1:1", timeout=1)
    with pytest.raises(Exception):
        bad.get_collection("vault_v2")


def test_llm_context_window_is_pinned_not_model_default(mem_qdrant, monkeypatch):
    # Without an explicit value llama-index-llms-ollama sends the model's full context
    # (32k for qwen2.5) as num_ctx, which is slow/heavy on CPU. Guard against regressing.
    seen = {}

    def spy(**kw):
        seen.update(kw)
        return MockLLM()

    monkeypatch.setattr(main, "Ollama", spy)
    _populate(mem_qdrant)
    main.build_query_engine()
    assert seen["context_window"] == main.LLM_CONTEXT_WINDOW == 3900


def test_num_threads_is_forwarded_to_llm_and_embeddings(mem_qdrant, monkeypatch):
    seen = {}
    monkeypatch.setattr(main, "Ollama", lambda **kw: (seen.__setitem__("llm", kw), MockLLM())[1])
    monkeypatch.setattr(main, "OllamaEmbedding", lambda **kw: (seen.__setitem__("emb", kw), MockEmbedding(embed_dim=DIM))[1])
    monkeypatch.setattr(main, "_OLLAMA_OPTIONS", {"num_thread": 4})
    _populate(mem_qdrant)
    main.build_query_engine()
    assert seen["llm"]["additional_kwargs"] == {"num_thread": 4}
    assert seen["emb"]["ollama_additional_kwargs"] == {"num_thread": 4}


def test_num_threads_unset_means_ollama_decides(mem_qdrant, monkeypatch):
    seen = {}
    monkeypatch.setattr(main, "Ollama", lambda **kw: (seen.update(kw), MockLLM())[1])
    monkeypatch.setattr(main, "_OLLAMA_OPTIONS", None)
    _populate(mem_qdrant)
    main.build_query_engine()
    assert seen["additional_kwargs"] is None
