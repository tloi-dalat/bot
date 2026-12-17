import logging

import discord

from bot.core.attachments import AttachmentLimits, read_attachments
from bot.core.parts import Part, TextPart, Turn

log = logging.getLogger(__name__)

FOOTER_PREFIX = '-# '


async def _referenced(message: discord.Message) -> discord.Message | None:
    reference = message.reference
    if reference is None or reference.message_id is None:
        return None
    if isinstance(reference.resolved, discord.Message):
        return reference.resolved
    if isinstance(reference.resolved, discord.DeletedReferencedMessage):
        return None
    try:
        return await message.channel.fetch_message(reference.message_id)
    except (discord.NotFound, discord.Forbidden):
        return None


async def reply_chain(message: discord.Message, limit: int) -> list[discord.Message]:
    chain = [message]
    current = message
    while len(chain) < limit:
        parent = await _referenced(current)
        if parent is None:
            break
        chain.append(parent)
        current = parent
    chain.reverse()
    return chain


def embed_text(embed: discord.Embed) -> str:
    lines = [embed.title or '', embed.description or '']
    lines += [f'{field.name}: {field.value}' for field in embed.fields]
    if embed.footer and embed.footer.text:
        lines.append(embed.footer.text)
    return '\n'.join(line for line in lines if line)


def strip_footer(text: str) -> str:
    return '\n'.join(line for line in text.splitlines() if not line.startswith(FOOTER_PREFIX)).strip()


def strip_mention(message: discord.Message, me: discord.abc.User) -> str:
    text = message.content
    for token in (f'<@{me.id}>', f'<@!{me.id}>'):
        text = text.replace(token, '')
    return text.strip()


def _merge(turns: list[Turn]) -> list[Turn]:
    merged: list[Turn] = []
    for turn in turns:
        if not turn.parts:
            continue
        if merged and merged[-1].role == turn.role:
            merged[-1].parts.extend(turn.parts)
            merged[-1].plain = '\n'.join(filter(None, [merged[-1].plain, turn.plain]))
        else:
            merged.append(turn)
    if merged and merged[0].role == 'assistant':
        merged.insert(0, Turn('user', [TextPart('(Earlier part of the conversation.)')]))
    return merged


async def build_turns(
    message: discord.Message,
    me: discord.abc.User,
    history_limit: int,
    limits: AttachmentLimits,
) -> list[Turn]:
    turns: list[Turn] = []
    for item in await reply_chain(message, history_limit):
        if item.author.id == me.id:
            text = strip_footer(item.content)
            names = ', '.join(attachment.filename for attachment in item.attachments)
            if names:
                text = f'{text}\n[You attached: {names}]'.strip()
            turns.append(Turn('assistant', [TextPart(text or '(no text)')]))
            continue
        if item.webhook_id is not None or item.author.bot:
            body = '\n\n'.join(filter(None, [item.content, *(embed_text(embed) for embed in item.embeds)]))
            text = f'Message from {item.author.display_name} (automated):\n{body}'
            turns.append(Turn('user', [TextPart(text)], body))
            continue
        content = strip_mention(item, me)
        parts: list[Part] = [TextPart(f'{item.author.display_name} (<@{item.author.id}>): {content}')]
        parts += await read_attachments(item, limits)
        turns.append(Turn('user', parts, content))
    return _merge(turns)
