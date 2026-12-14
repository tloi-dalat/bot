import asyncio
import logging
import time
from typing import Any

import aiohttp
import jwt

from bot.ai.tools import ToolError

log = logging.getLogger(__name__)

API = 'https://api.github.com'


class GitHubApp:
    def __init__(self, session: aiohttp.ClientSession, app_id: str, private_key: str, owner: str) -> None:
        self.session = session
        self.app_id = app_id
        self.private_key = private_key.replace('\\n', '\n')
        self.owner = owner
        self._installation_id: int | None = None
        self._token = ''
        self._expires = 0.0
        self._lock = asyncio.Lock()

    @property
    def enabled(self) -> bool:
        return bool(self.app_id and self.private_key and self.owner)

    def _jwt(self) -> str:
        now = int(time.time())
        return jwt.encode({'iat': now - 60, 'exp': now + 540, 'iss': self.app_id}, self.private_key, algorithm='RS256')

    async def _request(self, method: str, path: str, token: str, params: Any = None) -> Any:
        headers = {
            'Authorization': f'Bearer {token}',
            'Accept': 'application/vnd.github+json',
            'X-GitHub-Api-Version': '2022-11-28',
        }
        try:
            async with self.session.request(method, f'{API}{path}', headers=headers, params=params) as response:
                body = await response.json(content_type=None)
                if response.status >= 400:
                    message = body.get('message') if isinstance(body, dict) else body
                    raise ToolError(f'GitHub returned {response.status} for {path}: {message}')
                return body
        except aiohttp.ClientError as error:
            raise ToolError(f'Could not reach GitHub: {error}') from error

    async def token(self) -> str:
        if not self.enabled:
            raise ToolError('GitHub access is not configured.')
        async with self._lock:
            if self._token and time.time() < self._expires - 300:
                return self._token
            app_token = self._jwt()
            if self._installation_id is None:
                installation = await self._request('GET', f'/orgs/{self.owner}/installation', app_token)
                self._installation_id = installation['id']
            body = await self._request('POST', f'/app/installations/{self._installation_id}/access_tokens', app_token)
            self._token = body['token']
            self._expires = time.time() + 3600
            return self._token

    async def repositories(self) -> list[dict[str, Any]]:
        token = await self.token()
        repos: list[dict[str, Any]] = []
        page = 1
        while True:
            body = await self._request('GET', '/installation/repositories', token, {'per_page': 100, 'page': page})
            repos += body.get('repositories', [])
            if len(repos) >= body.get('total_count', 0) or not body.get('repositories'):
                return repos
            page += 1
