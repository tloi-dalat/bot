import io
import logging
from dataclasses import dataclass
from pathlib import PurePath

import discord
from PIL import Image

from bot.core.parts import Artifact, DocumentPart, ImagePart, Part, TextPart
from bot.core.redact import redact

log = logging.getLogger(__name__)

IMAGE_TYPES = {'image/png', 'image/jpeg', 'image/gif', 'image/webp'}
DOCUMENT_TYPES = {'application/pdf'}
TEXT_SUFFIXES = {
    '.txt', '.log', '.md', '.json', '.yaml', '.yml', '.toml', '.ini', '.cfg', '.conf', '.csv', '.tsv',
    '.py', '.sh', '.js', '.ts', '.go', '.sql', '.html', '.xml', '.env.example', '.tmpl', '.diff', '.patch',
}


@dataclass(frozen=True)
class AttachmentLimits:
    max_per_message: int = 4
    max_image_bytes: int = 20 * 1024 * 1024
    max_image_edge: int = 1568
    max_document_bytes: int = 10 * 1024 * 1024
    max_text_bytes: int = 512 * 1024
    max_text_chars: int = 60_000


def _media_type(attachment: discord.Attachment) -> str:
    return (attachment.content_type or '').split(';')[0].strip().lower()


def _is_text(attachment: discord.Attachment, media_type: str) -> bool:
    suffixes = ''.join(PurePath(attachment.filename.lower()).suffixes)
    return media_type.startswith('text/') or media_type in {'application/json', 'application/x-yaml'} or any(
        suffixes.endswith(suffix) for suffix in TEXT_SUFFIXES
    )


def shrink_image(data: bytes, media_type: str, max_edge: int) -> tuple[bytes, str]:
    with Image.open(io.BytesIO(data)) as image:
        if max(image.size) <= max_edge and media_type != 'image/gif':
            return data, media_type
        image.seek(0)
        frame = image.convert('RGBA' if image.mode in {'RGBA', 'LA', 'P'} else 'RGB')
        frame.thumbnail((max_edge, max_edge))
        out = io.BytesIO()
        if frame.mode == 'RGBA':
            frame.save(out, format='PNG')
            return out.getvalue(), 'image/png'
        frame.save(out, format='JPEG', quality=85)
        return out.getvalue(), 'image/jpeg'


async def read_attachment(attachment: discord.Attachment, limits: AttachmentLimits) -> Part:
    media_type = _media_type(attachment)
    name = attachment.filename
    try:
        if media_type in IMAGE_TYPES:
            if attachment.size > limits.max_image_bytes:
                return TextPart(f'[image {name} skipped: larger than {limits.max_image_bytes // 1_048_576} MB]')
            data, media_type = shrink_image(await attachment.read(), media_type, limits.max_image_edge)
            return ImagePart(data=data, media_type=media_type, name=name)
        if media_type in DOCUMENT_TYPES:
            if attachment.size > limits.max_document_bytes:
                return TextPart(f'[PDF {name} skipped: larger than {limits.max_document_bytes // 1_048_576} MB]')
            return DocumentPart(data=await attachment.read(), media_type=media_type, name=name)
        if _is_text(attachment, media_type):
            if attachment.size > limits.max_text_bytes:
                return TextPart(f'[file {name} skipped: larger than {limits.max_text_bytes // 1024} KB]')
            text = redact((await attachment.read()).decode('utf-8', errors='replace'))
            if len(text) > limits.max_text_chars:
                text = text[-limits.max_text_chars:]
                return TextPart(f'File {name} (last {limits.max_text_chars} characters):\n{text}')
            return TextPart(f'File {name}:\n{text}')
    except (discord.HTTPException, OSError, ValueError, Image.DecompressionBombError):
        log.warning('could not read attachment %s', name, exc_info=True)
        return TextPart(f'[file {name} could not be read]')
    return TextPart(f'[file {name} ({media_type or "unknown type"}) is not supported; send images, PDFs or text files]')


async def read_attachments(message: discord.Message, limits: AttachmentLimits) -> list[Part]:
    parts = [await read_attachment(item, limits) for item in message.attachments[:limits.max_per_message]]
    skipped = len(message.attachments) - limits.max_per_message
    if skipped > 0:
        parts.append(TextPart(f'[{skipped} more attachments skipped; at most {limits.max_per_message} per message]'))
    return parts


def to_file(artifact: Artifact) -> discord.File:
    return discord.File(io.BytesIO(artifact.data), filename=artifact.filename, description=artifact.description or None)
