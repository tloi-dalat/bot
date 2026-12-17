from dataclasses import dataclass, field
from typing import Literal


@dataclass(frozen=True)
class TextPart:
    text: str


@dataclass(frozen=True)
class ImagePart:
    data: bytes
    media_type: str
    name: str


@dataclass(frozen=True)
class DocumentPart:
    data: bytes
    media_type: str
    name: str


Part = TextPart | ImagePart | DocumentPart


@dataclass
class Turn:
    role: Literal['user', 'assistant']
    parts: list[Part] = field(default_factory=list)
    plain: str = ''


@dataclass(frozen=True)
class Artifact:
    filename: str
    data: bytes
    description: str = ''
