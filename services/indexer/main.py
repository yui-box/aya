import os
import time
import logging
from pathlib import Path

from watchdog.observers.polling import PollingObserver as Observer
from watchdog.events import FileSystemEventHandler

from llama_index.core import SimpleDirectoryReader, StorageContext, VectorStoreIndex, Settings
from llama_index.core.node_parser import MarkdownNodeParser
from llama_index.embeddings.ollama import OllamaEmbedding
from llama_index.vector_stores.qdrant import QdrantVectorStore
from qdrant_client import QdrantClient, models

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("indexer")

VAULT_DIR = os.environ.get("VAULT_DIR", "/vault")
OLLAMA_HOST = os.environ["OLLAMA_HOST"]
QDRANT_HOST = os.environ["QDRANT_HOST"]
EMBED_MODEL = os.environ["EMBED_MODEL"]
COLLECTION = os.environ.get("QDRANT_COLLECTION", "vault_v2")


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes"}


def _env_int(name: str) -> int | None:
    raw = os.environ.get(name, "").strip()
    return int(raw) if raw else None


# Destructive full rebuild (drops the collection first). Off by default: ordinary
# indexing only syncs points and never deletes the collection.
ALLOW_DESTRUCTIVE_REINDEX = _env_flag("ALLOW_DESTRUCTIVE_REINDEX")
# Optional cap on llama.cpp threads for embedding requests (see README, "Ollama performance").
OLLAMA_NUM_THREADS = _env_int("OLLAMA_NUM_THREADS")

DEBOUNCE_SECONDS = 3.0
AYA_SUBDIR = "_aya"


def _existing_point_ids(client: QdrantClient) -> list:
    ids: list = []
    offset = None
    while True:
        points, offset = client.scroll(
            COLLECTION, limit=256, offset=offset, with_payload=False, with_vectors=False
        )
        ids.extend(p.id for p in points)
        if offset is None:
            return ids


def build_index():
    log.info("Building index from %s", VAULT_DIR)

    Settings.embed_model = OllamaEmbedding(
        model_name=EMBED_MODEL,
        base_url=OLLAMA_HOST,
        ollama_additional_kwargs={"num_thread": OLLAMA_NUM_THREADS} if OLLAMA_NUM_THREADS else None,
    )
    Settings.node_parser = MarkdownNodeParser()

    client = QdrantClient(url=QDRANT_HOST)
    exists = client.collection_exists(COLLECTION)

    aya_prefix = str(Path(VAULT_DIR) / AYA_SUBDIR) + os.sep
    all_docs = SimpleDirectoryReader(
        VAULT_DIR, recursive=True, required_exts=[".md"]
    ).load_data()
    docs = [d for d in all_docs if not d.metadata.get("file_path", "").startswith(aya_prefix)]

    log.info("Loaded %d markdown documents (%d _aya/ files excluded)", len(docs), len(all_docs) - len(docs))

    # Read the vault BEFORE any destructive step, so a missing/empty vault can never wipe data.
    if exists and ALLOW_DESTRUCTIVE_REINDEX:
        log.warning("ALLOW_DESTRUCTIVE_REINDEX is on: DELETING collection %s and rebuilding it", COLLECTION)
        client.delete_collection(COLLECTION)
        exists = False

    # Non-destructive sync: the collection is never dropped. New chunks are inserted first and
    # only then are the previous points removed, so a failed run leaves the old data intact.
    old_ids = _existing_point_ids(client) if exists else []
    if old_ids and not docs:
        log.error(
            "Vault yielded 0 documents but collection %s holds %d points; refusing to touch it "
            "(is the vault mounted?). Set ALLOW_DESTRUCTIVE_REINDEX=true to rebuild on purpose.",
            COLLECTION, len(old_ids),
        )
        return

    vector_store = QdrantVectorStore(client=client, collection_name=COLLECTION)
    storage_context = StorageContext.from_defaults(vector_store=vector_store)
    VectorStoreIndex.from_documents(docs, storage_context=storage_context)

    if old_ids:
        client.delete(COLLECTION, points_selector=models.PointIdsList(points=old_ids))
        log.info("Replaced %d previous points in collection %s", len(old_ids), COLLECTION)
    log.info("Index build complete (collection=%s)", COLLECTION)


class DebouncedReindex(FileSystemEventHandler):
    def __init__(self):
        self._last_event = 0.0
        self._pending = False

    def on_any_event(self, event):
        if event.is_directory:
            return
        if not event.src_path.endswith(".md"):
            return
        self._last_event = time.time()
        self._pending = True

    def tick(self):
        if self._pending and (time.time() - self._last_event) >= DEBOUNCE_SECONDS:
            self._pending = False
            try:
                build_index()
            except Exception:
                log.exception("Reindex failed")


def main():
    Path(VAULT_DIR).mkdir(parents=True, exist_ok=True)

    # Initial build
    while True:
        try:
            build_index()
            break
        except Exception:
            log.exception("Initial index failed; retrying in 10s")
            time.sleep(10)

    handler = DebouncedReindex()
    observer = Observer()
    observer.schedule(handler, VAULT_DIR, recursive=True)
    observer.start()
    log.info("Watching %s for changes", VAULT_DIR)

    try:
        while True:
            time.sleep(1)
            handler.tick()
    finally:
        observer.stop()
        observer.join()


if __name__ == "__main__":
    main()
