"""Shared setup. main.py reads required env vars at import time, so set them first."""
import os

os.environ.setdefault("DISCORD_TOKEN", "test-token-not-real")
os.environ.setdefault("OLLAMA_HOST", "http://ollama.invalid:11434")
os.environ.setdefault("QDRANT_HOST", "http://qdrant.invalid:6333")
os.environ.setdefault("LLM_MODEL", "test-llm")
os.environ.setdefault("EMBED_MODEL", "test-embed")
