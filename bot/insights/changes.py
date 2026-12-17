import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from bot.ai.tools import ToolError
from bot.services.kube import Kube
from bot.services.repos import Repos

TAG_LINE = re.compile(r'^([+-])\s+tag:\s*["\']?([^"\'\s]+)')
REPOSITORY_LINE = re.compile(r'^\s+repository:\s*["\']?([^"\'\s]+)')
REQUESTED = re.compile(r'Requested by (\S+) from [\w.-]+/([\w.-]+)@([0-9a-f]{7,40})')
SHA_TAG = re.compile(r'^(?:[a-z0-9]+-)*([0-9a-f]{7,40})$')
VERSION_TAG = re.compile(r'^v?\d+\.\d+\.\d+$')
FIELD = '\x1f'


@dataclass
class Deploy:
    app: str
    deployed_at: datetime
    revision: str


@dataclass
class ImageChange:
    file: str
    old: str
    new: str
    repo: str = ''
    commits: list[str] = field(default_factory=list)


@dataclass
class Revision:
    sha: str
    title: str = ''
    author: str = ''
    apps: list[str] = field(default_factory=list)
    deployed_at: datetime | None = None
    images: list[ImageChange] = field(default_factory=list)


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


async def argocd_deploys(kube: Kube, namespace: str, since: datetime, app: str | None = None) -> list[Deploy]:
    deploys = []
    for item in await kube.argocd_applications(namespace):
        name = item['metadata']['name']
        if app and app not in name:
            continue
        for entry in item.get('status', {}).get('history') or []:
            when = _parse_time(entry.get('deployedAt'))
            revision = entry.get('revision') or next(iter(entry.get('revisions') or []), '')
            if when and when >= since and revision:
                deploys.append(Deploy(name, when, revision))
    return sorted(deploys, key=lambda deploy: deploy.deployed_at, reverse=True)


def tag_ref(tag: str) -> str | None:
    if VERSION_TAG.match(tag):
        return tag
    match = SHA_TAG.match(tag)
    return match.group(1) if match else None


def source_repo(image: str, repos: list[str]) -> str:
    name = image.rsplit('/', 1)[-1]
    matches = [repo for repo in repos if name == repo or name.startswith(f'{repo}-') or name.endswith(f'-{repo}')]
    return max(matches, key=len) if matches else ''


async def _image_changes(repos: Repos, control: str, sha: str) -> list[ImageChange]:
    diff = await repos.git(control, 'show', '--format=', '--unified=0', sha, '--', '*values.yaml', timeout=60)
    changes: list[ImageChange] = []
    current = ''
    old = ''
    for line in diff.splitlines():
        if line.startswith('+++ b/'):
            current, old = line[6:], ''
            continue
        match = TAG_LINE.match(line)
        if match and current:
            if match.group(1) == '-':
                old = match.group(2)
            elif old:
                changes.append(ImageChange(current, old, match.group(2)))
                old = ''
    for change in changes:
        content = await repos.git(control, 'show', f'{sha}:{change.file}', allow_fail=True)
        for line in content.splitlines():
            match = REPOSITORY_LINE.match(line)
            if match:
                change.repo = source_repo(match.group(1), list(repos.repos))
                break
    return changes


async def _commits_between(repos: Repos, repo: str, old: str, new: str, limit: int) -> list[str]:
    old_ref, new_ref = tag_ref(old), tag_ref(new)
    if not (repo and old_ref and new_ref) or repo not in repos.repos:
        return []
    out = await repos.git(
        repo, 'log', f'--max-count={limit}', '--format=%h %s (%an)', f'{old_ref}..{new_ref}', allow_fail=True,
    )
    return out.splitlines()


async def describe(repos: Repos, control: str, sha: str, commit_limit: int = 15) -> Revision:
    revision = Revision(sha)
    if not repos.enabled or control not in repos.repos:
        return revision
    out = await repos.git(control, 'log', '-1', f'--format=%s{FIELD}%an{FIELD}%b', sha, allow_fail=True)
    if not out:
        return revision
    title, author, body = (out.split(FIELD) + ['', ''])[:3]
    revision.title, revision.author = title.strip(), author.strip()
    requested = REQUESTED.search(body)
    if requested:
        revision.author = requested.group(1)
    for change in await _image_changes(repos, control, sha):
        if requested and not change.repo:
            change.repo = requested.group(2)
        change.commits = await _commits_between(repos, change.repo, change.old, change.new, commit_limit)
        revision.images.append(change)
    return revision


async def recent_changes(
    kube: Kube, repos: Repos, argocd_namespace: str, control: str, hours: int, app: str | None = None,
) -> list[Revision]:
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    revisions: dict[str, Revision] = {}
    for deploy in await argocd_deploys(kube, argocd_namespace, since, app):
        if deploy.revision not in revisions:
            try:
                revisions[deploy.revision] = await describe(repos, control, deploy.revision)
            except ToolError:
                revisions[deploy.revision] = Revision(deploy.revision)
            revisions[deploy.revision].deployed_at = deploy.deployed_at
        revisions[deploy.revision].apps.append(deploy.app)
    return list(revisions.values())


def format_changes(revisions: list[Revision], hours: int) -> str:
    if not revisions:
        return f'No Argo CD deploys in the last {hours}h.'
    blocks = []
    for item in revisions:
        when = f'{item.deployed_at:%Y-%m-%d %H:%M} UTC' if item.deployed_at else '?'
        head = f'{when}  {", ".join(sorted(set(item.apps)))}  control-plane {item.sha[:8]}'
        if item.title:
            head += f': {item.title}' + (f' (by {item.author})' if item.author else '')
        lines = [head]
        for image in item.images:
            lines.append(f'  {image.file}: {image.old} → {image.new}' + (f' ({image.repo})' if image.repo else ''))
            lines += [f'    {commit}' for commit in image.commits]
        blocks.append('\n'.join(lines))
    return '\n'.join(blocks)


def argocd_problems(apps: list[dict[str, Any]]) -> list[str]:
    lines = []
    for app in sorted(apps, key=lambda a: a['metadata']['name']):
        status = app.get('status', {})
        sync = status.get('sync', {}).get('status', '?')
        health = status.get('health', {}).get('status', '?')
        if sync == 'Synced' and health == 'Healthy':
            continue
        operation = status.get('operationState', {})
        detail = f'; last sync {operation.get("phase")}: {operation.get("message", "")}' if operation else ''
        lines.append(f'{app["metadata"]["name"]}: {sync}, {health}{detail}'[:400])
    return lines
