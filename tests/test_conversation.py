from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord

from bot.core.attachments import AttachmentLimits
from bot.core.conversation import build_turns
from bot.core.mentions import addresses

ME = SimpleNamespace(id=1, display_name='oncall')


def message(id, author, content, parent=None, webhook_id=None, embeds=()):
    item = MagicMock(spec=discord.Message)
    item.id = id
    item.author = author
    item.content = content
    item.webhook_id = webhook_id
    item.embeds = list(embeds)
    item.attachments = []
    item.mentions = []
    item.reference = SimpleNamespace(message_id=parent.id, resolved=parent) if parent else None
    item.channel = SimpleNamespace(fetch_message=AsyncMock())
    return item


async def test_build_turns_from_reply_chain():
    alertmanager = SimpleNamespace(id=50, display_name='Alertmanager', bot=True)
    human = SimpleNamespace(id=7, display_name='quan', bot=False)
    me = SimpleNamespace(id=1, display_name='oncall', bot=True)
    embed = SimpleNamespace(title='[FIRING] ContainerOOMKilled', description='site was OOM killed', fields=[],
                            footer=None)
    alert = message(10, alertmanager, '', webhook_id=99, embeds=[embed])
    ask = message(11, human, '<@1> why?', parent=alert)
    answer = message(12, me, 'Memory limit hit.\n-# checked: logs online-judge/site', parent=ask)
    follow = message(13, human, 'show me the chart', parent=answer)
    turns = await build_turns(follow, ME, 20, AttachmentLimits())
    assert [turn.role for turn in turns] == ['user', 'assistant', 'user']
    first = '\n'.join(part.text for part in turns[0].parts)
    assert 'ContainerOOMKilled' in first and 'quan (<@7>): why?' in first
    assert turns[0].plain == '[FIRING] ContainerOOMKilled\nsite was OOM killed\nwhy?'
    assert turns[1].parts[0].text == 'Memory limit hit.'
    assert turns[2].parts[0].text == 'quan (<@7>): show me the chart'
    assert turns[2].plain == 'show me the chart'


def test_addresses_reply_without_ping():
    me = SimpleNamespace(id=1, bot=True)
    human = SimpleNamespace(id=7, bot=False)
    answer = message(12, me, 'answer')
    reply = message(13, human, 'and now?', parent=answer)
    assert addresses(reply, me)
    assert not addresses(message(14, human, 'hello'), me)
