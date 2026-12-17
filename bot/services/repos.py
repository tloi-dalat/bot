import asyncio
import base64
import logging
import os
import re
import shutil
from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path

from bot.ai.tools import ToolError
from bot.services.github import GitHubApp

log = logging.getLogger(__name__)

SECRET_PATTERNS = (
    '*local_settings.py', '*.env', '*.env.*', '.env', '.env.*', '*.pem', '*.key', '*id_rsa*', '*id_ed25519*',
    '*.tfstate', '*.tfstate.*', '*.tfvars', '*.p12', '*.pfx', '*kubeconfig*', '*credentials*.json',
)
SAFE_PATTERNS = ('*.env.example', '*.env.sample', '*.env.template')
REF = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._/@~^-]{0,199}$')
NAME = re.compile(r'^[A-Za-z0-9._-]+$')


def is_secret_path(path: str) -> bool:
    name = path.lower().rsplit('/', 1)[-1]
    lowered = path.lower()
    if any(fnmatch(name, pattern) for pattern in SAFE_PATTERNS):
        return False
    return any(fnmatch(name, pattern) or fnmatch(lowered, pattern) for pattern in SECRET_PATTERNS)


def secret_pathspecs() -> list[str]:
    return [f':(exclude,glob)**/{pattern}' for pattern in SECRET_PATTERNS]


def check_ref(ref: str) -> str:
    if not REF.match(ref) or '..' in ref:
        raise ToolError(f'Invalid git ref: {ref}')
    return ref


@dataclass
class Repo:
    name: str
    default_branch: str
    path: Path
    ready: bool = False


class Repos:
    def __init__(self, github: GitHubApp, root: str, include: tuple[str, ...], interval: int = 600) -> None:
        self.github = github
        self.root = Path(root)
        self.include = set(include)
        self.interval = interval
        self.repos: dict[str, Repo] = {}
        self._task: asyncio.Task[None] | None = None

    @property
    def enabled(self) -> bool:
        return self.github.enabled

    def start(self) -> None:
        if self.enabled and self._task is None:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()

    async def _loop(self) -> None:
        while True:
            try:
                await self.sync()
            except Exception:
                log.exception('repo sync failed')
            await asyncio.sleep(self.interval)

    async def _env(self) -> dict[str, str]:
        token = await self.github.token()
        auth = base64.b64encode(f'x-access-token:{token}'.encode()).decode()
        return {
            **os.environ,
            'GIT_TERMINAL_PROMPT': '0',
            'GIT_CONFIG_COUNT': '1',
            'GIT_CONFIG_KEY_0': 'http.https://github.com/.extraheader',
            'GIT_CONFIG_VALUE_0': f'AUTHORIZATION: basic {auth}',
        }

    async def _run(self, args: list[str], cwd: Path | None, timeout: float) -> tuple[int, str, str]:
        process = await asyncio.create_subprocess_exec(
            'git', *args, cwd=cwd, env=await self._env(),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(process.communicate(), timeout)
        except TimeoutError:
            process.kill()
            await process.wait()
            raise ToolError(f'git {args[0]} timed out after {timeout:.0f} seconds.')
        return process.returncode or 0, out.decode('utf-8', errors='replace'), err.decode('utf-8', errors='replace')

    async def sync(self) -> None:
        available = await self.github.repositories()
        self.root.mkdir(parents=True, exist_ok=True)
        for item in available:
            name = item['name']
            if item.get('archived') or (self.include and name not in self.include) or not NAME.match(name):
                continue
            repo = self.repos.setdefault(name, Repo(name, item.get('default_branch') or 'main', self.root / name))
            try:
                await self._update(repo, item['clone_url'])
                repo.ready = True
            except (ToolError, OSError):
                log.warning('could not sync %s', name, exc_info=True)

    async def _update(self, repo: Repo, url: str) -> None:
        if not (repo.path / '.git').exists():
            if repo.path.exists():
                shutil.rmtree(repo.path)
            code, _, err = await self._run(
                ['clone', '--quiet', '--filter=blob:none', '--no-recurse-submodules', url, str(repo.path)], None, 600,
            )
            if code:
                raise ToolError(f'clone {repo.name} failed: {err.strip()}')
            log.info('cloned %s', repo.name)
        code, _, err = await self._run(
            ['fetch', '--quiet', '--prune', '--tags', '--force', 'origin'], repo.path, 300,
        )
        if code:
            raise ToolError(f'fetch {repo.name} failed: {err.strip()}')
        code, _, err = await self._run(
            ['checkout', '--quiet', '--force', '--detach', f'origin/{repo.default_branch}'], repo.path, 300,
        )
        if code:
            raise ToolError(f'checkout {repo.name} failed: {err.strip()}')

    def get(self, name: str) -> Repo:
        if not self.enabled:
            raise ToolError('Code access is not configured (no GitHub App).')
        repo = self.repos.get(name)
        if repo is None:
            names = ', '.join(sorted(self.repos)) or 'none yet'
            raise ToolError(f'Unknown repo {name}. Available: {names}.')
        if not repo.ready:
            raise ToolError(f'{name} is still being cloned; try again in a minute.')
        return repo

    async def git(self, name: str, *args: str, timeout: float = 60, allow_fail: bool = False) -> str:
        repo = self.get(name)
        code, out, err = await self._run(list(args), repo.path, timeout)
        if code and not allow_fail:
            raise ToolError(f'git {args[0]} in {name} failed: {err.strip()[:500]}')
        return out
