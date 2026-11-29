from types import SimpleNamespace as NS

import main

BOT = NS(id=111)
BOT_ROLE = NS(id=900, managed=True)       # the integration role Discord creates for the bot
OTHER_MANAGED = NS(id=901, managed=True)  # some other bot's role
PLAIN_ROLE = NS(id=902, managed=False)    # e.g. a "Moderators" role the bot also holds


def msg(content, mentions=(), role_mentions=(), guild=True):
    g = NS(me=NS(roles=[PLAIN_ROLE, BOT_ROLE])) if guild else None
    return NS(content=content, mentions=list(mentions), role_mentions=list(role_mentions), guild=g)


def test_user_mention_still_works():
    m = msg("<@111> What is RAG?", mentions=[BOT])
    assert main._is_addressed_to_bot(m, BOT)
    assert main._strip_bot_mentions(m, BOT) == "What is RAG?"


def test_legacy_nickname_mention_is_stripped():
    m = msg("<@!111> hello", mentions=[BOT])
    assert main._strip_bot_mentions(m, BOT) == "hello"


def test_managed_role_mention_is_accepted_and_stripped():
    m = msg("<@&900> How does the Discord bot work?", role_mentions=[BOT_ROLE])
    assert main._is_addressed_to_bot(m, BOT)
    assert main._strip_bot_mentions(m, BOT) == "How does the Discord bot work?"


def test_user_and_role_mention_together():
    m = msg("<@111> <@&900> hi", mentions=[BOT], role_mentions=[BOT_ROLE])
    assert main._strip_bot_mentions(m, BOT) == "hi"


def test_other_bots_managed_role_is_ignored():
    assert not main._is_addressed_to_bot(msg("<@&901> hi", role_mentions=[OTHER_MANAGED]), BOT)


def test_non_managed_role_is_ignored_even_if_bot_holds_it():
    assert not main._is_addressed_to_bot(msg("<@&902> hi", role_mentions=[PLAIN_ROLE]), BOT)


def test_unrelated_role_mention_is_not_stripped_from_question():
    m = msg("<@&900> ping <@&555>", role_mentions=[BOT_ROLE])
    assert main._strip_bot_mentions(m, BOT) == "ping <@&555>"


def test_no_mention_means_not_addressed():
    assert not main._is_addressed_to_bot(msg("just chatting"), BOT)


def test_dm_has_no_guild_and_no_role_path():
    assert main._bot_role_ids(msg("hi", guild=False), BOT) == set()
