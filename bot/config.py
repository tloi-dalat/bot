from dataclasses import dataclass

from environs import Env


@dataclass(frozen=True)
class OncallSettings:
    channel_ids: frozenset[int]
    role_ids: frozenset[int]
    user_ids: frozenset[int]
    namespaces: tuple[str, ...]
    max_tool_calls: int
    max_log_lines: int
    max_attached_log_lines: int


@dataclass(frozen=True)
class Settings:
    environment: str
    log_level: str
    features: tuple[str, ...]
    guild_ids: frozenset[int]
    health_port: int
    discord_token: str
    anthropic_api_key: str
    anthropic_model: str
    anthropic_max_tokens: int
    anthropic_thinking: str
    anthropic_effort: str
    max_concurrent_requests: int
    history_limit: int
    prometheus_url: str
    alertmanager_url: str
    argocd_namespace: str
    celery_redis_host: str
    celery_redis_port: int
    celery_redis_db: int
    celery_redis_password: str
    celery_queue: str
    github_app_id: str
    github_app_private_key: str
    github_owner: str
    github_repos: tuple[str, ...]
    control_plane_repo: str
    repos_dir: str
    repos_sync_interval: int
    health_report_channel_id: int | None
    health_report_time: str
    health_report_timezone: str
    oncall: OncallSettings


def _ids(env: Env, name: str) -> frozenset[int]:
    return frozenset(int(value) for value in env.list(name, default=[]))


def load() -> Settings:
    env = Env()
    env.read_env()
    return Settings(
        environment=env.str('ENVIRONMENT', 'development'),
        log_level=env.str('LOG_LEVEL', 'INFO'),
        features=tuple(env.list('FEATURES', default=['oncall', 'health'])),
        guild_ids=_ids(env, 'DISCORD_GUILD_IDS'),
        health_port=env.int('HEALTH_PORT', 8080),
        discord_token=env.str('DISCORD_TOKEN'),
        anthropic_api_key=env.str('ANTHROPIC_API_KEY'),
        anthropic_model=env.str('ANTHROPIC_MODEL', 'claude-haiku-5-5'),
        anthropic_max_tokens=env.int('ANTHROPIC_MAX_TOKENS', 8192),
        anthropic_thinking=env.str('ANTHROPIC_THINKING', 'adaptive'),
        anthropic_effort=env.str('ANTHROPIC_EFFORT', ''),
        max_concurrent_requests=env.int('MAX_CONCURRENT_REQUESTS', 3),
        history_limit=env.int('HISTORY_LIMIT', 20),
        prometheus_url=env.str('PROMETHEUS_URL', 'http://prometheus.monitoring.svc.cluster.local:9090'),
        alertmanager_url=env.str('ALERTMANAGER_URL', 'http://alertmanager.monitoring.svc.cluster.local:9093'),
        argocd_namespace=env.str('ARGOCD_NAMESPACE', 'argocd'),
        celery_redis_host=env.str('CELERY_REDIS_HOST', 'redis.online-judge.svc.cluster.local'),
        celery_redis_port=env.int('CELERY_REDIS_PORT', 6379),
        celery_redis_db=env.int('CELERY_REDIS_DB', 2),
        celery_redis_password=env.str('CELERY_REDIS_PASSWORD', ''),
        celery_queue=env.str('CELERY_QUEUE', 'celery'),
        github_app_id=env.str('GITHUB_APP_ID', ''),
        github_app_private_key=env.str('GITHUB_APP_PRIVATE_KEY', ''),
        github_owner=env.str('GITHUB_OWNER', ''),
        github_repos=tuple(env.list('GITHUB_REPOS', default=[])),
        control_plane_repo=env.str('CONTROL_PLANE_REPO', 'control-plane'),
        repos_dir=env.str('REPOS_DIR', '/data/repos'),
        repos_sync_interval=env.int('REPOS_SYNC_INTERVAL', 600),
        health_report_channel_id=env.int('HEALTH_REPORT_CHANNEL_ID', None),
        health_report_time=env.str('HEALTH_REPORT_TIME', '00:00'),
        health_report_timezone=env.str('HEALTH_REPORT_TIMEZONE', 'Asia/Ho_Chi_Minh'),
        oncall=OncallSettings(
            channel_ids=_ids(env, 'ONCALL_CHANNEL_IDS'),
            role_ids=_ids(env, 'ONCALL_ROLE_IDS'),
            user_ids=_ids(env, 'ONCALL_USER_IDS'),
            namespaces=tuple(env.list('ONCALL_NAMESPACES', default=[])),
            max_tool_calls=env.int('ONCALL_MAX_TOOL_CALLS', 15),
            max_log_lines=env.int('ONCALL_MAX_LOG_LINES', 200),
            max_attached_log_lines=env.int('ONCALL_MAX_ATTACHED_LOG_LINES', 5000),
        ),
    )
