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
        self.apps = client.AppsV1Api(api)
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

    async def pod(self, namespace: str, name: str) -> Any:
        return await self._call(f'pod {namespace}/{name}', self.core.read_namespaced_pod, name, namespace)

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

    async def events(self, namespace: str, name: str | None = None) -> list[Any]:
        kwargs = {'field_selector': f'involvedObject.name={name}'} if name else {}
        result = await self._call(f'events in {namespace}', self.core.list_namespaced_event, namespace, **kwargs)
        return result.items

    async def deployments(self, namespace: str) -> list[Any]:
        result = await self._call(f'deployments in {namespace}', self.apps.list_namespaced_deployment, namespace)
        return result.items

    async def statefulsets(self, namespace: str) -> list[Any]:
        result = await self._call(f'statefulsets in {namespace}', self.apps.list_namespaced_stateful_set, namespace)
        return result.items

    async def nodes(self) -> list[Any]:
        result = await self._call('nodes', self.core.list_node)
        return result.items

    async def node_metrics(self) -> list[dict[str, Any]]:
        result = await self._call(
            'node metrics', self.custom.list_cluster_custom_object, 'metrics.k8s.io', 'v1beta1', 'nodes',
        )
        return result.get('items', [])

    async def pod_metrics(self, namespace: str | None) -> list[dict[str, Any]]:
        if namespace:
            result = await self._call(
                f'pod metrics in {namespace}', self.custom.list_namespaced_custom_object,
                'metrics.k8s.io', 'v1beta1', namespace, 'pods',
            )
        else:
            result = await self._call(
                'pod metrics', self.custom.list_cluster_custom_object, 'metrics.k8s.io', 'v1beta1', 'pods',
            )
        return result.get('items', [])

    async def argocd_applications(self, namespace: str) -> list[dict[str, Any]]:
        result = await self._call(
            'Argo CD applications', self.custom.list_namespaced_custom_object,
            'argoproj.io', 'v1alpha1', namespace, 'applications',
        )
        return result.get('items', [])
