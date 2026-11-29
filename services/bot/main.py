import os
import re
import logging
import asyncio
from pathlib import Path

import anthropic
import discord

from datetime import date, timedelta

from email_reader import fetch_pending_yesterday, EmailMeta
from email_summarizer import build_daily_markdown

from llama_index.core import VectorStoreIndex, Settings, PromptTemplate
from llama_index.embeddings.ollama import OllamaEmbedding
from llama_index.llms.ollama import Ollama
from llama_index.vector_stores.qdrant import QdrantVectorStore
from qdrant_client import QdrantClient

from router import route_query

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("bot")

DISCORD_TOKEN = os.environ["DISCORD_TOKEN"]
OLLAMA_HOST = os.environ["OLLAMA_HOST"]
QDRANT_HOST = os.environ["QDRANT_HOST"]
LLM_MODEL = os.environ["LLM_MODEL"]
EMBED_MODEL = os.environ["EMBED_MODEL"]
COLLECTION = os.environ.get("QDRANT_COLLECTION", "vault_v2")
TOP_K = int(os.environ.get("TOP_K", "5"))
# Recent llama-index-llms-ollama versions default to the model's full context (32k for qwen2.5), which
# is slow and memory-hungry on CPU. 3900 is what the previous version sent as num_ctx.
LLM_CONTEXT_WINDOW = int(os.environ.get("LLM_CONTEXT_WINDOW", "3900"))
# Optional cap on llama.cpp threads per Ollama request. Unset = let Ollama decide. On CPU-only
# Docker Desktop hosts, using every vCPU can be dramatically slower (see README, "Ollama performance").
OLLAMA_NUM_THREADS = int(os.environ.get("OLLAMA_NUM_THREADS") or 0) or None
_OLLAMA_OPTIONS = {"num_thread": OLLAMA_NUM_THREADS} if OLLAMA_NUM_THREADS else None

DISCORD_MSG_LIMIT = 2000

# Comma-separated Discord user IDs allowed to run !emails. Empty = disabled for everyone.
_DISCORD_EMAIL_ALLOWED_USER_IDS: set[int] = {
    int(uid.strip())
    for uid in os.environ.get("DISCORD_EMAIL_ALLOWED_USER_IDS", "").split(",")
    if uid.strip().isdigit()
}

AYA_DIR = "/vault/_aya"

DEFAULT_PERSONA = (
    "You are Andrea, an AI assistant embedded in a personal knowledge base.\n"
    "Answer questions strictly based on the notes retrieved from the vault.\n"
    "Be concise and direct. Use plain language. If the retrieved context does\n"
    "not contain enough information to answer confidently, say so — do not\n"
    "invent facts. Never mention Qdrant, LlamaIndex, Ollama, or any internal\n"
    "infrastructure detail. Address the user as you would a colleague."
)


def load_aya_context() -> str:
    try:
        parts = [f.read_text() for f in sorted(Path(AYA_DIR).glob("*.md"))]
        if parts:
            return "\n\n".join(parts)
    except Exception:
        log.warning("Could not read %s; using default persona", AYA_DIR)
    return DEFAULT_PERSONA


def build_query_engine():
    global retriever, _persona
    _persona = load_aya_context()

    Settings.embed_model = OllamaEmbedding(
        model_name=EMBED_MODEL, base_url=OLLAMA_HOST, ollama_additional_kwargs=_OLLAMA_OPTIONS
    )
    Settings.llm = Ollama(
        model=LLM_MODEL,
        base_url=OLLAMA_HOST,
        request_timeout=120.0,
        context_window=LLM_CONTEXT_WINDOW,
        additional_kwargs=_OLLAMA_OPTIONS,
    )

    client = QdrantClient(url=QDRANT_HOST)
    vector_store = QdrantVectorStore(client=client, collection_name=COLLECTION)
    index = VectorStoreIndex.from_vector_store(vector_store)
    retriever = index.as_retriever(similarity_top_k=TOP_K)

    # Obsidian notes may contain braces (e.g. Dataview queries); escape them so
    # they don't collide with PromptTemplate's str.format() substitution markers.
    safe_persona = _persona.replace("{", "{{").replace("}", "}}")
    qa_template = PromptTemplate(
        safe_persona + "\n\n"
        "Context information is below.\n"
        "---------------------\n"
        "{context_str}\n"
        "---------------------\n"
        "Given the context information and not prior knowledge, answer the query.\n"
        "Query: {query_str}\n"
        "Answer: "
    )
    return index.as_query_engine(similarity_top_k=TOP_K, text_qa_template=qa_template)


intents = discord.Intents.default()
intents.message_content = True
intents.guild_messages = True

client = discord.Client(intents=intents)
query_engine = None
qdrant_client = None
retriever = None
_persona = None

# Per-user email cache: {user_id: list[EmailMeta]}
_email_cache: dict[int, list[EmailMeta]] = {}


_CLOUD_CONTEXT_CHAR_LIMIT = 12_000  # ~3k tokens; leaves room for system + output


async def _answer_cloud(question: str) -> str:
    nodes = await asyncio.to_thread(retriever.retrieve, question)
    context = "\n\n".join(n.get_content() for n in nodes)
    if len(context) > _CLOUD_CONTEXT_CHAR_LIMIT:
        context = context[:_CLOUD_CONTEXT_CHAR_LIMIT] + "\n[context truncated]"

    ac = anthropic.Anthropic()
    try:
        msg = await asyncio.to_thread(
            ac.messages.create,
            model="claude-sonnet-4-6",
            max_tokens=1024,
            system=_persona,
            messages=[{"role": "user", "content": (
                "Context information is below.\n"
                "---------------------\n"
                f"{context}\n"
                "---------------------\n"
                "Given the context information and not prior knowledge, answer the query.\n"
                f"Query: {question}"
            )}],
        )
    except anthropic.BadRequestError as exc:
        body = exc.body if hasattr(exc, "body") else {}
        msg_text = (body.get("error") or {}).get("message", str(exc))
        log.error("Anthropic 400: %s", msg_text)
        if "credit balance" in msg_text:
            raise RuntimeError("☁️ Cloud unavailable: Anthropic credit balance too low. Falling back is not automatic — please top up at console.anthropic.com.")
        raise
    answer = msg.content[0].text.strip() if msg.content else "(no answer)"

    seen = {}
    for node in nodes:
        name = node.metadata.get("file_name") if hasattr(node, "metadata") else None
        if name and name not in seen:
            seen[name] = node.score
    if seen:
        parts = [f"{name} ({score:.2f})" if score is not None else name for name, score in seen.items()]
        answer += "\n\n**Sources:** " + ", ".join(parts)

    return answer


@client.event
async def on_ready():
    log.info("Logged in as %s", client.user)


def _can_use_email_command(message: discord.Message) -> bool:
    return bool(_DISCORD_EMAIL_ALLOWED_USER_IDS) and message.author.id in _DISCORD_EMAIL_ALLOWED_USER_IDS


def _bot_role_ids(message: discord.Message, bot_user) -> set[int]:
    """IDs of the managed role Discord creates for the bot, if the message mentions it.

    Discord's autocomplete lists both the bot user and its same-named managed role; users
    often pick the role, which does not appear in message.mentions.
    """
    guild = getattr(message, "guild", None)
    if guild is None:
        return set()
    own_roles = {r.id for r in guild.me.roles if getattr(r, "managed", False)}
    return {r.id for r in message.role_mentions if r.id in own_roles}


def _is_addressed_to_bot(message: discord.Message, bot_user) -> bool:
    return bot_user in message.mentions or bool(_bot_role_ids(message, bot_user))


def _strip_bot_mentions(message: discord.Message, bot_user) -> str:
    text = message.content.replace(f"<@{bot_user.id}>", "").replace(f"<@!{bot_user.id}>", "")
    for role_id in _bot_role_ids(message, bot_user):
        text = text.replace(f"<@&{role_id}>", "")
    return text.strip()


@client.event
async def on_message(message: discord.Message):
    if message.author == client.user:
        return

    if message.content.strip().startswith("!digest"):
        log.info("!digest requested by user %s (authorized=%s)", message.author.id, _can_use_email_command(message))
        if not _can_use_email_command(message):
            await message.reply("You don't have permission to use this command.")
            return
        async with message.channel.typing():
            try:
                yesterday = date.today() - timedelta(days=1)
                emails = await asyncio.to_thread(fetch_pending_yesterday)
                path = await asyncio.to_thread(build_daily_markdown, emails, yesterday)
            except Exception:
                log.exception("Failed to build digest")
                await message.reply("Failed to build digest — check credentials and try again.")
                return
        _email_cache[message.author.id] = emails
        if path:
            await message.reply(f"✅ Digest created: `{path}`")
        else:
            await message.reply("📭 No pending emails from yesterday.")
        return

    draft_match = re.match(r"!draft reply to email (\d+)", message.content.strip())
    if draft_match:
        log.info("!draft requested by user %s (authorized=%s)", message.author.id, _can_use_email_command(message))
        if not _can_use_email_command(message):
            await message.reply("You don't have permission to use this command.")
            return
        cached = _email_cache.get(message.author.id)
        if not cached:
            await message.reply("No emails cached. Run `!digest` first.")
            return
        n = int(draft_match.group(1))
        idx = n - 1
        if idx < 0 or idx >= len(cached):
            await message.reply(f"Email #{n} not found (only {len(cached)} cached).")
            return
        email = cached[idx]

        sender_name = re.sub(r"\s*<[^>]+>", "", email.sender).strip() or email.sender
        sender_email_match = re.search(r"<([^>]+)>", email.sender)
        sender_email = sender_email_match.group(1) if sender_email_match else email.sender

        draft_text = None
        via = None

        if os.environ.get("ANTHROPIC_API_KEY"):
            claude_user_prompt = (
                f"Draft a professional email reply to the following message.\n"
                f"Your reply should match Andrea's typical tone and style.\n"
                f"Keep the draft concise (100–200 words).\n"
                f"Do NOT send this; it is a draft for review.\n\n"
                f"From: {email.sender}\n"
                f"Subject: {email.subject}\n"
                f"Received: {email.date}\n"
                f"Email:\n{email.snippet}\n\n"
                f"Draft reply:"
            )
            try:
                ac = anthropic.Anthropic()
                msg = await asyncio.wait_for(
                    asyncio.to_thread(
                        ac.messages.create,
                        model="claude-sonnet-4-6",
                        max_tokens=512,
                        system=_persona,
                        messages=[{"role": "user", "content": claude_user_prompt}],
                    ),
                    timeout=30,
                )
                draft_text = msg.content[0].text.strip() if msg.content else None
                via = "Claude"
            except Exception:
                log.exception("Claude draft failed; falling back to Ollama")

        if draft_text is None:
            ollama_prompt = (
                f"You are Andrea, a professional who works with technology and clients.\n"
                f"Draft a brief, professional email reply to the message below.\n"
                f"Your tone should be friendly but professional.\n"
                f"Keep it to 100–150 words maximum.\n"
                f"Do NOT say this is a draft or mention you cannot send it — that will be noted separately.\n\n"
                f"From: {email.sender}\n"
                f"Subject: {email.subject}\n"
                f"Received: {email.date}\n"
                f"Message:\n{email.snippet}\n\n"
                f"Reply:"
            )
            try:
                import httpx
                ollama_resp = await asyncio.wait_for(
                    asyncio.to_thread(
                        lambda: httpx.post(
                            f"{OLLAMA_HOST}/api/generate",
                            json={"model": LLM_MODEL, "prompt": ollama_prompt, "stream": False},
                            timeout=60,
                        ).json()
                    ),
                    timeout=70,
                )
                draft_text = (ollama_resp.get("response") or "").strip() or None
                via = "Ollama"
            except Exception:
                log.exception("Ollama draft failed")

        if draft_text is None:
            await message.reply("Failed to draft reply — both Claude and Ollama unavailable. Try again in a moment.")
            return

        header = f"[DRAFT — NOT SENT] [via {via}]"
        footer = f"─── Reply to: {sender_name} <{sender_email}> — {email.subject}"
        response_text = f"{header}\n```\n{draft_text}\n```\n{footer}"
        for i in range(0, len(response_text), DISCORD_MSG_LIMIT):
            await message.reply(response_text[i : i + DISCORD_MSG_LIMIT])
        return

    if not _is_addressed_to_bot(message, client.user):
        return

    question = _strip_bot_mentions(message, client.user)
    log.info("Addressed in %s by user %s (%d chars)", getattr(message.channel, "name", "DM"), message.author.id, len(question))
    if not question:
        log.info("Ignoring empty question")
        return

    if qdrant_client.get_collection(COLLECTION).points_count == 0:
        await message.reply("Still indexing the vault — try again in a moment.")
        return

    async with message.channel.typing():
        try:
            if route_query(question) == "cloud":
                log.info("Routing to cloud (Claude): %s", question[:60])
                answer = "[☁️ Claude]\n" + await _answer_cloud(question)
            else:
                response = await asyncio.to_thread(query_engine.query, question)
                answer = "[🏠 Local]\n" + (str(response).strip() or "(no answer)")

                nodes = getattr(response, "source_nodes", None) or []
                seen = {}
                for node in nodes:
                    name = node.metadata.get("file_name") if hasattr(node, "metadata") else None
                    if name and name not in seen:
                        seen[name] = node.score
                if seen:
                    parts = [f"{name} ({score:.2f})" if score is not None else name for name, score in seen.items()]
                    answer += "\n\n**Sources:** " + ", ".join(parts)
        except RuntimeError as exc:
            await message.reply(str(exc))
            return
        except Exception:
            log.exception("Query failed")
            await message.reply("Something went wrong answering that.")
            return

    for i in range(0, len(answer), DISCORD_MSG_LIMIT):
        await message.reply(answer[i : i + DISCORD_MSG_LIMIT])
    log.info("Replied (%d chars)", len(answer))


def main():
    global query_engine, qdrant_client
    if not os.environ.get("ANTHROPIC_API_KEY"):
        log.info("ANTHROPIC_API_KEY not set — cloud routing disabled, all queries will use local LLM")
    qdrant_client = QdrantClient(url=QDRANT_HOST)
    query_engine = build_query_engine()
    client.run(DISCORD_TOKEN)


if __name__ == "__main__":
    main()
