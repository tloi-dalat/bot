import aiohttp
from anthropic import AsyncAnthropic

from bot.ai.agent import Agent
from bot.ai.tools import ToolError
from bot.config import Settings
from bot.services.celery import CeleryQueue
from bot.services.github import GitHubApp
from bot.services.kube import Kube
from bot.services.prometheus import Alertmanager, Prometheus
from bot.services.repos import Repos


class Services:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20))
        self.prometheus = Prometheus(self.http, settings.prometheus_url)
        self.alertmanager = Alertmanager(self.http, settings.alertmanager_url)
        self.celery = CeleryQueue(
            settings.celery_redis_host, settings.celery_redis_port, settings.celery_redis_db,
            settings.celery_redis_password, settings.celery_queue,
        )
        self.anthropic = AsyncAnthropic(api_key=settings.anthropic_api_key, max_retries=3, timeout=120)
        thinking = {'type': 'adaptive', 'display': 'summarized'} if settings.anthropic_thinking == 'adaptive' else None
        self.agent = Agent(
            self.anthropic, settings.anthropic_model, settings.anthropic_max_tokens,
            thinking=thinking, effort=settings.anthropic_effort or None,
        )
        self.github = GitHubApp(
            self.http, settings.github_app_id, settings.github_app_private_key, settings.github_owner,
        )
        self.repos = Repos(self.github, settings.repos_dir, settings.github_repos, settings.repos_sync_interval)
        self._kube: Kube | None = None

    def start(self) -> None:
        self.repos.start()

    @property
    def kube(self) -> Kube:
        if self._kube is None:
            try:
                self._kube = Kube()
            except Exception as error:
                raise ToolError(f'Kubernetes is not configured: {error}') from error
        return self._kube

    async def close(self) -> None:
        await self.repos.stop()
        await self.http.close()
        await self.celery.close()
        await self.anthropic.close()
