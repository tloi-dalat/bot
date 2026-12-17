import asyncio
from functools import partial
from typing import Any

from kubernetes import client, config
from kubernetes.client.exceptions import ApiException

from bot.ai.tools import ToolError


def _load_config() -> None:
    try:
        config.load_incluster_config()
    except config.ConfigException:
        config.load_kube_config()


def _explain(error: ApiException, what: str) -> ToolError:
    if error.status == 403:
        return ToolError(f'No access to {what}.')
    if error.status == 404:
        return ToolError(f'{what} was not found.')
    if error.status == 400:
        return ToolError(f'Kubernetes refused the request for {what}: {error.body}')
    return ToolError(f'Kubernetes error {error.status} for {what}: {error.reason}')


class Kube:
    def __init__(self) -> None:
        _load_config()
        api = client.ApiClient()
        self.core = client.CoreV1Api(api)
        self.custom = client.CustomObjectsApi(api)

    async def _call(self, what: str, func: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            return await asyncio.to_thread(partial(func, *args, **kwargs))
        except ApiException as error:
            raise _explain(error, what) from error

    async def pods(self, namespace: str, selector: str | None = None) -> list[Any]:
        kwargs = {'label_selector': selector} if selector else {}
        result = await self._call(f'pods in {namespace}', self.core.list_namespaced_pod, namespace, **kwargs)
        return result.items

    async def logs(
        self,
        namespace: str,
        pod: str,
        container: str | None,
        tail: int,
        previous: bool,
        since_seconds: int | None,
    ) -> str:
        kwargs: dict[str, Any] = {'tail_lines': tail, 'previous': previous, 'timestamps': True}
        if container:
            kwargs['container'] = container
        if since_seconds:
            kwargs['since_seconds'] = since_seconds
        return await self._call(
            f'logs of {namespace}/{pod}', self.core.read_namespaced_pod_log, pod, namespace, **kwargs,
        )

    async def nodes(self) -> list[Any]:
        return (await self._call('nodes', self.core.list_node)).items

    async def create_pod(self, namespace: str, pod: Any) -> Any:
        return await self._call(f'a pod in {namespace}', self.core.create_namespaced_pod, namespace, pod)

    async def read_pod(self, namespace: str, name: str) -> Any:
        return await self._call(f'pod {namespace}/{name}', self.core.read_namespaced_pod, name, namespace)

    async def pod_logs(self, namespace: str, name: str) -> str:
        return await self._call(f'logs of {namespace}/{name}', self.core.read_namespaced_pod_log, name, namespace)

    async def delete_pod(self, namespace: str, name: str) -> None:
        await self._call(
            f'pod {namespace}/{name}', self.core.delete_namespaced_pod, name, namespace, grace_period_seconds=0,
        )

    async def argocd_applications(self, namespace: str) -> list[dict[str, Any]]:
        result = await self._call(
            'Argo CD applications', self.custom.list_namespaced_custom_object,
            'argoproj.io', 'v1alpha1', namespace, 'applications',
        )
        return result.get('items', [])
