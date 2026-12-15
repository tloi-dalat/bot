from dataclasses import dataclass, field

import discord

from bot.core.attachments import to_file
from bot.core.conversation import FOOTER_PREFIX
from bot.core.parts import Artifact

MESSAGE_LIMIT = 2000
MAX_FILES_PER_MESSAGE = 10
MAX_CHUNKS = 3


@dataclass
class Reply:
    text: str
    artifacts: list[Artifact] = field(default_factory=list)
    footer: str = ''


def split_text(text: str, limit: int = MESSAGE_LIMIT) -> list[str]:
    chunks: list[str] = []
    current = ''
    in_code = False
    for line in text.splitlines(keepends=True):
        while len(line) > limit - 8:
            head, line = line[:limit - 8], line[limit - 8:]
            chunks, current, in_code = _push(chunks, current, head, in_code, limit)
        chunks, current, in_code = _push(chunks, current, line, in_code, limit)
    if current.strip():
        chunks.append(current.rstrip())
    return chunks


def _push(chunks: list[str], current: str, line: str, in_code: bool, limit: int) -> tuple[list[str], str, bool]:
    if len(current) + len(line) + 4 > limit:
        if in_code:
            chunks.append(current.rstrip() + '\n```')
            current = '```\n'
        else:
            chunks.append(current.rstrip())
            current = ''
    if line.lstrip().startswith('```'):
        in_code = not in_code
    return chunks, current + line, in_code


def render(reply: Reply) -> tuple[list[str], list[Artifact]]:
    text = reply.text.strip() or '(no answer)'
    footer = f'{FOOTER_PREFIX}{reply.footer}' if reply.footer else ''
    artifacts = list(reply.artifacts)
    chunks = split_text(text)
    if len(chunks) > MAX_CHUNKS:
        artifacts.insert(0, Artifact('answer.md', text.encode(), 'Full answer'))
        chunks = split_text(text[:MESSAGE_LIMIT - 200].rsplit('\n', 1)[0] + '\n\n(Full answer attached as answer.md.)')
    if footer:
        if len(chunks[-1]) + len(footer) + 1 <= MESSAGE_LIMIT:
            chunks[-1] = f'{chunks[-1]}\n{footer}'
        else:
            chunks.append(footer[:MESSAGE_LIMIT])
    return chunks, artifacts


async def deliver(placeholder: discord.Message, reply: Reply) -> discord.Message:
    chunks, artifacts = render(reply)
    files = [to_file(artifact) for artifact in artifacts]
    allowed = discord.AllowedMentions.none()
    first_files = files[:MAX_FILES_PER_MESSAGE] if len(chunks) == 1 else []
    await placeholder.edit(content=chunks[0], attachments=first_files, allowed_mentions=allowed, view=None)
    target = placeholder
    rest = files[len(first_files):]
    for index, chunk in enumerate(chunks[1:], start=1):
        is_last = index == len(chunks) - 1
        batch = rest[:MAX_FILES_PER_MESSAGE] if is_last else []
        rest = rest[len(batch):]
        target = await target.reply(chunk, files=batch, mention_author=False, allowed_mentions=allowed)
    while rest:
        target = await target.reply(files=rest[:MAX_FILES_PER_MESSAGE], mention_author=False, allowed_mentions=allowed)
        rest = rest[MAX_FILES_PER_MESSAGE:]
    return placeholder


def text_artifact(filename: str, text: str, description: str = '') -> Artifact:
    return Artifact(filename, text.encode('utf-8'), description)
