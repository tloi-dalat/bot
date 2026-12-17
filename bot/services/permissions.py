import re
import shlex
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Literal

import yaml

from bot.ai.tools import ToolError

Decision = Literal['allow', 'deny', 'ask']
SEPARATORS = {';', '&&', '||', '|', '&', '\n'}
UNSAFE = re.compile(r'\$\(|`|<\(|>\(|>|<|\n')
KUBECTL_VALUE_FLAGS = ('-n', '--namespace', '--context')
KUBECTL_SWITCHES = ('-A', '--all-namespaces')


@dataclass(frozen=True)
class Rules:
    allow: tuple[str, ...] = ()
    deny: tuple[str, ...] = ()


@dataclass(frozen=True)
class Permissions:
    command: Rules = Rules()
    web: Rules = Rules()
    host: Rules = Rules()


@dataclass(frozen=True)
class Verdict:
    decision: Decision
    reason: str
    segments: list[str] = field(default_factory=list)


def load(path: str) -> Permissions:
    file = Path(path)
    if not path or not file.exists():
        return Permissions()
    try:
        data = yaml.safe_load(file.read_text()) or {}
    except yaml.YAMLError as error:
        raise ToolError(f'The permissions file is not valid YAML: {error}') from error
    command = data.get('command') or {}
    web = data.get('web') or {}
    host = data.get('host') or {}
    return Permissions(
        Rules(patterns(command.get('allow')), patterns(command.get('deny'))),
        Rules(domains(web.get('allow')), domains(web.get('deny'))),
        Rules(patterns(host.get('allow')), patterns(host.get('deny'))),
    )


def patterns(values) -> tuple[str, ...]:
    return tuple(str(value).strip() for value in values or [] if str(value).strip())


def domains(values) -> tuple[str, ...]:
    found: list[str] = []
    for value in values or []:
        text = str(value).strip().lower()
        text = re.sub(r'^[a-z]+://', '', text).rstrip('/')
        if text and ' ' not in text and text not in found:
            found.append(text)
    return tuple(found)


def normalize(command: str) -> str:
    return ' '.join(command.split())


def segments(command: str) -> list[str]:
    lexer = shlex.shlex(command, posix=True, punctuation_chars=';&|')
    lexer.whitespace_split = True
    lexer.commenters = ''
    parts: list[str] = []
    current: list[str] = []
    try:
        for token in lexer:
            if token in SEPARATORS or set(token) <= set(';&|'):
                if current:
                    parts.append(' '.join(current))
                current = []
            else:
                current.append(token)
    except ValueError as error:
        raise ToolError(f'Could not parse the command: {error}') from error
    if current:
        parts.append(' '.join(current))
    return parts


def kubectl_verb_first(part: str) -> str:
    words = part.split(' ')
    if len(words) < 3 or words[0] != 'kubectl' or not words[1].startswith('-'):
        return part
    moved: list[str] = []
    index = 1
    while index < len(words) and words[index].startswith('-'):
        word = words[index]
        if word in KUBECTL_VALUE_FLAGS and index + 1 < len(words):
            moved += words[index:index + 2]
            index += 2
        elif word in KUBECTL_SWITCHES or word.startswith(('--namespace=', '--context=')) or (
            word.startswith('-n') and not word.startswith('--') and len(word) > 2
        ):
            moved.append(word)
            index += 1
        else:
            return part
    rest = words[index:]
    if not rest:
        return part
    split = rest.index('--') if '--' in rest else len(rest)
    return ' '.join([words[0], *rest[:split], *moved, *rest[split:]])


def _matches(text: str, rules: tuple[str, ...]) -> str | None:
    for rule in rules:
        if fnmatchcase(text, rule) or fnmatchcase(text, rule.removesuffix(' *')):
            return rule
    return None


def decide(command: str, permissions: Permissions, kind: Literal['command', 'host'] = 'command') -> Verdict:
    rules: Rules = getattr(permissions, kind)
    command = command.strip()
    if not command:
        raise ToolError('The command is empty.')
    parts = segments(command)
    whole = normalize(command)
    reordered = [kubectl_verb_first(part) for part in parts]
    for text in [whole, *parts, *reordered]:
        rule = _matches(text, rules.deny)
        if rule:
            return Verdict('deny', f'matches the deny rule "{rule}"', parts)
    if UNSAFE.search(command):
        return Verdict('ask', 'uses redirection or command substitution', parts)
    allow = rules.allow
    if parts and all(_matches(part, allow) or _matches(kubectl_verb_first(part), allow) for part in parts):
        return Verdict('allow', 'every part matches an allow rule', parts)
    return Verdict('ask', 'not covered by the allow rules', parts)
