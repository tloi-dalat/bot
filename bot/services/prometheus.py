from typing import Any

import aiohttp

from bot.ai.tools import ToolError


class _Http:
    def __init__(self, session: aiohttp.ClientSession, base_url: str, name: str) -> None:
        self.session = session
        self.base_url = base_url.rstrip('/')
        self.name = name

    async def get(self, path: str, params: Any = None) -> Any:
        try:
            async with self.session.get(f'{self.base_url}{path}', params=params) as response:
                body = await response.json(content_type=None)
                if response.status >= 400:
                    detail = body.get('error') if isinstance(body, dict) else body
                    raise ToolError(f'{self.name} returned {response.status}: {detail}')
                return body
        except aiohttp.ClientError as error:
            raise ToolError(f'Could not reach {self.name}: {error}') from error


class Prometheus(_Http):
    def __init__(self, session: aiohttp.ClientSession, base_url: str) -> None:
        super().__init__(session, base_url, 'Prometheus')

    async def query(self, expr: str) -> dict[str, Any]:
        body = await self.get('/api/v1/query', {'query': expr})
        return body['data']

    async def query_range(self, expr: str, start: float, end: float, step: int) -> dict[str, Any]:
        body = await self.get('/api/v1/query_range', {'query': expr, 'start': start, 'end': end, 'step': step})
        return body['data']


class Alertmanager(_Http):
    def __init__(self, session: aiohttp.ClientSession, base_url: str) -> None:
        super().__init__(session, base_url, 'Alertmanager')

    async def alerts(self, include_silenced: bool) -> list[dict[str, Any]]:
        params = [('active', 'true'), ('silenced', str(include_silenced).lower()), ('inhibited', 'false')]
        return await self.get('/api/v2/alerts', params)
